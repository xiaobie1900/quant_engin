"""ec_v1 Strategy Engine facade integrating into StrategyRegistry and live Shadow loops."""

from decimal import Decimal
from typing import Any

import numpy as np

from quant_engine.domain.enums import MarketRegime, Timeframe
from quant_engine.domain.event_models import (
    EventOrderBookQuote,
    EventSettlementTrack,
    EventSignalPlan,
    GateEventFeeModel,
)
from quant_engine.domain.models import Bar, ContextSnapshot, InstrumentSpec, TradePlan
from quant_engine.strategy.event_contract.config import ALL_EVENT_FACTORS, EventStrategyConfig
from quant_engine.strategy.event_contract.factors import EventFactorDataset, EventFactorExtractor
from quant_engine.strategy.event_contract.policies import create_execution_policy
from quant_engine.strategy.event_contract.probability import EventProbabilityEnsemble
from quant_engine.strategy.htf_context import KeyZoneRegistry
from quant_engine.strategy.ports import OpposingLevelProvider, PositionAdvisor


def fit_pooled_event_ensemble(
    datasets: dict[str, EventFactorDataset],
    config: EventStrategyConfig,
    *,
    train_start_ts: int,
    train_end_ts: int,
    active_symbols: list[str] | tuple[str, ...] | None = None,
    min_samples: int = 200,
) -> tuple[EventProbabilityEnsemble | None, int]:
    """Train a shared cross-symbol calibrated ensemble strictly on [train_start_ts, train_end_ts].

    Shared by both backtest (`EventBacktestRunner`) and live (`run_event_live.py`) to guarantee
    training/calibration isomorphism. Always trains on `y_up_spot` so on `TWAP_60S` the model
    outputs pure residual alpha over BSM fair value instead of double-counting spot-TWAP basis.
    """
    name_to_idx = {name: i for i, name in enumerate(ALL_EVENT_FACTORS)}
    active_cols = [name_to_idx[n] for n in config.enabled_factors if n in name_to_idx]
    if not active_cols:
        active_cols = list(range(len(ALL_EVENT_FACTORS)))
    regime_names = ("F15_har_rv_and_vr_regime",)
    regime_sub_idx = tuple(
        pos for pos, col_i in enumerate(active_cols) if ALL_EVENT_FACTORS[col_i] in regime_names
    )

    symbols = list(active_symbols) if active_symbols is not None else list(datasets.keys())
    X_parts: list[np.ndarray] = []
    y_parts: list[np.ndarray] = []
    ts_parts: list[np.ndarray] = []
    for sym in symbols:
        ds = datasets.get(sym)
        if ds is None or len(ds.window_start_ts) == 0:
            continue
        ts_arr = ds.window_start_ts
        mask = (ts_arr >= train_start_ts) & (ts_arr <= train_end_ts)
        if np.any(mask):
            X_all = ds.bar_factors[ds.window_start_indices - 1]
            X_parts.append(X_all[mask])
            y_parts.append(ds.y_up_spot[mask])
            ts_parts.append(ts_arr[mask])

    if not X_parts:
        return None, 0
    X_tr = np.vstack(X_parts)
    y_tr = np.concatenate(y_parts)
    ts_tr = np.concatenate(ts_parts)
    if len(y_tr) < min_samples:
        return None, int(len(y_tr))

    # Chronological ordering ensures the 20% calibration tail is truly out-of-time across ALL symbols
    # instead of being dominated by the last symbol in the list (e.g. DOGEUSDT).
    if config.chronological_cal_split or config.train_half_life_days > 0.0:
        order = np.argsort(ts_tr, kind="mergesort")
        X_tr = X_tr[order]
        y_tr = y_tr[order]
        ts_tr = ts_tr[order]

    sample_weight: np.ndarray | None = None
    if config.train_half_life_days > 0.0:
        age_ms = np.maximum(float(ts_tr[-1]) - ts_tr.astype(np.float64), 0.0)
        hl_ms = config.train_half_life_days * 86_400_000.0
        sample_weight = np.power(0.5, age_ms / hl_ms)

    model = EventProbabilityEnsemble(
        l2_reg=config.l2_reg,
        gbdt_n_estimators=config.gbdt_n_estimators,
        gbdt_learning_rate=config.gbdt_learning_rate,
        gbdt_max_depth=config.gbdt_max_depth,
        gbdt_min_leaf=config.gbdt_min_leaf,
        weight_logistic=config.weight_logistic,
        weight_gated=config.weight_gated,
        weight_gbdt=config.weight_gbdt,
        calibration_method=config.calibration_method,
        regime_col_indices=regime_sub_idx,
        active_col_indices=active_cols,
    )
    model.fit(X_tr, y_tr, sample_weight=sample_weight, center_prior_bias=config.center_prior_bias)
    return model, int(len(y_tr))


class EventContractEngine:
    """Hexagonal ec_v1 engine supporting both StrategyEngineProtocol discovery and Event pipelines."""

    strategy_id: str = "ec_v1"
    strategy_version: str = "1.0"

    def __init__(
        self,
        symbol: str,
        exec_tf: Timeframe = Timeframe.M1,
        ctx_tf: Timeframe | None = None,
        params: dict[str, Any] | None = None,
    ) -> None:
        self.symbol = symbol.upper()
        self.exec_tf = exec_tf
        self.ctx_tf = ctx_tf
        self.params = dict(params or {})
        self.config = EventStrategyConfig.model_validate(self.params)
        self.fee_model = GateEventFeeModel(taker_fee_coeff=self.config.taker_fee_coeff)
        self.policy = create_execution_policy(self.config.execution_mode)
        self.extractor = EventFactorExtractor()
        self._bars: list[Bar] = []
        self._ensemble: EventProbabilityEnsemble | None = None
        self._last_prob_up: float = 0.5
        self._last_agreement: float = 0.5

    @property
    def timeframe_label(self) -> str:
        return f"{self.exec_tf.value}->15m_event"

    @property
    def timeframe_pair(self) -> str:
        return self.timeframe_label

    def required_timeframes(self) -> tuple[Timeframe, ...]:
        return (self.exec_tf,)

    @property
    def opposing_level_provider(self) -> OpposingLevelProvider | None:
        return None

    @property
    def position_advisor(self) -> PositionAdvisor | None:
        return None

    @property
    def zone_registry(self) -> KeyZoneRegistry | None:
        return None

    @property
    def exec_bars(self) -> list[Bar]:
        return list(self._bars)

    def on_context_bar(self, bar: Bar) -> None:
        """Pure single-feed 1m event engine ignores HTF bars."""
        return None

    def on_exec_bar(
        self,
        bar: Bar,
        instrument: InstrumentSpec,
        snapshot_id: str,
    ) -> list[TradePlan]:
        """Standard StrategyEngineProtocol hook (event contracts emit EventSignalPlans via evaluate_window)."""
        self._bars.append(bar)
        return []

    def fit_from_dataset(self, ds: EventFactorDataset, end_window_idx: int) -> None:
        """Fit rolling probability ensemble strictly on historical windows `< end_window_idx - purge`."""
        w_arr = ds.window_start_indices
        X_all = ds.bar_factors[w_arr - 1]
        y_all = (
            ds.y_up_twap
            if self.config.settlement_track is EventSettlementTrack.TWAP_60S
            else ds.y_up_spot
        )
        train_end = max(0, end_window_idx - max(1, self.config.purge_windows))
        train_start = max(0, train_end - self.config.train_lookback_windows)
        name_to_idx = {name: i for i, name in enumerate(ALL_EVENT_FACTORS)}
        active_cols = [name_to_idx[n] for n in self.config.enabled_factors if n in name_to_idx]
        regime_names = ("F15_har_rv_and_vr_regime",)
        regime_sub_idx = tuple(
            pos for pos, col_i in enumerate(active_cols) if ALL_EVENT_FACTORS[col_i] in regime_names
        )
        model = EventProbabilityEnsemble(
            l2_reg=self.config.l2_reg,
            gbdt_n_estimators=self.config.gbdt_n_estimators,
            gbdt_learning_rate=self.config.gbdt_learning_rate,
            gbdt_max_depth=self.config.gbdt_max_depth,
            gbdt_min_leaf=self.config.gbdt_min_leaf,
            weight_logistic=self.config.weight_logistic,
            weight_gated=self.config.weight_gated,
            weight_gbdt=self.config.weight_gbdt,
            calibration_method=self.config.calibration_method,
            regime_col_indices=regime_sub_idx,
            active_col_indices=active_cols,
        )
        model.fit(X_all[train_start:train_end], y_all[train_start:train_end])
        self._ensemble = model

    def evaluate_window(
        self,
        ds: EventFactorDataset,
        window_idx: int,
        minute_in_window: int,
        quote: EventOrderBookQuote,
    ) -> EventSignalPlan | None:
        """Evaluate one live or shadow 15m window decision point."""
        if self._ensemble is None:
            return None
        idx_m0 = int(ds.window_start_indices[window_idx])
        feat_row = ds.bar_factors[idx_m0 - 1]
        pred = self._ensemble.predict_one(feat_row)
        self._last_prob_up = pred.prob_up
        self._last_agreement = pred.agreement

        top_factors = {
            ALL_EVENT_FACTORS[i]: round(float(feat_row[i]), 3)
            for i in range(len(ALL_EVENT_FACTORS))
            if abs(float(feat_row[i])) >= 0.75
        }
        return self.policy.evaluate_entry(
            symbol=self.symbol,
            minute_in_window=minute_in_window,
            quote=quote,
            prob_up=pred.prob_up,
            agreement=pred.agreement,
            config=self.config,
            fee_model=self.fee_model,
            top_factors=top_factors,
        )

    def build_snapshot(self, snapshot_id: str, ts_event: int) -> ContextSnapshot:
        return ContextSnapshot(
            snapshot_id=snapshot_id,
            symbol=self.symbol,
            ts_event=ts_event,
            regime=MarketRegime.RANGE_SWEEP,
            htf_zones=[],
            indicators={
                "strategy_id": self.strategy_id,
                "execution_mode": self.config.execution_mode.value,
                "settlement_track": self.config.settlement_track.value,
                "last_prob_up": f"{self._last_prob_up:.4f}",
                "last_agreement": f"{self._last_agreement:.4f}",
            },
        )
