"""Secret redaction shared by all persistence and audit boundaries."""
from __future__ import annotations

import re
from typing import Any

_SSH_SECRET_TEXT_RE = re.compile(
    r"((?:密码|口令|password|passwd|pwd|passphrase)\s*(?:是|为|[:：])?\s*)([^\s，。；;]+)",
    re.I,
)
_SSH_PEM_RE = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]+?-----END [A-Z ]*PRIVATE KEY-----")
_SSH_SECRET_KEYS = frozenset({"password", "passphrase", "key_text"})
_SENSITIVE_KEYS = frozenset({
    "password", "passphrase", "key_text", "api_key", "apikey", "secret",
    "token", "access_token", "refresh_token", "tencent_key", "weather_key",
})


def redact_ssh_secrets(value: Any) -> Any:
    """Remove SSH passwords/private keys from data before persisting/logging.

    Preserves the historical return type: str/list/dict recursively; scalar
    values are returned unchanged. Field names such as ``password`` are masked
    even when their value does not match a textual pattern.
    """
    if isinstance(value, str):
        text = _SSH_PEM_RE.sub("[已隐藏私钥]", value)
        return _SSH_SECRET_TEXT_RE.sub(lambda m: m.group(1) + "***", text)
    if isinstance(value, list):
        return [redact_ssh_secrets(v) for v in value]
    if isinstance(value, dict):
        out = {}
        for key, val in value.items():
            if str(key) in _SSH_SECRET_KEYS and val:
                out[key] = "***"
            else:
                out[key] = redact_ssh_secrets(val)
        return out
    return value


class SecretRedactor:
    """Facade used by services for consistent secret masking.

    ``redact`` keeps the SSH semantics (required by existing sessions/stories)
    and additionally masks credential-like dictionary keys. It never mutates
    the input in place.
    """

    def redact(self, value: Any) -> Any:
        return self._walk(value)

    def _walk(self, value: Any) -> Any:
        if isinstance(value, str):
            return redact_ssh_secrets(value)
        if isinstance(value, list):
            return [self._walk(v) for v in value]
        if isinstance(value, dict):
            out = {}
            for key, val in value.items():
                if str(key).lower() in _SENSITIVE_KEYS and val:
                    out[key] = "***"
                else:
                    out[key] = self._walk(val)
            return out
        return value


REDACTOR = SecretRedactor()
