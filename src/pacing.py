"""推送节流：等会话空闲后再推送，避免打断进行中的 Agent Loop。

AstrBot 4.30 的会话是事件表 + 乐观锁：一次 Agent 请求在开始时绑定当时的
leaf_event_id，之后每次提交上下文都校验它。外部只要在请求执行期间往同一
会话追加消息（哪怕只是 append-only），leaf 就会前移，Loop 下一次提交直接
`ConversationConflictError: Conversation changed; reload before committing`，
整轮对话失败。因此 Watchdoc 在推送（以及写会话历史）前必须先确认：

1. 该会话没有进行中的 turn（`turn.started` 之后没有对应的 `turn.finished`）；
2. 会话已经静默够久（默认 5 分钟），不打断用户正在进行的对话。

两项都满足才推送；否则由调用方排队等待。
"""

from __future__ import annotations

from datetime import UTC, datetime

from astrbot.api import logger
from astrbot.api.star import Context

# 会话静默多久才允许推送（等空闲 5 分钟）
IDLE_SECONDS = 5 * 60
# 延后队列的轮询间隔
POLL_SECONDS = 15
# 等这么久还凑不满静默窗口，就退让：只要 turn 已结束就发（不写历史）
MAX_DEFER_SECONDS = 30 * 60
# 硬上限：忙这么久仍判断不了空闲（可能是崩溃残留的 turn.started），
# 只发消息、不写历史，避免推送被永久卡住
FORCE_SEND_SECONDS = 60 * 60


def _as_utc(value: datetime | None) -> datetime | None:
    """SQLite 里存的是 naive UTC，补上时区后再参与比较。"""
    if not isinstance(value, datetime):
        return None
    return value if value.tzinfo else value.replace(tzinfo=UTC)


async def _current_conversation_id(context: Context, umo: str) -> str | None:
    """取会话当前选中的对话 ID；取不到时返回 None。"""
    manager = getattr(context, "conversation_manager", None)
    if manager is None:
        return None
    try:
        return await manager.get_curr_conversation_id(umo)
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"[watchdoc] 读取 {umo} 当前对话失败: {exc}")
        return None


async def _state(context: Context, umo: str) -> tuple[bool, datetime | None]:
    """返回 (是否有进行中的 turn, 上一轮 turn 结束时间)。

    没有对话或事件表不可用时退化为「不忙、从未结束过」，宁可推送也不把
    队列永久卡死；此时用 `conversations_v3.updated_at` 作兜底时间。
    """
    cid = await _current_conversation_id(context, umo)
    if not cid:
        return False, None
    db = context.get_db()
    store = getattr(db, "conversation_store", None)
    if store is not None:
        try:
            started = await store.events(
                cid, event_type="turn.started", descending=True, limit=1
            )
            finished = await store.events(
                cid, event_type="turn.finished", descending=True, limit=1
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[watchdoc] 读取 {umo} 会话事件失败: {exc}")
        else:
            if not started:
                return False, None
            busy = not finished or finished[0].seq < started[0].seq
            # 只认 turn 结束时间：插件自己建会话/追加历史不会刷新它，
            # 不会出现「推送一次、下一条又要再等 5 分钟」的自我节流
            last = _as_utc(finished[0].created_at) if finished else None
            return busy, last
    # 旧版 AstrBot 没有会话事件表：退回对话元数据的 updated_at
    try:
        conv = await db.get_conversation_by_id(cid=cid)
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"[watchdoc] 读取 {umo} 对话元数据失败: {exc}")
        return False, None
    return False, _as_utc(getattr(conv, "updated_at", None))


async def turn_active(context: Context, umo: str) -> bool:
    """该会话是否有未结束的 Agent turn。

    Args:
        context: 插件上下文。
        umo: 会话标识。

    Returns:
        有进行中的 turn 返回 True。
    """
    busy, _last = await _state(context, umo)
    return busy


async def last_settled_at(context: Context, umo: str) -> datetime | None:
    """会话上一轮 turn 结束的时间（UTC）；从没聊完过则返回 None。

    Args:
        context: 插件上下文。
        umo: 会话标识。

    Returns:
        带时区的时间，或 None。
    """
    _busy, last = await _state(context, umo)
    return last


async def idle_seconds(context: Context, umo: str) -> float | None:
    """会话已静默的秒数；从没结束过 turn 时返回 None（视为无限空闲）。"""
    last = await last_settled_at(context, umo)
    if last is None:
        return None
    return max(0.0, (datetime.now(UTC) - last).total_seconds())


async def ready(
    context: Context, umo: str, idle_seconds_required: float | None = None
) -> bool:
    """现在是否可以安全地向该会话推送。

    Args:
        context: 插件上下文。
        umo: 会话标识。
        idle_seconds_required: 要求的静默秒数，默认用模块常量。

    Returns:
        没有进行中的 turn 且静默时间达标时为 True。
    """
    if await turn_active(context, umo):
        return False
    required = IDLE_SECONDS if idle_seconds_required is None else idle_seconds_required
    idle = await idle_seconds(context, umo)
    return idle is None or idle >= required
