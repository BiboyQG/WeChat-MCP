from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path

_MAX_LOG_BYTES = 5_242_880
_LOG_BACKUP_COUNT = 3


def _candidate_log_dirs() -> list[Path]:
    """
    Resolve candidate log directories in priority order.

    When `WECHAT_MCP_LOG_DIR` is explicitly set, only that directory is tried.
    Otherwise, `./logs` is tried first and `~/Library/Logs/wechat_mcp` is used
    as a fallback when the working directory is read-only (e.g., `cwd="/"`
    under macOS GUI MCP hosts).
    """
    raw_env = os.environ.get("WECHAT_MCP_LOG_DIR")
    if raw_env is not None and raw_env.strip():
        return [Path(raw_env).expanduser().resolve()]

    primary = Path("logs").expanduser().resolve()
    fallback = (Path.home() / "Library" / "Logs" / "wechat_mcp").expanduser().resolve()
    if fallback == primary:
        return [primary]
    return [primary, fallback]


def _create_file_handler(
    formatter: logging.Formatter,
) -> tuple[RotatingFileHandler | None, Path | None, OSError | None]:
    last_error: OSError | None = None
    for log_dir in _candidate_log_dirs():
        try:
            log_dir.mkdir(parents=True, exist_ok=True)
            log_file = log_dir / "wechat_mcp.log"
            handler = RotatingFileHandler(
                log_file,
                maxBytes=_MAX_LOG_BYTES,
                backupCount=_LOG_BACKUP_COUNT,
                encoding="utf-8",
            )
            handler.setLevel(logging.DEBUG)
            handler.setFormatter(formatter)
            return handler, log_file, None
        except OSError as exc:
            last_error = exc
    return None, None, last_error


def setup_logging() -> logging.Logger:
    """
    Configure isolated logging to stderr (INFO+) and a rotating log file (DEBUG+).

    Disables propagation to the root logger so `MCPServer`'s root `RichHandler`
    neither double-prints `INFO+` records nor leaks `DEBUG` records to `stderr`.
    """
    logger = logging.getLogger("wechat_mcp")
    logger.propagate = False
    if logger.handlers:
        return logger

    logger.setLevel(logging.DEBUG)

    formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s - %(message)s")

    console_handler = logging.StreamHandler()
    console_handler.setLevel(logging.INFO)
    console_handler.setFormatter(formatter)
    logger.addHandler(console_handler)

    file_handler, log_file, file_error = _create_file_handler(formatter)
    if file_handler is not None:
        logger.addHandler(file_handler)
        logger.debug("Logging initialized, log file at %s", log_file)
    else:
        logger.warning(
            "File logging disabled because no writable log directory was available: %s",
            file_error,
        )

    return logger


logger = setup_logging()
