"""EventRiskGate: Multi-layer risk gating, controlled 1-2 step recovery ladder, and circuit breakers.

Key institutional safeguards:
  - Hard-capped recovery ladder (max 2 steps; strictly forbids unbounded Martingale)
  - Recovery steps require an elevated win-probability margin (+ladder_min_prob_boost)
  - Forced reset to Step 0 + cooldown window lock after a max-step loss
  - Daily UTC loss hard kill switch and drawdown-triggered automatic half-sizing
  - Per-window correlated symbol concurrency and portfolio exposure cap
"""

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import ROUND_DOWN, Decimal

from quant_engine.domain.event_models import (
    EventSignalPlan,
    EventSizingMode,
    GateEventFeeModel,
    ONE,
    ZERO,
)
from quant_engine.strategy.event_contract.config import EventStrategyConfig


@dataclass(slots=True)
class EventRiskAccountState:
    """Mutable account & circuit-breaker state updated strictly by event timestamps."""

    equity: Decimal
    peak_equity: Decimal
    current_day_utc: str = ""
    day_start_equity: Decimal = ZERO
    daily_halted: bool = False
    ladder_step: int = 0
    cooldown_remaining_windows: int = 0
    consecutive_losses: int = 0
    window_active_risk_usdt: Decimal = ZERO
    window_active_symbols: dict[int, list[str]] = field(default_factory=dict)

    @property
    def current_drawdown_pct(self) -> Decimal:
        if self.peak_equity <= ZERO:
            return ZERO
        dd = (self.peak_equity - self.equity) / self.peak_equity
        return dd if dd > ZERO else ZERO


@dataclass(frozen=True, slots=True)
class EventRiskApproval:
    """Risk gate evaluation outcome."""

    approved: bool
    reject_reason: str = ""
    stake_usdt: Decimal = ZERO
    shares: Decimal = ZERO
    ladder_step: int = 0


class EventRiskGate:
    """Pure-domain risk gate and position sizer for binary Event Contracts."""

    def __init__(self, config: EventStrategyConfig, fee_model: GateEventFeeModel | None = None) -> None:
        self._cfg = config
        self._fee = fee_model or GateEventFeeModel(taker_fee_coeff=config.taker_fee_coeff)

    @staticmethod
    def _utc_day(ts_ms: int) -> str:
        return datetime.fromtimestamp(ts_ms / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d")

    def on_new_window(self, account: EventRiskAccountState, window_start_ts: int) -> None:
        """Advance UTC day reset and decrement post-loss cooldown counter."""
        day = self._utc_day(window_start_ts)
        if account.current_day_utc != day:
            account.current_day_utc = day
            account.day_start_equity = account.equity
            account.daily_halted = False
        if account.cooldown_remaining_windows > 0:
            account.cooldown_remaining_windows -= 1
        # Reset per-window tracking for this new 15m slot
        account.window_active_risk_usdt = ZERO
        account.window_active_symbols.pop(window_start_ts, None)

    def evaluate(
        self,
        plan: EventSignalPlan,
        account: EventRiskAccountState,
    ) -> EventRiskApproval:
        """Evaluate signal against all risk rails and return exact share quantity."""
        if account.equity <= self._cfg.min_stake_usdt:
            return EventRiskApproval(False, "INSUFFICIENT_EQUITY")

        # 1. Daily hard circuit breaker
        if account.day_start_equity > ZERO:
            daily_loss_pct = (account.day_start_equity - account.equity) / account.day_start_equity
            if daily_loss_pct >= self._cfg.daily_loss_limit_pct:
                account.daily_halted = True
        if account.daily_halted:
            return EventRiskApproval(False, "DAILY_LOSS_LIMIT_HALT")

        # 2. Cooldown lock after max-step recovery loss
        if account.cooldown_remaining_windows > 0:
            return EventRiskApproval(False, "LADDER_COOLDOWN_ACTIVE")

        # 3. Per-window concurrency & correlation cap
        active_syms = account.window_active_symbols.get(plan.window_start_ts, [])
        if plan.symbol in active_syms:
            return EventRiskApproval(False, "DUPLICATE_SYMBOL_WINDOW")
        if len(active_syms) >= self._cfg.max_concurrent_correlated:
            return EventRiskApproval(False, "MAX_CORRELATED_CONCURRENT")

        # 4. Recovery step requires stricter probability edge to prevent chasing noise
        step = account.ladder_step if self._cfg.sizing_mode is EventSizingMode.CONTROLLED_LADDER else 0
        max_steps = min(self._cfg.ladder_max_steps, 2)  # Institutional hard cap: never > 2
        step = min(step, max_steps)
        if step > 0:
            required_prob = self._cfg.min_prob_win + self._cfg.ladder_min_prob_boost * Decimal(step)
            if plan.model_prob_win < required_prob:
                return EventRiskApproval(False, "RECOVERY_STEP_PROB_TOO_LOW")

        # 5. Compute stake fraction according to configured sizing mode
        eff_cost = self._fee.effective_cost_per_share(plan.limit_price, is_maker=plan.is_maker_entry)
        if eff_cost <= ZERO or eff_cost >= ONE:
            return EventRiskApproval(False, "INVALID_ENTRY_PRICE")

        if self._cfg.sizing_mode is EventSizingMode.FRACTIONAL_KELLY:
            # Binary Kelly fraction: f* = (p_win - cost) / (1 - cost)
            raw_kelly = (plan.model_prob_win - eff_cost) / (ONE - eff_cost)
            if raw_kelly <= ZERO:
                return EventRiskApproval(False, "NON_POSITIVE_KELLY")
            stake_pct = raw_kelly * self._cfg.kelly_fraction
        elif self._cfg.sizing_mode is EventSizingMode.CONTROLLED_LADDER:
            mults = self._cfg.ladder_multipliers
            mult = mults[min(step, len(mults) - 1)]
            # Scale gently with edge quality while anchored by base_stake_pct
            edge_bonus = ONE + min(max(plan.net_ev_per_share - self._cfg.min_ev_per_share, ZERO) * Decimal("3"), Decimal("0.35"))
            stake_pct = self._cfg.base_stake_pct * mult * edge_bonus
        else:
            stake_pct = self._cfg.base_stake_pct

        # 6. Automatic drawdown protection: halve risk when drawdown breaches threshold
        if account.current_drawdown_pct >= self._cfg.drawdown_halve_threshold_pct:
            stake_pct = stake_pct * Decimal("0.5")

        # 7. Apply single-trade and per-window portfolio risk ceilings
        stake_pct = min(stake_pct, self._cfg.max_stake_pct)
        remaining_window_cap = account.equity * self._cfg.max_window_portfolio_risk_pct - account.window_active_risk_usdt
        if remaining_window_cap < self._cfg.min_stake_usdt:
            return EventRiskApproval(False, "WINDOW_PORTFOLIO_RISK_CAP")

        target_stake = min(account.equity * stake_pct, remaining_window_cap)
        if target_stake < self._cfg.min_stake_usdt:
            return EventRiskApproval(False, "BELOW_MIN_STAKE")

        # Convert total USDT budget into shares (Gate supports 0.01 fractional shares)
        shares = (target_stake / eff_cost).quantize(Decimal("0.01"), rounding=ROUND_DOWN)
        if shares <= ZERO:
            return EventRiskApproval(False, "ZERO_SHARES")

        actual_stake = (shares * eff_cost).quantize(Decimal("0.01"), rounding=ROUND_DOWN)
        # Reserve window slot
        account.window_active_risk_usdt += actual_stake
        account.window_active_symbols.setdefault(plan.window_start_ts, []).append(plan.symbol)

        return EventRiskApproval(
            approved=True,
            stake_usdt=actual_stake,
            shares=shares,
            ladder_step=step,
        )

    def on_trade_settled(
        self,
        account: EventRiskAccountState,
        net_pnl_usdt: Decimal,
        ladder_step_used: int,
    ) -> None:
        """Update equity, peak watermark, and controlled 1-2 step ladder state."""
        account.equity += net_pnl_usdt
        if account.equity > account.peak_equity:
            account.peak_equity = account.equity

        max_steps = min(self._cfg.ladder_max_steps, 2)
        if net_pnl_usdt > ZERO:
            account.consecutive_losses = 0
            account.ladder_step = 0
        elif net_pnl_usdt < ZERO:
            account.consecutive_losses += 1
            if self._cfg.sizing_mode is EventSizingMode.CONTROLLED_LADDER:
                if ladder_step_used >= max_steps:
                    # Hard ceiling reached: reset immediately and enforce cooldown!
                    account.ladder_step = 0
                    account.cooldown_remaining_windows = self._cfg.cooldown_windows_after_max_ladder_loss
                else:
                    account.ladder_step = ladder_step_used + 1
            else:
                account.ladder_step = 0

        # Check daily loss limit immediately after settlement
        if account.day_start_equity > ZERO:
            daily_loss_pct = (account.day_start_equity - account.equity) / account.day_start_equity
            if daily_loss_pct >= self._cfg.daily_loss_limit_pct:
                account.daily_halted = True
