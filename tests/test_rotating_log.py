"""Tests for append-first, sequence-numbered, size-rotating process file logger."""

from pathlib import Path
import re
import sys

from quant_engine.domain.enums import EnvMode
from quant_engine.storage.file_logger import (
    install_process_file_logger,
    resolve_engine_log_dir,
)

SEQ_TIMESTAMP_LOG_RE = re.compile(r"^(\d{3})_\d{8}_\d{6}(?:_\d{2})?_(demo|mainnet)\.log$")


def test_log_dirs_are_isolated_by_product_and_lazy_created_with_seq_timestamp(tmp_path: Path) -> None:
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
        m = SEQ_TIMESTAMP_LOG_RE.match(created[0].name)
        assert m is not None and m.group(1) == "001"
        assert handle.log_path == created[0]
    finally:
        handle.close()


def test_restart_appends_to_existing_file_until_max_bytes_for_both_products(tmp_path: Path) -> None:
    for product in ("perpetual", "event_contract"):
        h1 = install_process_file_logger(product, EnvMode.DEMO, log_dir=tmp_path, max_bytes=10 * 1024 * 1024)
        try:
            print(f"[{product}] session-1 line")
            first_path = h1.log_path
        finally:
            h1.close()

        h2 = install_process_file_logger(product, EnvMode.DEMO, log_dir=tmp_path, max_bytes=10 * 1024 * 1024)
        try:
            print(f"[{product}] session-2 appended")
            second_path = h2.log_path
        finally:
            h2.close()

        files = list((tmp_path / product).glob("*_demo.log"))
        assert len(files) == 1
        assert first_path == second_path
        content = first_path.read_text(encoding="utf-8")
        assert "session-1 line" in content
        assert "session-2 appended" in content


def test_rotating_logger_increments_seq_and_prunes_oldest(tmp_path: Path) -> None:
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

    files = list((tmp_path / "event_contract").glob("*_demo.log"))
    assert 2 <= len(files) <= 4
    seqs = []
    for f in files:
        m = SEQ_TIMESTAMP_LOG_RE.match(f.name)
        assert m is not None
        seqs.append(int(m.group(1)))
    assert len(set(seqs)) == len(seqs)
    combined = "\n".join(p.read_text(encoding="utf-8") for p in files)
    assert "TEST-LINE-059" in combined
    assert "STDERR-SAMPLE" in combined


def test_sequence_cycles_999_to_001_and_prunes_older_correctly(tmp_path: Path) -> None:
    ec_dir = resolve_engine_log_dir(tmp_path, "event_contract")
    ec_dir.mkdir(parents=True, exist_ok=True)
    # Seed state at 998 so next 3 files roll: 999 -> 001 -> 002
    (ec_dir / ".log_seq_demo").write_text("998", encoding="utf-8")

    handle = install_process_file_logger(
        "event_contract",
        EnvMode.DEMO,
        log_dir=tmp_path,
        max_bytes=1024,
        backup_count=1,  # Retain at most 2 files total
    )
    try:
        # Each formatted line is ~122 bytes -> 8 lines fit in 1024B -> 24 lines roll exactly 3 files: 999 -> 001 -> 002
        for i in range(24):
            print(f"[WRAP-{i:03d}] " + ("Y" * 80))
    finally:
        handle.close()

    files = list(ec_dir.glob("*_demo.log"))
    assert len(files) == 2
    seqs = {int(SEQ_TIMESTAMP_LOG_RE.match(f.name).group(1)) for f in files}  # type: ignore[union-attr]
    # Latest two files after 999 -> 001 -> 002 must be 001 and 002 (999 was pruned as oldest)
    assert seqs == {1, 2}
    assert (ec_dir / ".log_seq_demo").read_text(encoding="utf-8").strip() == "2"
