"""Pluggable L4 Al Brooks single-TF setup detectors (12 setups)."""

from quant_engine.strategy.pa_v2_1.setups.base import (
    BrooksEvalContext,
    BrooksSetupCandidate,
    BrooksSetupDetector,
    BrooksSetupType,
    TradeStyle,
    is_overextended_from_ema,
    is_valid_signal_bar,
    passes_brooks_discipline,
)
from quant_engine.strategy.pa_v2_1.setups.bo_follow_through import BoFollowThroughDetector
from quant_engine.strategy.pa_v2_1.setups.breakout_pullback import BreakoutPullbackDetector
from quant_engine.strategy.pa_v2_1.setups.compression_breakout import CompressionBreakoutDetector
from quant_engine.strategy.pa_v2_1.setups.double_top_bottom import DoubleTopBottomDetector
from quant_engine.strategy.pa_v2_1.setups.failed_breakout import FailedBreakoutDetector
from quant_engine.strategy.pa_v2_1.setups.first_ema_gap import FirstEmaGapDetector
from quant_engine.strategy.pa_v2_1.setups.h1_l1_tight import H1L1TightDetector
from quant_engine.strategy.pa_v2_1.setups.h2_l2_ema import H2L2EmaDetector
from quant_engine.strategy.pa_v2_1.setups.mtr import MtrDetector
from quant_engine.strategy.pa_v2_1.setups.tr_breakout import TrBreakoutDetector
from quant_engine.strategy.pa_v2_1.setups.tr_fade import TrFadeDetector
from quant_engine.strategy.pa_v2_1.setups.wedge_reversal import WedgeReversalDetector

__all__ = [
    "BoFollowThroughDetector",
    "BreakoutPullbackDetector",
    "BrooksEvalContext",
    "BrooksSetupCandidate",
    "BrooksSetupDetector",
    "BrooksSetupType",
    "CompressionBreakoutDetector",
    "DoubleTopBottomDetector",
    "FailedBreakoutDetector",
    "FirstEmaGapDetector",
    "H1L1TightDetector",
    "H2L2EmaDetector",
    "MtrDetector",
    "TrBreakoutDetector",
    "TrFadeDetector",
    "TradeStyle",
    "WedgeReversalDetector",
    "is_overextended_from_ema",
    "is_valid_signal_bar",
    "passes_brooks_discipline",
]
