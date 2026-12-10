"""推送节流：等会话空闲后再推送，避免打断进行中的 Agent Loop。

AstrBot 4.30 的会话是事件表 + 乐观锁：一次 Agent 请求在开始时绑定当时的
leaf_event_id，之后每次提交上下文都校验它。外部只要在请求执行期间往同一
会话追加消息（哪怕只是 append-only），leaf 就会前移，Loop 下一次提交直接
`ConversationConflictError: Conversation changed; reload before committing`，
整轮对话失败。因此 Watchdoc 在推送（以及写会话历史）前必须先确认：

1. 该会话没有进行中的 turn（`turn.started` 之后没有对应的 `turn.finished`）；
2. 会话已经静默够久（默认 5 分钟），不打断用户正在进行的对话。

两项都满足才推送；否则由调用方排队等待。等待阈值可由插件配置调整，
但顺序始终是「静默窗口 ≤ 放宽等待 ≤ 强制发送」。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from astrbot.api import logger
from astrbot.api.star import Context

# 以下常量是配置缺省值，也是测试和旧配置的兜底
IDLE_SECONDS = 5 * 60
POLL_SECONDS = 15
MAX_DEFER_SECONDS = 30 * 60
FORCE_SEND_SECONDS = 60 * 60

# decide() 的四种结论
SEND = "send"
SEND_RELAXED = "send_relaxed"
SEND_FORCED = "send_forced"
WAIT = "wait"


@dataclass(frozen=True)
class Settings:
    """推送节流阈值（秒）。

    Attributes:
        idle_seconds: 会话静默多久才允许正常推送。
        defer_seconds: 排队多久后放宽静默窗口，turn 结束即发但不写历史。
        force_seconds: 排队多久后即使仍判断为忙也强制发送（不写历史）。
    """

    idle_seconds: float = float(IDLE_SECONDS)
    defer_seconds: float = float(MAX_DEFER_SECONDS)
    force_seconds: float = float(FORCE_SEND_SECONDS)


@dataclass(frozen=True)
class SessionState:
    """某一刻的会话状态。

    Attributes:
        busy: 是否有未结束的 Agent turn。
        idle_seconds: 距上一轮 turn 结束的秒数；从没结束过为 None。
    """

    busy: bool
    idle_seconds: float | None


def _minutes(config, key: str, default_seconds: float) -> float:
    """读一个「分钟」配置并换算成秒；非法值回落到默认值。"""
    raw = None
    if hasattr(config, "get"):
        raw = config.get(key, default_seconds / 60)
    if raw is None:
        raw = default_seconds / 60
    try:
        value = float(raw)
    except (TypeError, ValueError):
        value = default_seconds / 60
    return max(0.0, value) * 60


def settings_from_config(config) -> Settings:
    """从插件配置构造阈值，并强制保持三者顺序。

    小于静默窗口的「放宽等待」按静默窗口处理，小于放宽等待的「强制发送」
    按放宽等待处理，避免配置顺序颠倒时绕过静默窗口。

    Args:
        config: 插件配置（dict 或 AstrBotConfig）。

    Returns:
        归一化后的阈值。
    """
    idle = _minutes(config, "push_idle_minutes", IDLE_SECONDS)
    defer = max(_minutes(config, "push_defer_minutes", MAX_DEFER_SECONDS), idle)
    force = max(_minutes(config, "push_force_minutes", FORCE_SEND_SECONDS), defer)
    return Settings(idle, defer, force)


def decide(state: SessionState, elapsed: float, settings: Settings) -> str:
    """根据会话状态与排队时长决定下一步动作。

    Args:
        state: 当前会话状态。
        elapsed: 从入队到现在经过的秒数。
        settings: 归一化后的阈值。

    Returns:
        `SEND` / `SEND_RELAXED` / `SEND_FORCED` / `WAIT`。
    """
    if not state.busy:
        if state.idle_seconds is None or state.idle_seconds >= settings.idle_seconds:
            return SEND
        if elapsed >= settings.defer_seconds:
            return SEND_RELAXED
    if elapsed >= settings.force_seconds:
        return SEND_FORCED
    return WAIT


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
    队列永久卡死。旧版 AstrBot 没有 `conversation_store`：既判断不了忙，
    也无法保证追加历史后不刷新 `updated_at`，因此旧版不启用静默窗口。
    """
    cid = await _current_conversation_id(context, umo)
    if not cid:
        return False, None
    db = context.get_db()
    store = getattr(db, "conversation_store", None)
    if store is None:
        return False, None
    try:
        started = await store.events(
            cid, event_type="turn.started", descending=True, limit=1
        )
        finished = await store.events(
            cid, event_type="turn.finished", descending=True, limit=1
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"[watchdoc] 读取 {umo} 会话事件失败: {exc}")
        return False, None
    if not started:
        return False, None
    busy = not finished or finished[0].seq < started[0].seq
    # 只认 turn 结束时间：插件自己建会话/追加历史不会刷新它，
    # 不会出现「推送一次、下一条又要再等 5 分钟」的自我节流
    last = _as_utc(finished[0].created_at) if finished else None
    return busy, last


async def inspect(context: Context, umo: str) -> SessionState:
    """读取一次会话状态；内部只查一遍事件表。

    Args:
        context: 插件上下文。
        umo: 会话标识。

    Returns:
        当前会话状态。
    """
    busy, last = await _state(context, umo)
    idle = (
        None if last is None else max(0.0, (datetime.now(UTC) - last).total_seconds())
    )
    return SessionState(busy, idle)


async def turn_active(context: Context, umo: str) -> bool:
    """该会话是否有未结束的 Agent turn。

    Args:
        context: 插件上下文。
        umo: 会话标识。

    Returns:
        有进行中的 turn 返回 True。
    """
    return (await inspect(context, umo)).busy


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
    return (await inspect(context, umo)).idle_seconds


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
    state = await inspect(context, umo)
    if state.busy:
        return False
    required = IDLE_SECONDS if idle_seconds_required is None else idle_seconds_required
    return state.idle_seconds is None or state.idle_seconds >= required
