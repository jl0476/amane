"""Pydantic 校验错误的对外文本: 只保留字段路径与原因."""

from pydantic import ValidationError


def format_validation_error(error: ValidationError) -> str:
    """422 detail / 日志用的可读文本; 不含 ``input_value`` 与文档链接, 避免回显 cookie 等明文."""
    messages = [
        f"{'.'.join(str(part) for part in item['loc']) or '<root>'}: {item['msg']}"
        for item in error.errors(include_input=False, include_url=False, include_context=False)
    ]
    return "; ".join(messages) if messages else str(error)
