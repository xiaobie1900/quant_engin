"""Append-first, sequence-numbered, size-rotating file logger for PA and EC engines.

Writes stdout/stderr transparently to both the original stream (preserving dashboard SSE
streaming and console output) and a size-bounded rotating file handler under isolated folders:
  - Perpetual contracts : `<log_dir>/perpetual/<NNN>_<YYYYMMDD_HHMMSS>_demo.log` | `mainnet.log`
  - Event contracts     : `<log_dir>/event_contract/<NNN>_<YYYYMMDD_HHMMSS>_demo.log` | `mainnet.log`

Behavior:
  - On process startup (first log write), reuses and appends to the latest active log file
    for the same product line & environment as long as it has not reached `max_bytes` (default 10 MB).
  - When a file reaches `max_bytes`, rolls over to a new file with an auto-incrementing 3-digit
    sequence prefix that cycles within `001`..`999` (persisted via `.log_seq_<env>`).
  - Oldest files beyond `backup_count + 1` are pruned in chronological order (safe across 999 -> 001 wrap).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
from pathlib import Path
import re
import sys
import threading
from typing import Literal, TextIO

from quant_engine.domain.enums import EnvMode

ProductLineLiteral = Literal["perpetual", "event_contract"]
CST = timezone(timedelta(hours=8))
LOG_SEQ_MAX = 999  # Cycle 001..999 (always 3 digits, bounded under 1000)


class _CSTFormatter(logging.Formatter):
    """Formatter emitting local UTC+8 timestamps for easy operational correlation."""

    def formatTime(self, record: logging.LogRecord, datefmt: str | None = None) -> str:
        dt = datetime.fromtimestamp(record.created, tz=CST)
        return dt.strftime(datefmt or "%Y-%m-%d %H:%M:%S")


class TimestampSizeRotatingHandler(logging.Handler):
    """Append-first size-rotating handler with cycling 3-digit sequence prefix (`001`..`999`)."""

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
        self._seq_file = self._dir / f".log_seq_{env_name}"
        self._seq_re = re.compile(
            rf"^(?P<seq>\d{{3}})_(?P<ts>\d{{8}}_\d{{6}})(?:_(?P<dup>\d{{2}}))?_{re.escape(env_name)}\.log$"
        )
        self._legacy_re = re.compile(
            rf"^(?P<ts>\d{{8}}_\d{{6}})(?:_(?P<dup>\d{{2}}))?_{re.escape(env_name)}\.log$"
        )

    @property
    def current_path(self) -> Path | None:
        return self._current_path

    def _file_sort_key(self, path: Path, last_seq: int = 0) -> tuple[str, int, int, int]:
        """Sort strictly chronologically so pruning & reuse stay accurate across 999 -> 001 wrap."""
        try:
            mtime_ns = path.stat().st_mtime_ns
        except OSError:
            mtime_ns = 0
        m = self._seq_re.match(path.name)
        if m:
            dup = int(m.group("dup")) if m.group("dup") else 0
            seq = int(m.group("seq"))
            seq_rank = ((seq - (last_seq + 1)) % LOG_SEQ_MAX) if last_seq else seq
            return (m.group("ts"), dup, mtime_ns, seq_rank)
        ml = self._legacy_re.match(path.name)
        if ml:
            dup = int(ml.group("dup")) if ml.group("dup") else 0
            return (ml.group("ts"), dup, mtime_ns, -1)
        return ("", 0, mtime_ns, -1)

    def _list_seq_files(self, last_seq: int | None = None) -> list[Path]:
        if last_seq is None:
            last_seq = self._peek_seq_file()
        return sorted(
            (p for p in self._dir.glob(f"*_{self._env_name}.log") if self._seq_re.match(p.name)),
            key=lambda p: self._file_sort_key(p, last_seq),
        )

    def _list_all_env_files(self) -> list[Path]:
        last_seq = self._peek_seq_file()
        return sorted(
            (
                p
                for p in self._dir.glob(f"*_{self._env_name}.log")
                if self._seq_re.match(p.name) or self._legacy_re.match(p.name)
            ),
            key=lambda p: self._file_sort_key(p, last_seq),
        )

    def _peek_seq_file(self) -> int:
        if self._seq_file.exists():
            try:
                val = int(self._seq_file.read_text(encoding="utf-8").strip())
                if 1 <= val <= LOG_SEQ_MAX:
                    return val
            except Exception:
                pass
        return 0

    def _read_last_seq(self) -> int:
        val = self._peek_seq_file()
        if val:
            return val
        # Seed from newest seq-prefixed file if state file is missing
        seq_files = self._list_seq_files(last_seq=0)
        if seq_files:
            m = self._seq_re.match(seq_files[-1].name)
            if m:
                return max(1, min(LOG_SEQ_MAX, int(m.group("seq"))))
        return 0

    def _write_last_seq(self, seq: int) -> None:
        try:
            self._seq_file.write_text(str(seq), encoding="utf-8")
        except OSError:
            pass

    def _next_log_path(self, ts_epoch: float) -> tuple[int, Path]:
        next_seq = (self._read_last_seq() % LOG_SEQ_MAX) + 1
        stamp = datetime.fromtimestamp(ts_epoch, tz=CST).strftime("%Y%m%d_%H%M%S")
        candidate = self._dir / f"{next_seq:03d}_{stamp}_{self._env_name}.log"
        suffix = 1
        while candidate.exists():
            candidate = self._dir / f"{next_seq:03d}_{stamp}_{suffix:02d}_{self._env_name}.log"
            suffix += 1
        return next_seq, candidate

    def _prune_old_files(self) -> None:
        max_files = self._backup_count + 1
        existing = self._list_all_env_files()
        while len(existing) > max_files:
            oldest = existing.pop(0)
            if self._current_path is not None and oldest == self._current_path:
                continue
            try:
                oldest.unlink()
            except OSError:
                pass

    def _try_resume_latest_file(self, incoming_bytes: int) -> bool:
        """Reopen the latest seq-prefixed log file in append mode if it fits within max_bytes."""
        seq_files = self._list_seq_files()
        if not seq_files:
            return False
        latest = seq_files[-1]
        try:
            size = latest.stat().st_size
        except OSError:
            return False
        if size > 0 and size + incoming_bytes > self._max_bytes:
            return False
        self._current_path = latest
        self._stream = latest.open("a", encoding=self._encoding)
        self._current_size = size
        return True

    def _open_new_file(self, ts_epoch: float) -> None:
        if self._stream is not None:
            try:
                self._stream.flush()
                self._stream.close()
            except Exception:
                pass
            self._stream = None
        next_seq, new_path = self._next_log_path(ts_epoch)
        self._current_path = new_path
        self._stream = self._current_path.open("a", encoding=self._encoding)
        self._current_size = 0
        self._write_last_seq(next_seq)
        self._prune_old_files()

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = self.format(record) + "\n"
            msg_bytes = len(msg.encode(self._encoding, errors="replace"))
            if self._stream is None:
                if not self._try_resume_latest_file(msg_bytes):
                    self._open_new_file(record.created)
            elif self._current_size > 0 and self._current_size + msg_bytes > self._max_bytes:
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
        return self.log_dir / f"<NNN>_<YYYYMMDD_HHMMSS>_{self._env_name}.log"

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
    `<NNN>_<YYYYMMDD_HHMMSS>_<demo|mainnet>.log` (NNN cycles 001..999) inside
    `<log_dir>/<product_line>/`. Subsequent restarts append to the latest active
    file until it reaches `max_bytes`.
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
