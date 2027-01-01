from __future__ import annotations


class CaptchaError(ValueError):
    """验证码阶段的失败，消息可直接展示给用户。

    不包含上游响应正文：极验的返回值里可能带 lot_number 等内部字段，
    这些只用于重试判断，不应进入用户提示或日志。
    """
