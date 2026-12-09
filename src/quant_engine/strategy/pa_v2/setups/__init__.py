"""Pluggable L2 PA_V2 setup detectors."""

from quant_engine.strategy.pa_v2.setups.base import SetupCandidate, SetupContext, SetupDetector
from quant_engine.strategy.pa_v2.setups.bo_retest_flip import BreakoutRetestFlipDetector
from quant_engine.strategy.pa_v2.setups.failed_bo_sweep import FailedBreakoutSweepDetector
from quant_engine.strategy.pa_v2.setups.h2_l2_pullback import H2L2PullbackDetector
from quant_engine.strategy.pa_v2.setups.mtr_reversal import MajorTrendReversalDetector

__all__ = [
    "BreakoutRetestFlipDetector",
    "FailedBreakoutSweepDetector",
    "H2L2PullbackDetector",
    "MajorTrendReversalDetector",
    "SetupCandidate",
    "SetupContext",
    "SetupDetector",
]
