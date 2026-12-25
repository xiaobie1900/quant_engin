"""Champion parameter version archive & promotion CLI for isolated PA and EC databases.

Guarantees:
  - Strict physical DB separation:
      * Perpetual contracts (PA: pa_v2.1 / pa_v2 / pa_v1_mvp) -> `data/backtest.db` (`param_versions`)
      * Event contracts (EC: ec_v1)                           -> `data/event_backtest.db` (`event_param_versions`)
  - Strict strategy binding (`strategy_id`) so strategies never collide.
  - Non-destructive promotion: promoting a new champion NEVER deletes prior ACTIVE champions;
    it automatically archives them (`status='ARCHIVED'`) with an explicit CST timestamp and reason.
  - Full multi-TF (`exec_tfs`, `tf_params`) + merged risk + rich summary metadata persisted in
    SQLite `param_versions` and optionally mirrored to `config/champion_history.json` for Git traceability.
"""

import argparse
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import time
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from quant_engine.config import AppConfig
from quant_engine.domain.enums import EnvMode
from quant_engine.domain.models import ParamVersionRecord
from quant_engine.storage.event_sqlite_store import EventParamVersionRecord, EventSQLiteStore
from quant_engine.storage.sqlite_store import SQLiteStore

CST = timezone(timedelta(hours=8))
DEFAULT_HISTORY_PATH = ROOT / "config" / "champion_history.json"


def _now_ms_and_iso() -> tuple[int, str]:
    now_ms = int(time.time() * 1000)
    iso = datetime.fromtimestamp(now_ms / 1000.0, tz=CST).strftime("%Y-%m-%d %H:%M:%S CST")
    return now_ms, iso


def _merge_risk(base_risk: dict[str, Any], sym_risk: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base_risk)
    merged.update(sym_risk)
    return merged


def sync_pa_champions(
    cfg: AppConfig,
    *,
    note_summary: str = "",
    source_experiment_id: str = "yaml_champion_snapshot",
    archive_reason: str = "",
) -> list[str]:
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
            tfs = [tf.value for tf in sym_cfg.exec_tfs] if sym_cfg.exec_tfs else [
                sym_cfg.exec_tf.value if sym_cfg.exec_tf else "4h"
            ]
            tf_label = ",".join(tfs)
            existing = store.list_param_versions(strategy_id="pa_v2.1", symbol=sym, status="ACTIVE")
            effective_risk = _merge_risk(pa_entry.risk, sym_cfg.risk)
            # Compare semantic config content (excluding saved_at_cst) so identical re-runs stay idempotent
            semantic_payload = {
                "exec_tfs": tfs,
                "exec_tf": tfs[0],
                "risk": effective_risk,
                "params": sym_cfg.params,
                "tf_params": sym_cfg.tf_params,
            }
            if existing:
                try:
                    prev_obj = json.loads(existing[0].params_json)
                    prev_sem = {k: prev_obj.get(k) for k in semantic_payload}
                    if prev_sem == semantic_payload:
                        continue
                except Exception:
                    pass
            payload = dict(semantic_payload)
            payload["saved_at_cst"] = iso
            if note_summary:
                payload["summary"] = note_summary
            payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True)
            vid = f"pa_v2_1_{sym}_{stamp}"
            desc = note_summary or f"PA_V2.1 {sym} ({tf_label}) YAML 固化冠军参数"
            pv = ParamVersionRecord(
                version_id=vid,
                strategy_id="pa_v2.1",
                symbol=sym,
                timeframe_pair=tf_label,
                created_at=now_ms,
                params_json=payload_json,
                source_experiment_id=source_experiment_id,
                status="ACTIVE",
                notes=f"[{iso} 保存] {desc}",
            )
            store.promote_param_version(pv, archive_reason=archive_reason or f"同步新冠军 {vid}")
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


def export_pa_history(cfg: AppConfig, history_path: Path = DEFAULT_HISTORY_PATH) -> int:
    """Export all PA param_versions from `data/backtest.db` into a Git-tracked JSON archive."""
    store = SQLiteStore(cfg.storage.db_path_for(EnvMode.BACKTEST))
    try:
        rows = store.list_param_versions()
        serialized = [
            {
                "version_id": pv.version_id,
                "strategy_id": pv.strategy_id,
                "symbol": pv.symbol,
                "timeframe_pair": pv.timeframe_pair,
                "created_at": pv.created_at,
                "created_at_cst": datetime.fromtimestamp(pv.created_at / 1000.0, tz=CST).strftime(
                    "%Y-%m-%d %H:%M:%S CST"
                ),
                "source_experiment_id": pv.source_experiment_id,
                "status": pv.status,
                "notes": pv.notes,
                "params": json.loads(pv.params_json) if pv.params_json else {},
            }
            for pv in rows
        ]
        history_path.parent.mkdir(parents=True, exist_ok=True)
        history_path.write_text(json.dumps(serialized, ensure_ascii=False, indent=2), encoding="utf-8")
        return len(serialized)
    finally:
        store.close()


def import_pa_history(cfg: AppConfig, history_path: Path = DEFAULT_HISTORY_PATH) -> int:
    """Hydrate `data/backtest.db` (`param_versions`) from a Git-tracked JSON archive without overwriting newer entries."""
    if not history_path.exists():
        return 0
    items = json.loads(history_path.read_text(encoding="utf-8"))
    store = SQLiteStore(cfg.storage.db_path_for(EnvMode.BACKTEST))
    count = 0
    try:
        existing_ids = {pv.version_id for pv in store.list_param_versions()}
        for item in items:
            if item["version_id"] in existing_ids:
                continue
            pv = ParamVersionRecord(
                version_id=item["version_id"],
                strategy_id=item["strategy_id"],
                symbol=item["symbol"],
                timeframe_pair=item["timeframe_pair"],
                created_at=int(item["created_at"]),
                params_json=json.dumps(item.get("params", {}), ensure_ascii=False, sort_keys=True),
                source_experiment_id=item.get("source_experiment_id", "history_seed"),
                status=item.get("status", "ARCHIVED"),
                notes=item.get("notes", ""),
            )
            store.save_param_version(pv)
            count += 1
        return count
    finally:
        store.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Manage strategy-bound champion parameter versions across PA & EC DBs.")
    parser.add_argument("--config", default="config/settings.example.yaml")
    parser.add_argument("--sync-current", action="store_true", help="Snapshot current YAML PA & EC champions into isolated DBs")
    parser.add_argument("--note", default="", help="Custom Chinese description / metrics summary for the new PA champion version")
    parser.add_argument("--source-exp", default="yaml_champion_snapshot", help="Source experiment ID tag")
    parser.add_argument("--archive-reason", default="", help="Reason appended to prior ACTIVE champions when archiving")
    parser.add_argument("--export-history", action="store_true", help="Export PA param_versions to config/champion_history.json")
    parser.add_argument("--import-history", action="store_true", help="Import PA param_versions from config/champion_history.json into backtest.db")
    parser.add_argument("--list", action="store_true", help="List stored parameter versions in both PA and EC DBs")
    args = parser.parse_args()

    cfg = AppConfig.from_yaml(args.config)
    if args.import_history:
        imported = import_pa_history(cfg)
        print(f"[IMPORT] Hydrated {imported} PA param_versions from config/champion_history.json")

    if args.sync_current:
        pa_saved = sync_pa_champions(
            cfg,
            note_summary=args.note,
            source_experiment_id=args.source_exp,
            archive_reason=args.archive_reason,
        )
        ec_saved = sync_ec_champion(cfg)
        print(f"[SYNC] PA (data/backtest.db) saved: {pa_saved or 'already up-to-date'}")
        print(f"[SYNC] EC (data/event_backtest.db) saved: {ec_saved or 'already up-to-date'}")

    if args.export_history:
        exported = export_pa_history(cfg)
        print(f"[EXPORT] Wrote {exported} PA param_versions to config/champion_history.json")

    if args.list or not (args.sync_current or args.export_history or args.import_history):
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
