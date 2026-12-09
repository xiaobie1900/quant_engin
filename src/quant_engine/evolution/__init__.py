"""Automated strategy evolution, dataset curation, promotion gates, and drift monitoring."""

from quant_engine.evolution.curator import CuratedDataset, DatasetCurator, RegimeWindow
from quant_engine.evolution.drift_monitor import DriftMonitor, DriftMonitorConfig, DriftReport
from quant_engine.evolution.gates import (
    GateCheckResult,
    PromotionGate,
    PromotionGateConfig,
    PromotionGateReport,
    build_param_version_snapshot,
)
from quant_engine.evolution.optimizer import (
    AblationResult,
    EvolutionCandidate,
    EvolutionEngine,
    EvolutionSummary,
    RollingWFOFold,
    build_rolling_wfo_folds,
)

__all__ = [
    "AblationResult",
    "CuratedDataset",
    "DatasetCurator",
    "DriftMonitor",
    "DriftMonitorConfig",
    "DriftReport",
    "EvolutionCandidate",
    "EvolutionEngine",
    "EvolutionSummary",
    "GateCheckResult",
    "PromotionGate",
    "PromotionGateConfig",
    "PromotionGateReport",
    "RegimeWindow",
    "RollingWFOFold",
    "build_param_version_snapshot",
    "build_rolling_wfo_folds",
]
