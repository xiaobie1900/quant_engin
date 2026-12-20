"""Timestamp-prefixed size-rotating file logger for perpetual (PA) and event contract (EC) engines.

Writes stdout/stderr transparently to both the original stream (preserving dashboard SSE
streaming and console output) and a size-bounded rotating file handler under isolated folders:
  - Perpetual contracts : `<log_dir>/perpetual/<YYYYMMDD_HHMMSS>_demo.log` | `mainnet.log`
  - Event contracts     : `<log_dir>/event_contract/<YYYYMMDD_HHMMSS>_demo.log` | `mainnet.log`

Each log file is named with the exact UTC+8 creation timestamp of its first written log line.
When the active file reaches `max_bytes` (default 10 MB), it closes and switches to a brand-new
file named after the new file's first log timestamp, pruning oldest files beyond `backup_count`.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
from pathlib import Path
import sys
import threading
from typing import Literal, TextIO

from quant_engine.domain.enums import EnvMode

ProductLineLiteral = Literal["perpetual", "event_contract"]
CST = timezone(timedelta(hours=8))


class _CSTFormatter(logging.Formatter):
    """Formatter emitting local UTC+8 timestamps for easy operational correlation."""

    def formatTime(self, record: logging.LogRecord, datefmt: str | None = None) -> str:
        dt = datetime.fromtimestamp(record.created, tz=CST)
        return dt.strftime(datefmt or "%Y-%m-%d %H:%M:%S")


class TimestampSizeRotatingHandler(logging.Handler):
    """Size-bounded file handler whose filename prefix is the first-write timestamp (`YYYYMMDD_HHMMSS`)."""

    def __init__(
        self,
        log_dir: Path,
        env_name: str,
        *,
        max_bytes: int = 10 * 1024 * 1024,
        backup_count: int = 10,
        encoding: str = "utf-8",
    ) -> None:
        super().__init__()
        self._dir = log_dir
        self._dir.mkdir(parents=True, exist_ok=True)
        self._env_name = env_name
        self._max_bytes = max(1024, int(max_bytes))
        self._backup_count = max(1, int(backup_count))
        self._encoding = encoding
        self._stream: TextIO | None = None
        self._current_path: Path | None = None
        self._current_size: int = 0

    @property
    def current_path(self) -> Path | None:
        return self._current_path

    def _next_log_path(self, ts_epoch: float) -> Path:
        stamp = datetime.fromtimestamp(ts_epoch, tz=CST).strftime("%Y%m%d_%H%M%S")
        candidate = self._dir / f"{stamp}_{self._env_name}.log"
        suffix = 1
        while candidate.exists():
            candidate = self._dir / f"{stamp}_{suffix:02d}_{self._env_name}.log"
            suffix += 1
        return candidate

    def _prune_old_files(self) -> None:
        max_files = self._backup_count + 1
        existing = sorted(
            self._dir.glob(f"*_{self._env_name}.log"),
            key=lambda p: p.name,
        )
        while len(existing) > max_files:
            oldest = existing.pop(0)
            if self._current_path is not None and oldest == self._current_path:
                continue
            try:
                oldest.unlink()
            except OSError:
                pass

    def _open_new_file(self, ts_epoch: float) -> None:
        if self._stream is not None:
            try:
                self._stream.flush()
                self._stream.close()
            except Exception:
                pass
            self._stream = None
        self._current_path = self._next_log_path(ts_epoch)
        self._stream = self._current_path.open("a", encoding=self._encoding)
        self._current_size = 0
        self._prune_old_files()

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = self.format(record) + "\n"
            msg_bytes = len(msg.encode(self._encoding, errors="replace"))
            if self._stream is None or (
                self._current_size > 0 and self._current_size + msg_bytes > self._max_bytes
            ):
                self._open_new_file(record.created)
            assert self._stream is not None
            self._stream.write(msg)
            self._stream.flush()
            self._current_size += msg_bytes
        except Exception:
            self.handleError(record)

    def flush(self) -> None:
        if self._stream is not None:
            try:
                self._stream.flush()
            except Exception:
                pass

    def close(self) -> None:
        try:
            if self._stream is not None:
                self._stream.flush()
                self._stream.close()
                self._stream = None
        finally:
            super().close()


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
        log_dir: Path,
        env_name: str,
        logger: logging.Logger,
        handler: TimestampSizeRotatingHandler,
        orig_stdout: TextIO,
        orig_stderr: TextIO,
        tee_stdout: _RotatingTeeStream,
        tee_stderr: _RotatingTeeStream,
    ) -> None:
        self.log_dir = log_dir
        self._env_name = env_name
        self._logger = logger
        self._handler = handler
        self._orig_stdout = orig_stdout
        self._orig_stderr = orig_stderr
        self._tee_stdout = tee_stdout
        self._tee_stderr = tee_stderr
        self._closed = False

    @property
    def log_path(self) -> Path:
        """Return active log file path once created, or directory pattern before first write."""
        if self._handler.current_path is not None:
            return self._handler.current_path
        return self.log_dir / f"<YYYYMMDD_HHMMSS>_{self._env_name}.log"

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


def resolve_engine_log_dir(
    log_dir: Path | str,
    product_line: ProductLineLiteral,
) -> Path:
    """Resolve isolated log directory by product line (perpetual vs event_contract)."""
    return Path(log_dir) / product_line


def install_process_file_logger(
    product_line: ProductLineLiteral,
    env_mode: EnvMode,
    *,
    log_dir: Path | str = "logs",
    max_bytes: int = 10 * 1024 * 1024,
    backup_count: int = 10,
) -> ProcessFileLogHandle:
    """Install a timestamp-prefixed size-rotating file logger mirroring sys.stdout and sys.stderr.

    Files are lazily created on the first written log line with filename
    `<YYYYMMDD_HHMMSS>_<demo|mainnet>.log` inside `<log_dir>/<product_line>/`.
    """
    target_dir = resolve_engine_log_dir(log_dir, product_line)
    env_name = "mainnet" if env_mode is EnvMode.MAINNET else "demo"

    logger_name = f"quant_engine.runtime.{product_line}.{env_name}.{id(target_dir)}.{threading.get_ident()}"
    logger = logging.getLogger(logger_name)
    logger.setLevel(logging.INFO)
    logger.propagate = False

    handler = TimestampSizeRotatingHandler(
        log_dir=target_dir,
        env_name=env_name,
        max_bytes=max_bytes,
        backup_count=backup_count,
        encoding="utf-8",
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
        log_dir=target_dir,
        env_name=env_name,
        logger=logger,
        handler=handler,
        orig_stdout=orig_stdout,
        orig_stderr=orig_stderr,
        tee_stdout=tee_stdout,
        tee_stderr=tee_stderr,
    )
