"""Tests for timestamp-prefixed size-rotating process file logger."""

from pathlib import Path
import re
import sys

from quant_engine.domain.enums import EnvMode
from quant_engine.storage.file_logger import (
    install_process_file_logger,
    resolve_engine_log_dir,
)

TIMESTAMP_LOG_RE = re.compile(r"^\d{8}_\d{6}(?:_\d{2})?_(demo|mainnet)\.log$")


def test_log_dirs_are_isolated_by_product_and_lazy_created_with_timestamp(tmp_path: Path) -> None:
    pa_dir = resolve_engine_log_dir(tmp_path, "perpetual")
    ec_dir = resolve_engine_log_dir(tmp_path, "event_contract")
    assert pa_dir != ec_dir

    handle = install_process_file_logger("perpetual", EnvMode.MAINNET, log_dir=tmp_path)
    try:
        # Before first write, no log file has been created yet
        assert list(pa_dir.glob("*_mainnet.log")) == []
        print("[PA-MAINNET] first log line")
        created = list(pa_dir.glob("*_mainnet.log"))
        assert len(created) == 1
        assert TIMESTAMP_LOG_RE.match(created[0].name)
        assert handle.log_path == created[0]
    finally:
        handle.close()


def test_rotating_logger_rolls_over_to_new_timestamped_files(tmp_path: Path) -> None:
    handle = install_process_file_logger(
        "event_contract",
        EnvMode.DEMO,
        log_dir=tmp_path,
        max_bytes=1024,
        backup_count=3,
    )
    try:
        for i in range(60):
            print(f"[TEST-LINE-{i:03d}] " + ("X" * 60))
        print("STDERR-SAMPLE", file=sys.stderr)
    finally:
        handle.close()

    files = sorted((tmp_path / "event_contract").glob("*_demo.log"))
    # Base file + up to 3 rotated files = at most 4 files retained
    assert len(files) >= 2
    assert len(files) <= 4
    for f in files:
        assert TIMESTAMP_LOG_RE.match(f.name)
    combined = "\n".join(p.read_text(encoding="utf-8") for p in files)
    assert "TEST-LINE-059" in combined
    assert "STDERR-SAMPLE" in combined
