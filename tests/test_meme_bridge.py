"""MemeBridge 单元测试：验证通过 meme_manager ``meme-send`` 服务发图。

全部用例不依赖 meme_manager 实际安装，通过 Context.service 桩注入
``anka/meme_manager:meme-send`` 服务句柄，覆盖：
- 服务发现、参数透传与成功 / 部分成功判定；
- MemeResult 的 skipped / error / 非法返回处理；
- 缺少服务注册表、require 失败、调用异常等完整降级。
"""

import pytest
from astrbot_plugin_watchdoc.src import meme_bridge as bridge
from astrbot_plugin_watchdoc.src.meme_bridge import (
    MEME_PLUGIN_ID,
    MEME_SEND_SERVICE_ID,
    MemeBridge,
    ServiceUnavailableError,
)

# ---------------------------------------------------------------------------
# 桩对象
# ---------------------------------------------------------------------------


class FakeMemeService:
    def __init__(self, result=None, exc: Exception | None = None):
        self.result = (
            result
            if result is not None
            else {"status": "sent", "reason": "", "paths": [], "sent": 1}
        )
        self.exc = exc
        self.calls: list[dict] = []

    async def send_meme(self, *, umo: str, text: str):
        self.calls.append({"umo": umo, "text": text})
        if self.exc is not None:
            raise self.exc
        return self.result


class FakeRegistry:
    def __init__(self, handle=None, require_exc: Exception | None = None):
        self.handle = handle
        self.require_exc = require_exc
        self.require_calls: list[tuple[str, str, float]] = []

    async def require(self, plugin_id, service_id, *, timeout=5):
        self.require_calls.append((plugin_id, service_id, timeout))
        if self.require_exc is not None:
            raise self.require_exc
        return self.handle


class FakeContext:
    def __init__(self, service=None):
        if service is not None:
            self.service = service


def make_bridge(result=None, require_exc=None, send_exc=None):
    service = FakeMemeService(result=result, exc=send_exc)
    registry = FakeRegistry(service, require_exc=require_exc)
    return MemeBridge(FakeContext(registry)), registry, service


# ---------------------------------------------------------------------------
# 正常路径
# ---------------------------------------------------------------------------


async def test_send_meme_uses_meme_send_service():
    b, registry, service = make_bridge()
    ok = await b.send_meme(
        summary_text="文档有 3 处更新", umo="aiocqhttp:GroupMessage:1"
    )
    assert ok is True
    assert registry.require_calls == [(MEME_PLUGIN_ID, MEME_SEND_SERVICE_ID, 0)]
    assert service.calls == [
        {"umo": "aiocqhttp:GroupMessage:1", "text": "文档有 3 处更新"}
    ]


async def test_send_meme_trims_inputs():
    b, _registry, service = make_bridge()
    await b.send_meme(summary_text="  摘要  ", umo="  bot:GroupMessage:1  ")
    assert service.calls[0] == {"umo": "bot:GroupMessage:1", "text": "摘要"}


async def test_send_meme_returns_true_when_multiple_sent():
    b, _registry, _service = make_bridge(
        result={"status": "sent", "reason": "", "paths": [], "sent": 2}
    )
    assert await b.send_meme(summary_text="摘要", umo="bot:GroupMessage:1") is True


async def test_send_meme_returns_true_on_partial_sent_error():
    b, _registry, _service = make_bridge(
        result={"status": "error", "reason": "send_failed", "paths": [], "sent": 1}
    )
    assert await b.send_meme(summary_text="摘要", umo="bot:GroupMessage:1") is True


# ---------------------------------------------------------------------------
# 闸门：空参数不触碰服务
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("summary_text", "umo"),
    [
        ("", "bot:GroupMessage:1"),
        ("   ", "bot:GroupMessage:1"),
        ("摘要", ""),
        ("摘要", "   "),
        (None, "bot:GroupMessage:1"),
        ("摘要", None),
    ],
)
async def test_blank_inputs_are_noop(summary_text, umo):
    b, registry, _service = make_bridge()
    assert await b.send_meme(summary_text=summary_text, umo=umo) is False
    assert registry.require_calls == []


# ---------------------------------------------------------------------------
# MemeResult 状态处理
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "reason",
    [
        "tool_only",
        "limit",
        "probability",
        "selector_disabled",
        "selector_unavailable",
        "no_match",
        "unknown_reason",
    ],
)
async def test_skipped_result_returns_false(reason):
    b, _registry, _service = make_bridge(
        result={"status": "skipped", "reason": reason, "paths": [], "sent": 0}
    )
    assert await b.send_meme(summary_text="摘要", umo="bot:GroupMessage:1") is False


@pytest.mark.parametrize(
    "reason", ["invalid_request", "selection_failed", "send_failed"]
)
async def test_error_result_returns_false(reason):
    b, _registry, _service = make_bridge(
        result={"status": "error", "reason": reason, "paths": [], "sent": 0}
    )
    assert await b.send_meme(summary_text="摘要", umo="bot:GroupMessage:1") is False


async def test_unexpected_result_shape_returns_false():
    b, _registry, _service = make_bridge(
        result={"status": "sent", "reason": "", "paths": [], "sent": 0}
    )
    assert await b.send_meme(summary_text="摘要", umo="bot:GroupMessage:1") is False
    b2 = MemeBridge(FakeContext(FakeRegistry(FakeMemeService(result="bad"))))
    assert await b2.send_meme(summary_text="摘要", umo="bot:GroupMessage:1") is False


@pytest.mark.parametrize("value", [True, False])
async def test_bool_sent_is_not_counted_as_sent(value):
    b, _registry, _service = make_bridge(
        result={"status": "sent", "reason": "", "paths": [], "sent": value}
    )
    assert await b.send_meme(summary_text="摘要", umo="bot:GroupMessage:1") is False


# ---------------------------------------------------------------------------
# 降级：缺少注册表 / 服务不可用 / 调用异常
# ---------------------------------------------------------------------------


async def test_context_without_service_registry_returns_false():
    b = MemeBridge(FakeContext())
    assert await b.send_meme(summary_text="摘要", umo="bot:GroupMessage:1") is False


async def test_service_unavailable_on_require_returns_false():
    b, registry, _service = make_bridge(require_exc=ServiceUnavailableError("missing"))
    assert await b.send_meme(summary_text="摘要", umo="bot:GroupMessage:1") is False
    assert len(registry.require_calls) == 1


async def test_unexpected_require_error_returns_false():
    b, _registry, _service = make_bridge(require_exc=RuntimeError("boom"))
    assert await b.send_meme(summary_text="摘要", umo="bot:GroupMessage:1") is False


@pytest.mark.parametrize(
    "exc",
    [
        ServiceUnavailableError("unloaded"),
        RuntimeError("send failed"),
    ],
)
async def test_service_call_errors_return_false(exc):
    b, _registry, service = make_bridge(send_exc=exc)
    assert await b.send_meme(summary_text="摘要", umo="bot:GroupMessage:1") is False
    assert len(service.calls) == 1


async def test_exception_class_fallback_exists():
    assert issubclass(bridge.ServiceUnavailableError, Exception)
