"""Tests for size-rotating process file logger across perpetual and event contract engines."""

from pathlib import Path
import sys

from quant_engine.domain.enums import EnvMode
from quant_engine.storage.file_logger import (
    install_process_file_logger,
    resolve_engine_log_path,
)


def test_log_paths_are_isolated_by_product_and_env(tmp_path: Path) -> None:
    pa_demo = resolve_engine_log_path(tmp_path, "perpetual", EnvMode.DEMO)
    pa_live = resolve_engine_log_path(tmp_path, "perpetual", EnvMode.MAINNET)
    ec_demo = resolve_engine_log_path(tmp_path, "event_contract", EnvMode.DEMO)
    ec_live = resolve_engine_log_path(tmp_path, "event_contract", EnvMode.MAINNET)

    assert pa_demo == tmp_path / "perpetual" / "demo.log"
    assert pa_live == tmp_path / "perpetual" / "mainnet.log"
    assert ec_demo == tmp_path / "event_contract" / "demo.log"
    assert ec_live == tmp_path / "event_contract" / "mainnet.log"
    assert pa_demo.parent != ec_demo.parent


def test_rotating_logger_rolls_over_when_size_limit_reached(tmp_path: Path) -> None:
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

    files = sorted((tmp_path / "event_contract").glob("demo.log*"))
    # Base file + up to 3 rotated backups
    assert len(files) >= 2
    assert len(files) <= 4
    combined = "\n".join(p.read_text(encoding="utf-8") for p in files)
    assert "TEST-LINE-059" in combined
    assert "STDERR-SAMPLE" in combined
