"""Make request-controlled values safe to log: one line, so a value cannot forge extra log records."""


def log_safe(value: object, limit: int = 500) -> str:
    text = str(value)
    if len(text) > limit:
        text = text[:limit] + "..."
    return text.replace("\r", "\\r").replace("\n", "\\n")
