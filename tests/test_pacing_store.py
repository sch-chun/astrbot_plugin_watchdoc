"""用 AstrBot 4.30 真实会话事件库验证推送节流的前提。

单元测试用替身覆盖分支，这里锁住两个外部契约：会话事件里
`turn.started` / `turn.finished` 的先后能判定「是否在跑」，以及
`add_message_pair` 的 append-only 写入不会刷新 `updated_at`。
AstrBot 改动这两个语义时，本文件应当先失败。
"""

from __future__ import annotations

import pytest

pytest.importorskip("astrbot.core.db.sqlite")

from astrbot.core.agent.conversation_events import ConversationEventWriter
from astrbot.core.conversation_mgr import ConversationManager
from astrbot.core.db.sqlite import SQLiteDatabase
from astrbot_plugin_watchdoc.src import pacing, storage

UMO = "webchat:FriendMessage:pacing-test"


class _ManagerShim:
    """只实现 pacing / storage 用到的会话管理器入口。"""

    def __init__(self, real: ConversationManager, cid: str):
        self._real = real
        self._cid = cid

    async def get_curr_conversation_id(self, umo: str) -> str:
        return self._cid

    async def add_message_pair(self, cid, user_message, assistant_message):
        await self._real.add_message_pair(cid, user_message, assistant_message)


class _ContextShim:
    def __init__(self, db: SQLiteDatabase, manager: _ManagerShim):
        self.conversation_manager = manager
        self._db = db

    def get_db(self) -> SQLiteDatabase:
        return self._db


async def _make_context(tmp_path):
    db = SQLiteDatabase(str(tmp_path / "data.db"))
    await db.initialize()
    conv = await db.create_conversation(
        user_id=UMO,
        platform_id="webchat",
        content=[
            {"role": "user", "content": "帮我盯着这篇文档"},
            {"role": "assistant", "content": "好的，已加入监控。"},
        ],
    )
    cid = conv.conversation_id
    ctx = _ContextShim(db, _ManagerShim(ConversationManager(db), cid))
    return db, cid, ctx


async def test_turn_events_drive_busy_and_idle(tmp_path):
    db, cid, ctx = await _make_context(tmp_path)
    try:
        assert await pacing.turn_active(ctx, UMO) is False
        assert await pacing.ready(ctx, UMO, pacing.DEFAULT_SETTINGS) is True

        writer = ConversationEventWriter(
            db.conversation_store, await db.conversation_store.read(cid)
        )
        await writer.start_turn({"umo": UMO})
        assert await pacing.turn_active(ctx, UMO) is True
        assert await pacing.ready(ctx, UMO, pacing.DEFAULT_SETTINGS) is False

        await writer.finish_turn("completed")
        assert await pacing.turn_active(ctx, UMO) is False
        # 刚结束，5 分钟静默窗口未满
        assert await pacing.ready(ctx, UMO, pacing.DEFAULT_SETTINGS) is False
    finally:
        await db.engine.dispose()


async def test_append_history_is_append_only(tmp_path):
    db, cid, ctx = await _make_context(tmp_path)
    try:
        before = await db.get_conversation_by_id(cid=cid)
        await storage.append_to_history(ctx, UMO, "示例文档", "https://x", "正文摘要")
        after = await db.get_conversation_by_id(cid=cid)

        roles = [item.get("role") for item in (after.content or [])][-2:]
        assert roles == ["user", "assistant"]
        # 插件自己的写入不能刷新会话活动时间，否则下一条推送会被自我节流
        assert after.updated_at == before.updated_at
    finally:
        await db.engine.dispose()
