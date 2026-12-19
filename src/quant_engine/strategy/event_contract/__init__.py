"""ec_v1: Gate-style 15m cryptocurrency Event Contract strategy package."""

from quant_engine.strategy.event_contract.config import ALL_EVENT_FACTORS, EventStrategyConfig
from quant_engine.strategy.event_contract.factors import EventFactorDataset, EventFactorExtractor
from quant_engine.strategy.event_contract.policies import (
    Anchor5050HoldPolicy,
    DynamicEdgeHoldPolicy,
    EventExecutionPolicy,
    HybridEnsemblePolicy,
    IntraWindowSwingPolicy,
    create_execution_policy,
)
from quant_engine.strategy.event_contract.probability import (
    EnsemblePrediction,
    EventProbabilityEnsemble,
)

__all__ = [
    "ALL_EVENT_FACTORS",
    "Anchor5050HoldPolicy",
    "DynamicEdgeHoldPolicy",
    "EnsemblePrediction",
    "EventExecutionPolicy",
    "EventFactorDataset",
    "EventFactorExtractor",
    "EventProbabilityEnsemble",
    "EventStrategyConfig",
    "HybridEnsemblePolicy",
    "IntraWindowSwingPolicy",
    "create_execution_policy",
]
