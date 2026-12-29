"""Watchdoc ↔ meme_manager 桥接：总结推送后按 meme_manager 自身配置追加一张表情包。

通过 AstrBot 插件间服务 ``anka/meme_manager:meme-send`` 调用 Meme Manager：
- 不依赖 ``AstrMessageEvent``，不导入 meme_manager 私有模块，也不构造合成事件；
- 选包、会话 / 人格解析、选图器、概率门控、数量限制及「仅通过工具发送表情」
  策略全部由 Meme Manager 服务端按自身配置处理；
- 未安装、未启用、服务不可用、跳过或发送失败时统一返回 ``False``，不阻断推送。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from astrbot.api import logger

try:
    from astrbot.api.star import ServiceUnavailableError
except ImportError:  # AstrBot < 4.30.4 尚无插件服务

    class ServiceUnavailableError(RuntimeError):  # type: ignore[no-redef]
        """Fallback when plugin services are unavailable."""


if TYPE_CHECKING:
    from astrbot.core.star.context import Context

MEME_PLUGIN_ID = "anka/meme_manager"
MEME_SEND_SERVICE_ID = "meme-send"

_SKIP_REASONS = {
    "tool_only": "meme_manager 已开启「仅通过工具发送表情」，跳过表情发送",
    "limit": "meme_manager 表情发送数量上限为 0，跳过表情发送",
    "probability": "未命中 meme_manager 表情发送概率，跳过表情发送",
    "selector_disabled": "meme_manager 未启用辅助选图，跳过表情发送",
    "selector_unavailable": "meme_manager 选图器不可用，跳过表情发送",
    "no_match": "meme_manager 未选中合适的表情包，跳过表情发送",
}
_ERROR_REASONS = {
    "invalid_request": "meme_manager 拒绝了请求参数",
    "selection_failed": "meme_manager 选图失败",
    "send_failed": "meme_manager 发送表情失败",
}


class MemeBridge:
    """封装 Watchdoc 调用 meme_manager ``meme-send`` 服务的全部逻辑。"""

    def __init__(self, context: Context) -> None:
        self._context = context
        self._warned: set[str] = set()

    def _warn_once(self, key: str, message: str, *, warning: bool = True) -> None:
        """同类提示只输出一次，避免每个推送会话都刷日志。"""
        if key in self._warned:
            return
        self._warned.add(key)
        if warning:
            logger.warning(message)
        else:
            logger.debug(message)

    async def send_meme(self, *, summary_text: str, umo: str) -> bool:
        """按 meme_manager 自身配置，给一条总结追加表情包。

        Args:
            summary_text: 本次推送的文档变更总结文本，作为选图上下文。
            umo: 推送目标会话的统一消息来源（platform:type:session）。

        Returns:
            成功发送至少一张表情包时返回 ``True``；跳过、失败或服务不可用时
            返回 ``False``，绝不向调用方抛异常。
        """
        umo = str(umo or "").strip()
        text = str(summary_text or "").strip()
        if not umo or not text:
            return False

        registry = getattr(self._context, "service", None)
        if registry is None:
            self._warn_once(
                "service_registry",
                "[watchdoc] 当前 AstrBot 不支持插件间服务（需 >=4.30.4），跳过表情发送",
                warning=False,
            )
            return False

        try:
            service = await registry.require(
                MEME_PLUGIN_ID, MEME_SEND_SERVICE_ID, timeout=0
            )
        except ServiceUnavailableError:
            self._warn_once(
                "unavailable",
                "[watchdoc] meme_manager meme-send 服务不可用"
                "（需已安装并启用 meme_manager >=5.6.0），跳过表情发送",
                warning=False,
            )
            return False
        except Exception as exc:  # noqa: BLE001
            self._warn_once(
                "require_error", f"[watchdoc] 获取 meme_manager 服务失败: {exc}"
            )
            return False

        try:
            result = await service.send_meme(umo=umo, text=text)
        except ServiceUnavailableError:
            self._warn_once(
                "unavailable_during_send",
                "[watchdoc] meme_manager 服务在调用期间不可用，跳过表情发送",
                warning=False,
            )
            return False
        except Exception as exc:  # noqa: BLE001
            self._warn_once(
                "send_error", f"[watchdoc] meme_manager 发送表情异常: {exc}"
            )
            return False

        return self._handle_result(result)

    def _handle_result(self, result: Any) -> bool:
        if not isinstance(result, dict):
            self._warn_once(
                "invalid_result",
                f"[watchdoc] meme_manager 返回了无效结果: {result!r}",
            )
            return False

        status = str(result.get("status") or "")
        reason = str(result.get("reason") or "")
        raw_sent = result.get("sent")
        if isinstance(raw_sent, bool):
            sent = 0
        else:
            try:
                sent = int(raw_sent or 0)
            except (TypeError, ValueError):
                sent = 0

        if sent > 0:
            # 部分发送失败时 sent 仍可能为正数；只要已发出图片就不再重试。
            logger.debug(f"[watchdoc] meme_manager 已发送 {sent} 张表情包")
            return True
        if status == "skipped":
            logger.info(
                "[watchdoc] "
                + _SKIP_REASONS.get(
                    reason, f"meme_manager 跳过表情发送: {reason or 'unknown'}"
                )
            )
            return False
        if status == "error":
            self._warn_once(
                f"error:{reason}",
                "[watchdoc] "
                + _ERROR_REASONS.get(
                    reason, f"meme_manager 发送表情失败: {reason or 'unknown'}"
                ),
            )
            return False

        self._warn_once(
            f"unexpected:{status}:{reason}",
            "[watchdoc] meme_manager 返回未预期的发送结果: "
            f"status={status!r} reason={reason!r} sent={sent}",
        )
        return False
