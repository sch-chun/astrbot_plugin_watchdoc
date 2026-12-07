"""Watchdoc ↔ meme_manager 桥接：总结推送后按 meme_manager 自身配置追加一张表情包。

设计约束（详见 docs/meme_attachment_plan.md）：
- 复用 meme_manager 自己的选图算法 / 粒度（语义 / 分类）与选图器（辅助模型 /
  决策服务），而非 Watchdog 另写一套。
- 顶层选图绝不随机：具体选哪张图必须来自 meme_manager 的选图器决策；分类模式
  下「分类内具体图片」才照搬 meme_manager 原生 random.choice（官方行为）。
- 未配置选图器时 abstain（不发），绝不随机兜底。
- 遵循 meme_manager 的发送概率门控（_meme_send_allowed），概率未命中时不发。
- 失败静默：任何环节异常只 logger.warning，不阻断总结推送、不影响历史追加。

实现方式：
- 薄封装，对外只暴露 send_meme 一个方法（与 LivingMemoryBridge 同构）。
- 惰性取得 meme_manager 的 Star 实例，直接调用其私有方法（与 LivingMemoryBridge
  探活 LivingMemory 内部 initializer.memory_engine 的做法一致）。
- 为每条主动推送构造一个「合成事件」_MemeSynthEvent，让 meme_manager 以为这是
  来自该会话的一条消息，从而正确解析会话 / 人格专属资源包与概率门控。
"""

from __future__ import annotations

import importlib
import random
from pathlib import Path
from typing import TYPE_CHECKING, Any

from astrbot.api import logger
from astrbot.api.event import MessageChain

if TYPE_CHECKING:
    from astrbot.core.star.context import Context


def _mm_package_candidates(module_name: str | None) -> list[str]:
    """推导 meme_manager 的可导入包名。

    AstrBot 以 ``data.plugins.<目录名>.main`` 加载插件，顶层包名
    ``astrbot_plugin_meme_manager`` 只存在于开发态。优先用
    ``StarMetadata.module.__name__`` 推导真实包名，再回退顶层名兼容本地测试。
    """
    source = str(module_name or "")
    package = source.rsplit(".", 1)[0] if "." in source else ""
    candidates = [package] if package else []
    candidates.append("astrbot_plugin_meme_manager")
    return list(dict.fromkeys(candidates))


def _import_mm_backend(module_name: str | None) -> tuple[Path, Any, Any] | None:
    """按真实包名导入 config / backend.selection / backend.semantic.query。

    Returns:
        ``(PLUGIN_DATA_DIR, selection 模块, semantic.query 模块)``；
        全部候选都不可用时返回 None。
    """
    for package in _mm_package_candidates(module_name):
        try:
            config_module = importlib.import_module(f"{package}.config")
            selection_module = importlib.import_module(f"{package}.backend.selection")
            query_module = importlib.import_module(f"{package}.backend.semantic.query")
        except Exception as exc:  # noqa: BLE001  # 未安装 / 依赖缺失均降级
            logger.debug(f"[watchdoc] 无法导入 {package} 的 meme_manager 后端: {exc}")
            continue
        plugin_data_dir = getattr(config_module, "PLUGIN_DATA_DIR", None)
        if plugin_data_dir is None:
            logger.debug(f"[watchdoc] {package}.config 未提供 PLUGIN_DATA_DIR")
            continue
        return plugin_data_dir, selection_module, query_module
    return None


class _MemeSynthEvent:
    """极简消息事件替身，仅暴露 meme_manager 选图 / 门控所需访问器。

    Watchdog 用 context.send_message 主动推送，不经过 AstrBot 的消息事件管线，
    因此 meme_manager 的钩子不会触发。这里为选图 / 门控合成一个最小事件，让
    meme_manager 的私有方法以为「这是一条来自该会话的消息」。

    meme_manager 实际读取的字段：
    - unified_msg_origin（_meme_send_allowed 取它做工具消息目标比对）
    - session_id（_resolve_runtime_pack_context 解析会话 / 人格专属包）
    - persona_id（_resolve_persona_id 解析人格专属包）
    - get_extra / set_extra（概率门控命中缓存、语义候选缓存等）
    """

    def __init__(self, *, umo: str, session_id: str) -> None:
        self.unified_msg_origin = umo
        self.session_id = session_id
        self.persona_id = ""
        self._extras: dict[str, Any] = {}

    def get_extra(self, key: str, default: Any = None) -> Any:
        return self._extras.get(key, default)

    def set_extra(self, key: str, value: Any) -> None:
        self._extras[key] = value


def _umo_to_session_id(umo: str) -> str:
    """umo -> session_id。

    复用 AstrBot 公共 API MessageSession.from_str，正确处理 session_id 本身含冒号
    的复合 ID 场景（D7）。非法 umo 会让 from_str 抛 ValueError，此时降级返回空串，
    回退到 default 包，仍照常推送（不因此中断通知）。

    Args:
        umo: 形如 platform_id:message_type:session_id 的统一消息来源。

    Returns:
        解析出的 session_id；解析失败返回空串。
    """
    try:
        from astrbot.core.platform.message_session import MessageSession

        return MessageSession.from_str(umo).session_id
    except Exception:  # noqa: BLE001  # from_str 对非法 umo 抛 ValueError 等
        return ""


class MemeBridge:
    """封装 Watchdog 调用 meme_manager 追加表情包的全部决策逻辑。"""

    def __init__(self, context: Context) -> None:
        self._context = context

    async def _get_mm(self) -> tuple[Any | None, str | None]:
        """拿到 meme_manager 的 Star 实例及其真实入口模块名。

        注册键取 metadata name（meme_manager）；并做多重兜底以兼容不同安装形态。
        Returns:
            ``(Star 实例, 入口模块名)``；未安装 / 未激活返回 ``(None, None)``。
        """
        candidates = [
            self._context.get_registered_star("meme_manager"),
            self._context.get_registered_star("astrbot_plugin_meme_manager"),
        ]
        meta = next((m for m in candidates if m is not None), None)
        if meta is None:
            meta = next(
                (
                    s
                    for s in self._context.get_all_stars()
                    if (getattr(s, "name", "") or "").casefold()
                    in {"meme_manager", "astrbot_plugin_meme_manager"}
                    or (getattr(s, "display_name", "") or "").casefold()
                    in {"mememanager", "表情包管理器"}
                ),
                None,
            )
        if meta is None:
            logger.debug("[watchdoc] 未找到 meme_manager 插件，跳过表情发送")
            return None, None
        star_cls = getattr(meta, "star_cls", None)
        if star_cls is None or not getattr(meta, "activated", False):
            logger.debug("[watchdoc] meme_manager 未激活，跳过表情发送")
            return None, None
        module = getattr(meta, "module", None)
        module_name = getattr(module, "__name__", None)
        if not module_name:
            module_name = str(getattr(type(star_cls), "__module__", "") or "")
        return star_cls, module_name

    async def send_meme(self, *, summary_text: str, umo: str) -> bool:
        """按 meme_manager 自身配置，给一条总结独立发送一张表情包。

        成功发送返回 True；任何缺失 / 未命中 / 失败情形返回 False，且绝不抛异常。

        Args:
            summary_text: 本次推送的文档变更总结文本（作为选图上下文）。
            umo: 推送目标会话的统一消息来源（platform:type:session）。
        """
        mm, mm_module_name = await self._get_mm()
        if mm is None:
            return False

        try:
            # meme_manager 的「仅通过工具发送表情」会拒绝所有主动推送，
            # 必须先于概率门控给出明确原因，避免误报为「未命中概率」。
            if getattr(mm, "meme_tool_only", False):
                logger.info(
                    "[watchdoc] meme_manager 已开启「仅通过工具发送表情」，"
                    "主动推送被禁用，跳过表情发送"
                )
                return False

            # 读配置（与 LivingMemoryBridge 探活方式一致：直接读实例属性）
            semantic_enabled = bool(getattr(mm, "semantic_enabled", False))
            emotion_llm_enabled = bool(getattr(mm, "emotion_llm_enabled", False))
            selection_backend = str(getattr(mm, "selection_backend", "chat") or "chat")
            decision_client = getattr(mm, "decision_client", None)

            # 选图器可用判定：决策后端需就绪；chat 后端需开辅助模型
            picker_ready = (
                selection_backend == "decision"
                and decision_client is not None
                and bool(getattr(decision_client, "ready", False))
            ) or (selection_backend == "chat" and emotion_llm_enabled)
            if not picker_ready:
                logger.info("[watchdoc] meme_manager 未配置选图器，跳过表情发送")
                return False

            # 每个 umo 独立合成事件：概率门控会把命中结果缓存进 extra，
            # 复用同一事件会让多个会话共用同一次概率 roll（D6）。
            session_id = _umo_to_session_id(umo)
            synth_event = _MemeSynthEvent(umo=umo, session_id=session_id)

            # 概率门控（在选图之前，省一次模型 / 决策调用）
            try:
                allowed = bool(mm._meme_send_allowed(synth_event))
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[watchdoc] meme_manager 概率门控异常: {exc}")
                return False
            if not allowed:
                logger.info("[watchdoc] 未命中表情发送概率，跳过")
                return False

            # 惰性导入：按 StarMetadata.module 推导的真实包名，生产 data.plugins
            # 布局下顶层包名不可导入（P0）。
            backend = _import_mm_backend(mm_module_name)
            if backend is None:
                logger.debug("[watchdoc] 无法导入 meme_manager 后端，跳过表情发送")
                return False
            plugin_data_dir, selection_module, query_module = backend
            SelectionTask = selection_module.SelectionTask
            select_candidates = selection_module.select_candidates
            search_memes_multi_pack = query_module.search_memes_multi_pack
            candidate_records_multi_pack = query_module.candidate_records_multi_pack
            remember_candidates = query_module.remember_candidates
            validate_selected_id = query_module.validate_selected_id

            ctx = mm._resolve_runtime_pack_context(synth_event)

            if semantic_enabled:
                pack_contexts = [
                    {"pack_id": pid, "pack_dir": str(d)}
                    for pid, d in (ctx.get("pack_dirs") or {}).items()
                ]
                raw = await search_memes_multi_pack(
                    pack_contexts,
                    plugin_data_dir,
                    summary_text,
                    mm._resolve_embedding_provider,
                    top_k=getattr(mm, "semantic_top_k", 5),
                    min_score=getattr(mm, "semantic_min_score", 0.25),
                )
                records = candidate_records_multi_pack(
                    pack_contexts, raw.get("candidates", [])
                )
                remember_candidates(synth_event, records)  # validate_selected_id 依赖
                task = SelectionTask(
                    kind="semantic",
                    reply=summary_text,
                    candidates=[
                        {
                            "id": r["id"],
                            "caption": r.get("caption", ""),
                            "tags": r.get("tags", []),
                        }
                        for r in records
                    ],
                )
            else:
                mapping = ctx.get("category_mapping") or {}
                task = SelectionTask(
                    kind="category",
                    reply=summary_text,
                    candidates=[
                        {"id": c, "description": d} for c, d in mapping.items()
                    ],
                )

            generate = (
                (lambda p: mm._emotion_llm_generate(synth_event, p))
                if emotion_llm_enabled
                else None
            )
            result = await select_candidates(
                task,
                backend=selection_backend,
                generate=generate,
                decision_client=decision_client
                if selection_backend == "decision"
                else None,
            )
            if result.status != "selected" or not result.selected_ids:
                logger.info(f"[watchdoc] 表情选图结果为 {result.status}，跳过发送")
                return False

            # 限量 + 落点 + 独立投递（表情包作为单独一条消息跟在总结之后）
            from astrbot.api.message_components import Image

            limited = mm._limit_meme_selection(result.selected_ids, synth_event)
            sent = False
            for sid in limited:
                if semantic_enabled:
                    path = validate_selected_id(synth_event, sid, ctx)
                else:
                    files = mm._get_category_meme_files(synth_event, sid)
                    path = random.choice(files) if files else None
                if path is None:
                    continue
                try:
                    await self._context.send_message(
                        umo, MessageChain([Image.fromFileSystem(str(path))])
                    )
                    sent = True
                except Exception as exc:  # noqa: BLE001
                    logger.warning(f"[watchdoc] 表情图片投递失败: {exc}")
            return sent
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[watchdoc] 发送表情包失败: {exc}")
            return False
