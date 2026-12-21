"""推送决策 Agent：判断一次文档变更是否值得推送给用户。

决策按监控项做一次「该不该说」的判断，不负责生成推送文案：

- 输入：监控项任务指令（关注方向）+ 本次变更 diff（不带会话历史 / 长期记忆）；
- 工具：查阅原文的 watchdoc 工具 + 全局激活工具中筛出的只读工具
  （网页搜索、本地读取等），外加用于提交决策的 ``watchdoc_decide``；
- 输出：由 ``watchdoc_decide(push, reason)`` 写入运行数据，模型最终回复的文本
  一律丢弃；未产出决策或执行异常由调用方 fail-open 按推送处理。

每个监控项每次检查只决策一次，不随人格分组 / 会话数翻倍。提示词按 KV 缓存
前缀友好顺序排布：system 固定不变，user 轮开头是监控项 / 指令 / 关键约束，
中段是本次 diff，末尾是文档查阅工具说明与再次提交决策的要求（重要信息两头放）。
"""

from __future__ import annotations

import re

from astrbot.api import FunctionTool, ToolSet
from astrbot.api.star import Context
from astrbot.core.platform.message_session import MessageSession

from .constants import (
    DECISION_TOOL_NAME,
    DOC_TOOL_NAMES,
    MAX_DECISION_REASON_CHARS,
)
from .summary import _build_background_event, task_instruction

DECISION_SYSTEM_PROMPT = (
    "你是 Watchdoc 的推送决策助手，负责判断一次文档变更是否值得推送给用户。\n\n"
    "判断准则：\n"
    "- 应当推送：接口、参数、默认值、行为、配置项、限制条件等发生变化，"
    "或变化落在监控项任务指令关注的方向内。\n"
    "- 可以不推送：错别字、纯排版、示例代码微调、翻译润色等不影响使用方的变化。\n\n"
    "你可以调用工具查阅本次变更前后的原文，也可以使用已启用的只读工具"
    "（网页搜索、本地文件读取等）做进一步查证。只做只读查证，"
    "不要调用任何会产生外部改动或发送消息的工具。\n"
    f"完成必要的查证并形成结论后，最后调用 {DECISION_TOOL_NAME} 提交决策："
    f"push 表示是否推送，reason 用一两句话简要说明判断依据（上限 {MAX_DECISION_REASON_CHARS} 字符）。"
)

# 决策 Agent 只挂只读类全局工具。按工具名切词判定（保守策略）：
# - 命中写操作 / 有副作用的关键词一律排除；
# - 其余 token 必须全部落在「只读动作词」或「中性修饰词」里，且至少含一个只读动作词；
#   未知 token 一律拒绝，宁可少查不可误写。
_READONLY_DENY_TOKENS = frozenset(
    {
        "write",
        "edit",
        "delete",
        "remove",
        "upload",
        "download",
        "send",
        "create",
        "cancel",
        "spawn",
        "cron",
        "future",
        "shell",
        "python",
        "exec",
        "execute",
        "eval",
        "terminal",
        "click",
        "keyboard",
        "mouse",
        "screenshot",
        "cua",
        "computer",
        "annotate",
        "install",
        "update",
        "save",
        "put",
        "post",
        "set",
        "run",
        "publish",
        "apply",
        "modify",
        "patch",
        "submit",
        "commit",
        "deploy",
        "generate",
        "move",
        "copy",
        "rename",
        "clear",
        "revoke",
        "trigger",
        "invoke",
        "replace",
        "merge",
        "push",
        "enable",
        "disable",
        "register",
        "subscribe",
        "notify",
        "broadcast",
        "emit",
        "overwrite",
        "purge",
        "sync",
        "migrate",
        "import",
        "export",
        "upgrade",
        "toggle",
        "mark",
        "store",
        "record",
        "add",
        "insert",
        "append",
        "start",
        "stop",
        "restart",
        "kill",
        "close",
        "reset",
        "restore",
        "change",
        "alter",
        "assign",
        "attach",
        "bind",
        "call",
        "compile",
        "build",
        "open",
        "drop",
        "truncate",
        "wipe",
        "flush",
        "persist",
        "schedule",
        "launch",
        "dispatch",
        # 凭证 / 环境类读取：避免决策 Agent 读到本机敏感信息
        "key",
        "keys",
        "apikey",
        "env",
        "envs",
        "secret",
        "secrets",
        "token",
        "tokens",
        "credential",
        "credentials",
        "password",
        "passwords",
        "private",
    }
)
_READONLY_ALLOW_TOKENS = frozenset(
    {
        "search",
        "read",
        "grep",
        "fetch",
        "extract",
        "query",
        "lookup",
        "recall",
        "get",
        "list",
        "history",
        "view",
        "show",
        "info",
        "status",
        "describe",
        "ls",
        "cat",
        "head",
        "tail",
        "stat",
        "find",
        "glob",
        "inspect",
        "count",
    }
)
# 中性修饰词：只限定对象 / 来源 / 载体，本身不代表动作
_READONLY_NEUTRAL_TOKENS = frozenset(
    {
        "web",
        "page",
        "pages",
        "site",
        "sites",
        "url",
        "urls",
        "http",
        "https",
        "link",
        "links",
        "file",
        "files",
        "local",
        "dir",
        "directory",
        "path",
        "paths",
        "api",
        "mcp",
        "tool",
        "tools",
        "text",
        "content",
        "contents",
        "doc",
        "docs",
        "document",
        "documents",
        "remote",
        "memory",
        "memories",
        "knowledge",
        "kb",
        "note",
        "notes",
        "message",
        "messages",
        "group",
        "id",
        "ids",
        "name",
        "names",
        "meta",
        "metadata",
        "index",
        "tree",
        "range",
        "line",
        "lines",
        "context",
        "related",
        "livingmemory",
        "browser",
        "browsers",
        "webpage",
        "webpages",
        "wikipedia",
        "image",
        "images",
        "img",
        "entries",
        "entry",
        "papers",
        "paper",
        "articles",
        "article",
        "pubmed",
        "arxiv",
        "pdf",
        "pdfs",
        "astrbot",
        # 内置网页搜索工具的提供方后缀
        "serpapi",
        "tavily",
        "bocha",
        "brave",
        "firecrawl",
        "exa",
        "anysearch",
        "deepseek",
        "baidu",
        "bing",
        "google",
        "duckduckgo",
        "searxng",
    }
)


_MCP_PREFIX = "mcp__"


def _tool_tokens(name: str) -> list[str]:
    return [tok for tok in re.split(r"[^a-z0-9]+", str(name).lower()) if tok]


def _is_hash_suffix(tok: str) -> bool:
    """AstrBot 对超长 / 含特殊字符的 MCP 工具名会追加 12 位十六进制短哈希。"""
    return len(tok) == 12 and all(c in "0123456789abcdef" for c in tok)


def _judge_tokens(name: str) -> list[str]:
    """取用于词表判定的 token 列表。

    AstrBot 的 MCP 工具名格式为 ``mcp__<server_namespace>__<tool>``：
    服务名段是任意的（如 PubMed、ArXiv），视为中性不参与判定；只判断工具名段，
    并忽略工具名中重复出现的服务名 token 与哈希后缀。
    """
    raw = str(name).lower()
    tokens = _tool_tokens(raw)
    if not raw.startswith(_MCP_PREFIX):
        return tokens
    parts = raw.split("__")
    if len(parts) < 3 or not parts[1]:
        return tokens
    provider_tokens = set(_tool_tokens(parts[1]))
    tool_tokens = _tool_tokens("__".join(parts[2:]))
    return [
        tok
        for tok in tool_tokens
        if tok not in provider_tokens and not _is_hash_suffix(tok)
    ]


def is_readonly_tool_name(name: str) -> bool:
    """判断一个全局工具名是否可按只读查证工具挂给决策 Agent。"""
    tokens = _tool_tokens(name)
    if not tokens:
        return False
    # deny 对全名生效（含 MCP 服务名段），命中即拒绝
    if any(tok in _READONLY_DENY_TOKENS for tok in tokens):
        return False
    judge = _judge_tokens(name)
    if not judge:
        return False
    if not any(tok in _READONLY_ALLOW_TOKENS for tok in judge):
        return False
    return all(
        tok in _READONLY_ALLOW_TOKENS or tok in _READONLY_NEUTRAL_TOKENS
        for tok in judge
    )


def filter_readonly_tools(tools: ToolSet) -> ToolSet:
    """从全局工具集中筛出可安全用于决策查证的只读工具。"""
    result = ToolSet()
    for tool in list(tools):
        if is_readonly_tool_name(tool.name):
            result.add_tool(tool)
    return result


def decision_tool(handler) -> FunctionTool:
    """构造提交决策用的 watchdoc_decide 工具。

    Args:
        handler: 处理函数，接收 (event, push, reason) 并把决策写入运行数据。

    Returns:
        FunctionTool 实例。
    """
    return FunctionTool(
        name=DECISION_TOOL_NAME,
        description=(
            "完成查证后，作为最后一步调用，提交本次是否推送的最终决策。"
            f"reason 请用一两句话简要说明判断依据（上限 {MAX_DECISION_REASON_CHARS} 字符）。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "push": {
                    "type": "boolean",
                    "description": "是否推送给用户：true 表示推送，false 表示不推送",
                },
                "reason": {
                    "type": "string",
                    "description": (
                        "做出该决策的理由，用一两句话简要说明判断依据"
                        f"（上限 {MAX_DECISION_REASON_CHARS} 字符，超出会被截断）"
                    ),
                },
            },
            "required": ["push", "reason"],
        },
        handler=handler,
    )


def build_decision_prompt(
    target: dict,
    changed_docs: list[dict],
) -> str:
    """组装决策 Agent 的 user 轮提示词。

    段落顺序：监控项与任务指令（稳定前缀）→ 本次 diff → 文档查阅工具说明与
    再次提交决策的要求（重要信息在结尾再压一次）。不带会话历史与记忆。
    """
    parts = []
    for i, d in enumerate(changed_docs, 1):
        parts.append(
            f"文档 {i}：{d.get('name') or d.get('url')}\n"
            f"地址：{d.get('url')}\n\n"
            f"以下为该文档本次抓取与上次快照之间的 unified diff：\n\n"
            f"{d.get('diff') or ''}"
        )
    doc_list = "；".join(
        f"#{i + 1} {d.get('name') or d.get('url')}" for i, d in enumerate(changed_docs)
    )
    prompt = (
        f"监控项：{target.get('name') or target.get('id')}\n\n"
        "任务指令（用户关注方向，仅作为判断本次变更是否值得推送的依据，"
        f"不需要按它撰写总结）：\n{task_instruction(target, agent=True)}\n\n"
        "请判断本次变更是否值得推送给用户；完成必要的查证并形成结论后，最后调用 "
        f"{DECISION_TOOL_NAME} 提交决策。\n\n"
        f"本次检测中，以下 {len(changed_docs)} 篇文档同属一个监控组并发生了变化，"
        "请关联起来一并判断：\n\n" + "\n\n".join(parts)
    )
    prompt += (
        "\n\ndiff 的 @@ 行号对应原文行号，需要更多上下文时可用 "
        f"{DOC_TOOL_NAMES[0]} 按 doc / start_line / line_count 读取指定文档的指定行区间，"
        f"或用 {DOC_TOOL_NAMES[1]} 在指定文档中搜索关键词。\n"
        f"可用文档：{doc_list}\n\n"
        f"形成判断后，最后一步调用 {DECISION_TOOL_NAME}(push, reason) 提交决策；"
        "reason 用一两句话简要说明判断依据"
        f"（上限 {MAX_DECISION_REASON_CHARS} 字符）。"
    )
    return prompt


async def decide_with_agent(
    context: Context,
    target: dict,
    changed_docs: list[dict],
    session_umo: str,
    provider_id: str,
    tools: ToolSet,
    max_steps: int,
) -> None:
    """运行一次决策 Agent 循环。

    决策结果由 ``watchdoc_decide`` 的 handler 写入调用方的运行数据；
    模型最终回复的文本一律丢弃，本函数不返回决策值。

    Args:
        context: 插件上下文。
        target: 监控项配置。
        changed_docs: 本次变化的文档列表，每项含 name/url/diff。
        session_umo: 合成后台事件用的会话标识，同时作为运行数据的键。
        provider_id: 决策模型 Provider ID。
        tools: 决策 Agent 可用工具集。
        max_steps: 最大工具调用轮次。
    """
    session = MessageSession.from_str(session_umo)
    event = _build_background_event(
        context, session, "请判断本次文档变更是否值得推送。"
    )
    event.plugins_name = None
    prompt = build_decision_prompt(target, changed_docs)
    await context.tool_loop_agent(
        event=event,
        chat_provider_id=provider_id,
        prompt=prompt,
        system_prompt=DECISION_SYSTEM_PROMPT,
        tools=tools,
        max_steps=max_steps,
    )
