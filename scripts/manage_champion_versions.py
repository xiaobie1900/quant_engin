"""Champion parameter version archive & promotion CLI for isolated PA and EC databases.

Guarantees:
  - Strict physical DB separation:
      * Perpetual contracts (PA: pa_v2.1 / pa_v2 / pa_v1_mvp) -> `data/backtest.db` (`param_versions`)
      * Event contracts (EC: ec_v1)                           -> `data/event_backtest.db` (`event_param_versions`)
  - Strict strategy binding (`strategy_id`) so strategies never collide.
  - Non-destructive promotion: promoting a new champion NEVER deletes prior ACTIVE champions;
    it automatically archives them (`status='ARCHIVED'`) with an explicit CST timestamp.
  - Every saved version records both millisecond epoch (`created_at`) and CST timestamp.
"""

import argparse
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from quant_engine.config import AppConfig
from quant_engine.domain.enums import EnvMode
from quant_engine.domain.models import ParamVersionRecord
from quant_engine.storage.event_sqlite_store import EventParamVersionRecord, EventSQLiteStore
from quant_engine.storage.sqlite_store import SQLiteStore

CST = timezone(timedelta(hours=8))


def _now_ms_and_iso() -> tuple[int, str]:
    now_ms = int(time.time() * 1000)
    iso = datetime.fromtimestamp(now_ms / 1000.0, tz=CST).strftime("%Y-%m-%d %H:%M:%S CST")
    return now_ms, iso


def sync_pa_champions(cfg: AppConfig) -> list[str]:
    """Snapshot current YAML PA champion configs into `data/backtest.db` (never deleting prior versions)."""
    store = SQLiteStore(cfg.storage.db_path_for(EnvMode.BACKTEST))
    saved: list[str] = []
    try:
        now_ms, iso = _now_ms_and_iso()
        stamp = datetime.fromtimestamp(now_ms / 1000.0, tz=CST).strftime("%Y%m%d_%H%M%S")
        pa_entry = cfg.strategy.strategies.get("pa_v2.1")
        if pa_entry is None:
            return saved
        for sym, sym_cfg in pa_entry.symbols.items():
            tf = sym_cfg.exec_tf.value if sym_cfg.exec_tf else "15m"
            existing = store.list_param_versions(strategy_id="pa_v2.1", symbol=sym, status="ACTIVE")
            payload = {
                "exec_tf": tf,
                "risk": sym_cfg.risk or pa_entry.risk,
                "params": sym_cfg.params,
                "saved_at_cst": iso,
            }
            payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True)
            if existing and existing[0].params_json == payload_json:
                continue
            vid = f"pa_v2_1_{sym}_{stamp}"
            pv = ParamVersionRecord(
                version_id=vid,
                strategy_id="pa_v2.1",
                symbol=sym,
                timeframe_pair=tf,
                created_at=now_ms,
                params_json=payload_json,
                source_experiment_id="yaml_champion_snapshot",
                status="ACTIVE",
                notes=f"[{iso} 保存] PA_V2.1 {sym} ({tf}) YAML 固化冠军参数",
            )
            store.promote_param_version(pv, archive_reason=f"同步新冠军 {vid}")
            saved.append(vid)
    finally:
        store.close()
    return saved


def sync_ec_champion(cfg: AppConfig) -> list[str]:
    """Snapshot current YAML ec_v1 champion into `data/event_backtest.db` (never deleting prior versions)."""
    store = EventSQLiteStore(cfg.storage.event_db_path_for(EnvMode.BACKTEST), env_mode=EnvMode.BACKTEST)
    saved: list[str] = []
    try:
        now_ms, iso = _now_ms_and_iso()
        stamp = datetime.fromtimestamp(now_ms / 1000.0, tz=CST).strftime("%Y%m%d_%H%M%S")
        ec_entry = cfg.strategy.strategies.get("ec_v1")
        if ec_entry is None:
            return saved
        payload = {
            "preset_id": "DUAL_FIX_11_20_c3b",
            "risk": ec_entry.risk,
            "params": ec_entry.params,
            "saved_at_cst": iso,
        }
        payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        existing = store.list_param_versions(status="ACTIVE", strategy_id="ec_v1")
        if existing and existing[0].params_json == payload_json:
            return saved
        vid = f"ec_v1_dual_fix_11_20_{stamp}"
        pv = EventParamVersionRecord(
            version_id=vid,
            strategy_id="ec_v1",
            horizon_mode="dual_5m_15m",
            created_at=now_ms,
            saved_at_iso=iso,
            params_json=payload_json,
            source_experiment_id="yaml_champion_snapshot",
            status="ACTIVE",
            notes=f"[{iso} 保存] ec_v1 5m+15m 冠军 DUAL_FIX_11_20_c3b（5维审计3:1胜出，保留ACTIVE）",
        )
        store.promote_champion_version(pv, archive_reason=f"同步新冠军 {vid}")
        saved.append(vid)
    finally:
        store.close()
    return saved


def main() -> None:
    parser = argparse.ArgumentParser(description="Manage strategy-bound champion parameter versions across PA & EC DBs.")
    parser.add_argument("--config", default="config/settings.example.yaml")
    parser.add_argument("--sync-current", action="store_true", help="Snapshot current YAML PA & EC champions into isolated DBs")
    parser.add_argument("--list", action="store_true", help="List stored parameter versions in both PA and EC DBs")
    args = parser.parse_args()

    cfg = AppConfig.from_yaml(args.config)
    if args.sync_current:
        pa_saved = sync_pa_champions(cfg)
        ec_saved = sync_ec_champion(cfg)
        print(f"[SYNC] PA (data/backtest.db) saved: {pa_saved or 'already up-to-date'}")
        print(f"[SYNC] EC (data/event_backtest.db) saved: {ec_saved or 'already up-to-date'}")

    if args.list or not args.sync_current:
        pa_store = SQLiteStore(cfg.storage.db_path_for(EnvMode.BACKTEST))
        ec_store = EventSQLiteStore(cfg.storage.event_db_path_for(EnvMode.BACKTEST), env_mode=EnvMode.BACKTEST)
        try:
            print("\n=== Perpetual Contract (PA) Param Versions [data/backtest.db] ===")
            for pv in pa_store.list_param_versions():
                ts = datetime.fromtimestamp(pv.created_at / 1000.0, tz=CST).strftime("%Y-%m-%d %H:%M:%S CST")
                print(f"  [{pv.status:<8}] {pv.strategy_id:<10} {pv.symbol:<8} ({pv.timeframe_pair}) | {ts} | {pv.version_id} | {pv.notes}")
            print("\n=== Event Contract (EC) Param Versions [data/event_backtest.db] ===")
            for epv in ec_store.list_param_versions():
                print(f"  [{epv.status:<8}] {epv.strategy_id:<10} ({epv.horizon_mode}) | {epv.saved_at_iso} | {epv.version_id} | {epv.notes}")
        finally:
            pa_store.close()
            ec_store.close()


if __name__ == "__main__":
    main()
