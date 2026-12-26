"""Stable, non-secret error objects exposed by MCP and the CLI."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any


SENSITIVE_KEY_RE = re.compile(
    r"(?:^|_|-)(?:cookie|cookies|authorization|proxy-authorization|set-cookie|"
    r"skey|p_skey|pt4_token|g_tk|p_uin|hostuin|host_uin|uin)(?:$|_|-)",
    re.IGNORECASE,
)
SENSITIVE_QUERY_RE = re.compile(
    r"(?i)(skey|p_skey|pt4_token|g_tk|cookie|authorization|access_token)"
    r"(\s*[=:]\s*)([^&\s,;\"'}]+)"
)
COOKIE_HEADER_RE = re.compile(r"(?i)((?:set-)?cookie\s*:\s*)[^\r\n]+")


def redact_text(value: str) -> str:
    cleaned = COOKIE_HEADER_RE.sub(r"\1[REDACTED]", value)
    return SENSITIVE_QUERY_RE.sub(r"\1\2[REDACTED]", cleaned)


def sanitize_for_output(value: Any) -> Any:
    """Recursively remove credential-bearing keys and redact inline values."""

    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for key, item in value.items():
            key_text = str(key)
            if SENSITIVE_KEY_RE.search(key_text):
                continue
            cleaned[key_text] = sanitize_for_output(item)
        return cleaned
    if isinstance(value, (list, tuple, set)):
        return [sanitize_for_output(item) for item in value]
    if isinstance(value, str):
        return redact_text(value)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return f"[redacted-{type(value).__name__}]"


@dataclass(slots=True)
class QZoneError(RuntimeError):
    code: str
    message: str
    details: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        RuntimeError.__init__(self, self.message)

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": False,
            "error": {
                "code": self.code,
                "message": redact_text(self.message),
                "details": sanitize_for_output(self.details),
            },
        }


def error_response(code: str, message: str, **details: Any) -> dict[str, Any]:
    return QZoneError(code, message, dict(details)).as_dict()

