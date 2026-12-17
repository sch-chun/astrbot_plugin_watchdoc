"""监控项持久化与变更存档。"""

from __future__ import annotations

import json
import re
import shutil
from datetime import datetime
from pathlib import Path

from astrbot.api import logger
from astrbot.api.star import Context

from .constants import MAX_HISTORY_PER_TARGET
from .text import build_doc_slug_map, safe_name

# 每个监控项存档文件夹内的结构化索引文件名；列表接口直接读它，避免每次解析 .md。
INDEX_FILE_NAME = "index.json"


async def append_to_history(
    context: Context, umo: str, title: str, url: str, text: str
) -> None:
    """把推送内容追加到会话的对话历史，让会话里能回溯这次变更。

    按 user / assistant 成对写入：只写一条 assistant 会让从未说过话的会话
    以助手消息开头，部分模型不接受这种开头。user 侧是合成的系统性说明，
    与上游 `persist_agent_history` 的做法一致。

    优先走 `add_message_pair` 的事件追加（append-only）：AstrBot 4.30 的
    会话是事件表，整段 history 回写会生成 `context.rebased`，把并发写入的
    消息（比如正在跑的 Agent Loop）一起覆盖掉。调用方需保证会话已空闲，
    这里只负责写，不负责等待。

    Args:
        context: 插件上下文。
        umo: 会话标识。
        title: 监控项名称。
        url: 文档地址。
        text: 推送正文。
    """
    manager = context.conversation_manager
    if manager is None:
        return
    # 该会话还没和机器人说过话时没有当前对话，建一个再写
    cid = await manager.get_curr_conversation_id(umo) or await manager.new_conversation(
        umo
    )
    user_text = f"（Watchdoc）请总结 {title} 的本次变更。\n{url}"
    add_pair = getattr(manager, "add_message_pair", None)
    if add_pair is not None:
        await add_pair(
            cid,
            {"role": "user", "content": user_text},
            {"role": "assistant", "content": text},
        )
        return
    # 旧版 AstrBot 没有事件追加 API：退回整段回写。
    # 这些版本没有会话乐观锁，整段写不会打断正在执行的 Agent Loop。
    conv = await context.get_db().get_conversation_by_id(cid=cid)
    history = list((conv.content if conv else None) or [])
    history.append({"role": "user", "content": user_text})
    history.append({"role": "assistant", "content": text})
    await manager.update_conversation(umo, cid, history=history)


def normalize_targets(data: object) -> list[dict]:
    """把 KV 里取出的原始监控项收敛成下游可依赖的形状。

    Args:
        data: 原始值，可能是列表、JSON 文本或其它类型。

    Returns:
        监控项列表。不是列表或不是合法 JSON 时返回空列表。
    """
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except (TypeError, ValueError) as exc:
            logger.error(f"[watchdoc] 监控项配置不是合法 JSON: {exc}")
            return []
    if not isinstance(data, list):
        return []
    for item in data:
        if not isinstance(item, dict):
            continue
        # documents：新结构，每项至少含 url；收敛成去重后的非空列表供下游使用
        raw_docs = item.get("documents")
        if isinstance(raw_docs, list):
            docs = []
            for d in raw_docs:
                if not isinstance(d, dict):
                    continue
                url = str(d.get("url") or "").strip()
                if not url:
                    continue
                docs.append(
                    {
                        "url": url,
                        "selector": str(d.get("selector") or ""),
                        "name": str(d.get("name") or "").strip(),
                    }
                )
            item["documents"] = docs
        # sessions 由 Page 填写，也可能是手改出来的字符串；统一收敛成
        # 去重后的非空列表，下游就不必各自防御了
        if "sessions" not in item:
            continue
        raw_sessions = item.get("sessions")
        values = (
            raw_sessions
            if isinstance(raw_sessions, list)
            else ([raw_sessions] if isinstance(raw_sessions, str) else [])
        )
        sessions = []
        for value in values:
            text = str(value).strip()
            if text and text not in sessions:
                sessions.append(text)
        item["sessions"] = sessions
    return data


def drop_snapshots(
    snapshot_dir: Path, previous: list[dict], current: list[dict]
) -> None:
    """删除已移除监控项，以及监控项内被删文档的基线快照。

    留着旧快照会让同 ID 的新监控项拿它当基线，第一次检查就误报变更；
    监控项内文档减少时，多余文档的快照也应当清理。变更存档是有意保留
    的记录，不在这里动。

    Args:
        snapshot_dir: 快照目录。
        previous: 保存前的监控项列表。
        current: 保存后的监控项列表。
    """
    kept = {str(item.get("id") or "") for item in current}
    for item in previous:
        tid = str(item.get("id") or "")
        if not tid or tid not in kept:
            # 整个监控项删除：连分组目录一起清，并兼容旧版单文件基线
            shutil.rmtree(snapshot_dir / safe_name(tid), ignore_errors=True)
            (snapshot_dir / f"{safe_name(tid)}.md").unlink(missing_ok=True)
            continue
        # 监控项保留但文档可能减少：裁掉不再监控的文档快照
        cur = next((c for c in current if str(c.get("id") or "") == tid), None)
        cur_urls = [
            str(d.get("url") or "").strip()
            for d in (cur.get("documents") or [])
            if str(d.get("url") or "").strip()
        ]
        kept_slugs = set(build_doc_slug_map(cur_urls).values())
        doc_dir = snapshot_dir / safe_name(tid)
        if doc_dir.is_dir():
            for f in doc_dir.glob("*.md"):
                if f.stem not in kept_slugs:
                    f.unlink(missing_ok=True)


def archive(
    history_dir: Path,
    target: dict,
    change: dict,
    deliveries: list[tuple[str, list[str]]],
    log_summary: str = "",
    max_history: int = 0,
    decisions: list[dict] | None = None,
) -> None:
    """把本次变更存档到插件数据目录。

    Args:
        history_dir: 存档根目录。
        target: 监控项配置。
        change: 含 docs 的变更数据。
        deliveries: (总结, 会话列表) 的列表，多份时只存档第一份。
        log_summary: 独立日志摘要（开启「生成独立日志摘要」时才有），
            为空字符串表示未生成。
        max_history: 每个监控项保留的变更记录条数；<=0 时使用内置默认上限
            ``MAX_HISTORY_PER_TARGET``，便于调用方省略该参数。
        decisions: 各组推送决策（含被拦截组），每项含 umos / push / reason / source；
            None 表示未开启决策，存档不写入决策段落。
    """
    # 记录条数上限：优先用配置项 max_history，未配置/非法时回退内置默认上限
    eff_max = max_history if max_history and max_history > 0 else MAX_HISTORY_PER_TARGET
    docs = change.get("docs") or []
    summary = deliveries[0][0] if deliveries else ""
    # 多份总结只在文风上有差别，变更事实一致，因此只留一份并标注份数
    persona_note = ""
    if len(deliveries) > 1:
        persona_note = f"- 人格: 按 {len(deliveries)} 种人格分别生成，此处仅存第一份\n"
    doc_blocks = "".join(
        f"### {d.get('name') or d.get('url')}\n- 地址: {d.get('url')}\n\n"
        f"```diff\n{d.get('diff') or ''}\n```\n\n"
        for d in docs
    )
    # 推送决策段落：放在「变化文档」之后、日志摘要之前，不干扰上面 summary 切片解析；
    # 旧 .md 没有该段落，重建时按空列表处理。
    decision_entries: list[dict] = []
    for item in decisions or []:
        decision_entries.append(
            {
                "umos": [str(u) for u in (item.get("umos") or [])],
                "push": bool(item.get("push")),
                # 压成单行：防止多行理由破坏 .md 决策段落的逐行解析
                "reason": " ".join(str(item.get("reason") or "").split()),
                "source": str(item.get("source") or "model"),
            }
        )
    decision_section = ""
    if decision_entries:
        lines = []
        for entry in decision_entries:
            tag = "推送" if entry["push"] else "拦截"
            umos = ", ".join(entry["umos"]) or "-"
            lines.append(f"- [{tag}] {umos} · {entry['source']}：{entry['reason']}")
        decision_section = "## 推送决策\n\n" + "\n".join(lines) + "\n\n"
    # 日志摘要作为独立段落附在末尾（在「变化文档」之后），不影响上面
    # 「## AI 总结 … ## 变化文档」之间的 summary 切片解析；旧 .md 重建时
    # 也只多认一个尾部段落。
    log_section = ""
    if log_summary:
        log_section = f"## 日志摘要\n\n{log_summary}\n\n"
    folder = history_dir / safe_name(str(target.get("id") or "target"))
    folder.mkdir(parents=True, exist_ok=True)
    # 文件名带微秒：秒级精度会让同一秒内的多次变更互相覆盖
    now = datetime.now().astimezone()
    stamp = now.strftime("%Y%m%d-%H%M%S-%f")
    (folder / f"{stamp}.md").write_text(
        f"# {target.get('name') or target.get('id')}\n\n"
        f"- 时间: {now:%Y-%m-%d %H:%M:%S}\n"
        f"{persona_note}\n"
        f"## AI 总结\n\n{summary}\n\n"
        f"## 变化文档（{len(docs)} 篇）\n\n{doc_blocks}"
        f"{decision_section}"
        f"{log_section}",
        encoding="utf-8",
    )
    # 页面选择器失效时可能每次都判定为变更，限制存档数量避免无限增长
    files = sorted(folder.glob("*.md"))
    for old in files[:-eff_max]:
        old.unlink(missing_ok=True)
    # 同步维护结构化索引 index.json，供列表接口 O(1) 读取并支持分页。
    # 仅在索引已存在时追加；存量文件夹（无 index.json）由 read_index 在列表
    # 接口首次访问时从 .md 重建并写回，这里不重建以免与刚写的 .md 重复计入。
    entry = {
        "id": stamp,
        "target_id": str(target.get("id") or "target"),
        "target_name": str(target.get("name") or target.get("id") or "target"),
        "time": now.strftime("%Y-%m-%d %H:%M:%S"),
        "summary": summary,
        "log_summary": log_summary,
        "doc_count": len(docs),
        "docs": [
            {
                "name": d.get("name") or "",
                "url": d.get("url") or "",
                "diff": d.get("diff") or "",
            }
            for d in docs
        ],
    }
    if decision_entries:
        entry["decisions"] = decision_entries
    update_index(folder, entry, eff_max)


# 存量 .md 重建索引用的轻量解析：仅取列表接口需要的字段，不做严格校验。
_TIME_RE = re.compile(r"^- 时间:\s*(.+)$", re.MULTILINE)
_TITLE_RE = re.compile(r"^#\s+(.+)$", re.MULTILINE)
# 每个变化文档块：### 名称 → - 地址: url → 空行 → ```diff ... ```
_DOC_BLOCK_RE = re.compile(
    r"###\s+(?P<name>.+?)\s*\n- 地址:\s*(?P<url>\S+)\s*\n*```diff\n(?P<diff>.*?)```",
    re.DOTALL,
)
# 推送决策段落里的每条决策：- [推送|拦截] umos · source：reason
_DECISION_LINE_RE = re.compile(
    r"^- \[(推送|拦截)\] (?P<umos>.*?)(?: · (?P<source>[A-Za-z0-9_]+))?："
    r"(?P<reason>.*)$",
    re.MULTILINE,
)


def _parse_decisions(text: str) -> list[dict]:
    """从存档 .md 解析「## 推送决策」段落；旧存档没有该段落返回空列表。"""
    if "## 推送决策" not in text:
        return []
    section = text.split("## 推送决策", 1)[1]
    # 截到下一个二级标题（如 ## 日志摘要），只看本段落
    section = section.split("\n## ", 1)[0]
    decisions: list[dict] = []
    for m in _DECISION_LINE_RE.finditer(section):
        raw_umos = m.group("umos").strip()
        umos = (
            []
            if raw_umos == "-"
            else [u.strip() for u in raw_umos.split(",") if u.strip()]
        )
        decisions.append(
            {
                "umos": umos,
                "push": m.group(1) == "推送",
                "reason": m.group("reason").strip(),
                "source": m.group("source") or "model",
            }
        )
    return decisions


def _parse_record_md(md_path: Path, folder_name: str) -> dict | None:
    """从单个存档 .md 解析出结构化记录，解析失败返回 None。"""
    try:
        text = md_path.read_text(encoding="utf-8")
    except OSError:
        return None
    time_m = _TIME_RE.search(text)
    title_m = _TITLE_RE.search(text)
    summary = ""
    if "## AI 总结" in text and "## 变化文档" in text:
        summary = text.split("## AI 总结", 1)[1].split("## 变化文档", 1)[0].strip()
    # 日志摘要是 .md 末尾独立段落（在「变化文档」之后），直接取该标记之后的全部内容。
    # 旧存档没有这个段落时返回空串，前端会回退显示普通总结。
    log_summary = ""
    if "## 日志摘要" in text:
        log_summary = text.split("## 日志摘要", 1)[1].strip()
    docs = [
        {
            "name": m.group("name").strip(),
            "url": m.group("url").strip(),
            "diff": m.group("diff").strip("\n"),
        }
        for m in _DOC_BLOCK_RE.finditer(text)
    ]
    decisions = _parse_decisions(text)
    record = {
        "id": md_path.stem,
        "target_id": folder_name,
        "target_name": title_m.group(1).strip() if title_m else folder_name,
        "time": time_m.group(1).strip() if time_m else "",
        "summary": summary,
        "log_summary": log_summary,
        "doc_count": len(docs),
        "docs": docs,
    }
    if decisions:
        record["decisions"] = decisions
    return record


def rebuild_index(folder: Path) -> list[dict]:
    """从文件夹内所有 .md 解析出结构化记录（存量文件夹无 index.json 时调用）。"""
    records: list[dict] = []
    try:
        md_files = sorted(folder.glob("*.md"))
    except OSError:
        return records
    for md in md_files:
        rec = _parse_record_md(md, folder.name)
        if rec is not None:
            records.append(rec)
    records.sort(key=lambda r: str(r.get("id", "")), reverse=True)
    return records


def _write_index_file(idx_path: Path, data: list[dict]) -> None:
    """把索引列表写回 index.json（ensure_ascii=False 保留中文可读）。"""
    idx_path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def read_index(folder: Path) -> list[dict]:
    """读取文件夹的结构化索引；缺失或损坏时由 .md 重建并写回。"""
    idx_path = folder / INDEX_FILE_NAME
    if idx_path.is_file():
        try:
            data = json.loads(idx_path.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return data
        except (ValueError, OSError):
            pass
    rebuilt = rebuild_index(folder)
    if rebuilt:
        _write_index_file(idx_path, rebuilt)
    return rebuilt


def update_index(folder: Path, entry: dict, max_len: int) -> None:
    """把一条新记录追加进文件夹的 index.json 并裁剪到上限。

    仅在 index.json 已存在时追加；存量文件夹（无 index.json）由 read_index
    在列表接口首次访问时重建，这里不重建以免与刚写的 .md 重复计入。

    Args:
        folder: 目标存档文件夹。
        entry: 单条结构化记录。
        max_len: 单监控项保留的最大记录数。
    """
    idx_path = folder / INDEX_FILE_NAME
    if not idx_path.is_file():
        return
    try:
        data = json.loads(idx_path.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return
    if not isinstance(data, list):
        return
    data.append(entry)
    data.sort(key=lambda r: str(r.get("id", "")), reverse=True)
    if len(data) > max_len:
        data = data[:max_len]
    _write_index_file(idx_path, data)


def list_history(
    history_dir: Path,
    target_filter: str | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> tuple[list[dict], int]:
    """列出文档变更记录，按时间倒序，支持按监控项过滤与分页。

    Args:
        history_dir: 存档根目录。
        target_filter: 可选，监控项 id；命中其 safe_name 对应的文件夹。
        limit: 可选，返回条数上限；None 表示不限制。
        offset: 分页偏移，从 0 开始。

    Returns:
        (本页记录列表, 过滤后的总条数)。
    """
    records: list[dict] = []
    if target_filter:
        folder = history_dir / safe_name(target_filter)
        if folder.is_dir():
            records = list(read_index(folder))
    elif history_dir.is_dir():
        for folder in sorted(history_dir.iterdir()):
            if folder.is_dir():
                records.extend(read_index(folder))
    # 跨文件夹统一按 id（时间戳，字典序即时间序）倒序
    records.sort(key=lambda r: str(r.get("id", "")), reverse=True)
    total = len(records)
    if limit is not None and limit >= 0:
        records = records[offset : offset + limit]
    return records, total
