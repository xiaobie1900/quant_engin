"""Rotating file logger for perpetual (PA) and event contract (EC) live/demo engines.

Writes stdout/stderr transparently to both the original stream (preserving dashboard SSE
streaming and console output) and a size-bounded RotatingFileHandler under isolated folders:
  - Perpetual contracts : `<log_dir>/perpetual/demo.log` | `mainnet.log`
  - Event contracts     : `<log_dir>/event_contract/demo.log` | `mainnet.log`
When a file reaches `max_bytes` (default 10 MB), it automatically rolls over to `.1`, `.2`,
..., up to `backup_count` files.
"""

from __future__ import annotations

from datetime import datetime, timezone, timedelta
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import sys
import threading
from typing import Literal, TextIO

from quant_engine.domain.enums import EnvMode

ProductLineLiteral = Literal["perpetual", "event_contract"]
CST = timezone(timedelta(hours=8))


class _RotatingTeeStream:
    """Thread-safe stream wrapper that mirrors writes to both the original stream and a logger."""

    def __init__(
        self,
        original: TextIO,
        logger: logging.Logger,
        level: int,
        lock: threading.Lock,
    ) -> None:
        self._original = original
        self._logger = logger
        self._level = level
        self._lock = lock
        self._buffer = ""

    def write(self, data: str) -> int:
        if not data:
            return 0
        written = self._original.write(data)
        self._original.flush()
        with self._lock:
            self._buffer += data
            while "\n" in self._buffer:
                line, self._buffer = self._buffer.split("\n", 1)
                cleaned = line.rstrip("\r")
                if cleaned:
                    self._logger.log(self._level, cleaned)
        return written

    def flush(self) -> None:
        self._original.flush()
        with self._lock:
            cleaned = self._buffer.rstrip("\r\n")
            if cleaned:
                self._logger.log(self._level, cleaned)
            self._buffer = ""
        for h in self._logger.handlers:
            h.flush()

    def isatty(self) -> bool:
        return bool(getattr(self._original, "isatty", lambda: False)())

    @property
    def encoding(self) -> str:
        return getattr(self._original, "encoding", "utf-8")

    def __getattr__(self, name: str) -> object:
        return getattr(self._original, name)


class ProcessFileLogHandle:
    """Handle returned by `install_process_file_logger` for clean teardown and inspection."""

    def __init__(
        self,
        log_path: Path,
        logger: logging.Logger,
        handler: RotatingFileHandler,
        orig_stdout: TextIO,
        orig_stderr: TextIO,
        tee_stdout: _RotatingTeeStream,
        tee_stderr: _RotatingTeeStream,
    ) -> None:
        self.log_path = log_path
        self._logger = logger
        self._handler = handler
        self._orig_stdout = orig_stdout
        self._orig_stderr = orig_stderr
        self._tee_stdout = tee_stdout
        self._tee_stderr = tee_stderr
        self._closed = False

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._tee_stdout.flush()
            self._tee_stderr.flush()
        except Exception:
            pass
        if sys.stdout is self._tee_stdout:
            sys.stdout = self._orig_stdout
        if sys.stderr is self._tee_stderr:
            sys.stderr = self._orig_stderr
        self._logger.removeHandler(self._handler)
        self._handler.close()


class _CSTFormatter(logging.Formatter):
    """Formatter emitting local UTC+8 timestamps for easy operational correlation."""

    def formatTime(self, record: logging.LogRecord, datefmt: str | None = None) -> str:
        dt = datetime.fromtimestamp(record.created, tz=CST)
        return dt.strftime(datefmt or "%Y-%m-%d %H:%M:%S")


def resolve_engine_log_path(
    log_dir: Path | str,
    product_line: ProductLineLiteral,
    env_mode: EnvMode,
) -> Path:
    """Resolve isolated log file path by product line (perpetual vs event_contract) and env."""
    env_name = "mainnet" if env_mode is EnvMode.MAINNET else "demo"
    return Path(log_dir) / product_line / f"{env_name}.log"


def install_process_file_logger(
    product_line: ProductLineLiteral,
    env_mode: EnvMode,
    *,
    log_dir: Path | str = "logs",
    max_bytes: int = 10 * 1024 * 1024,
    backup_count: int = 10,
) -> ProcessFileLogHandle:
    """Install a size-rotating file logger mirroring sys.stdout and sys.stderr.

    Args:
        product_line: `"perpetual"` or `"event_contract"` (stored in separate subdirectories).
        env_mode: `EnvMode.DEMO` (`demo.log`) or `EnvMode.MAINNET` (`mainnet.log`).
        log_dir: Root directory for runtime logs (default `"logs"`).
        max_bytes: Maximum size per log file in bytes before rolling over (default 10 MB).
        backup_count: Maximum number of rotated backup files to retain (default 10).
    """
    log_path = resolve_engine_log_path(log_dir, product_line, env_mode)
    log_path.parent.mkdir(parents=True, exist_ok=True)

    logger_name = f"quant_engine.runtime.{product_line}.{env_mode.value.lower()}.{id(log_path)}"
    logger = logging.getLogger(logger_name)
    logger.setLevel(logging.INFO)
    logger.propagate = False

    handler = RotatingFileHandler(
        filename=str(log_path),
        mode="a",
        maxBytes=max(1024, int(max_bytes)),
        backupCount=max(1, int(backup_count)),
        encoding="utf-8",
        delay=False,
    )
    handler.setFormatter(_CSTFormatter("[%(asctime)s] [%(levelname)s] %(message)s"))
    logger.addHandler(handler)

    lock = threading.Lock()
    orig_stdout = sys.stdout
    orig_stderr = sys.stderr
    tee_stdout = _RotatingTeeStream(orig_stdout, logger, logging.INFO, lock)
    tee_stderr = _RotatingTeeStream(orig_stderr, logger, logging.ERROR, lock)
    sys.stdout = tee_stdout  # type: ignore[assignment]
    sys.stderr = tee_stderr  # type: ignore[assignment]

    return ProcessFileLogHandle(
        log_path=log_path,
        logger=logger,
        handler=handler,
        orig_stdout=orig_stdout,
        orig_stderr=orig_stderr,
        tee_stdout=tee_stdout,
        tee_stderr=tee_stderr,
    )
