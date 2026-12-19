"""Keep BKK API keys out of access logs."""

from __future__ import annotations

import logging
import re

_QUERY_KEY = re.compile(r"((?:bkk_api_key|api_key|key)=)([^&\s]+)", re.IGNORECASE)


class RedactKeysFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = _QUERY_KEY.sub(r"\1[redacted]", record.msg)
        if record.args:
            if isinstance(record.args, dict):
                record.args = {
                    key: _QUERY_KEY.sub(r"\1[redacted]", value) if isinstance(value, str) else value
                    for key, value in record.args.items()
                }
            elif isinstance(record.args, tuple):
                record.args = tuple(
                    _QUERY_KEY.sub(r"\1[redacted]", value) if isinstance(value, str) else value
                    for value in record.args
                )
        return True


def install_redacting_access_log() -> None:
    for name in ("uvicorn.access", "uvicorn.error", "gunicorn.access", "smartopert_bkk_mcp"):
        logger = logging.getLogger(name)
        if not any(isinstance(item, RedactKeysFilter) for item in logger.filters):
            logger.addFilter(RedactKeysFilter())
