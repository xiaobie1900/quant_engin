"""4-stage anti-overfitting PromotionGate (OOS trades, OOS/IS decay, Plateau stability, Monte Carlo DD)."""

import json
import random
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Callable

from quant_engine.domain.models import ParamVersionRecord, TradeRecord

ZERO = Decimal("0")


@dataclass(frozen=True, slots=True)
class PromotionGateConfig:
    """Configurable thresholds for the 4 anti-overfitting promotion checks."""

    min_oos_trades: int = 25
    min_oos_expectancy_r: Decimal = Decimal("0.0")
    min_oos_is_ratio: Decimal = Decimal("0.60")
    plateau_perturb_pct: Decimal = Decimal("0.10")
    max_plateau_drop_pct: Decimal = Decimal("0.30")
    mc_iterations: int = 1000
    max_mc_dd_95_r: Decimal = Decimal("12.0")
    mc_seed: int = 42


@dataclass(frozen=True, slots=True)
class GateCheckResult:
    name: str
    passed: bool
    detail: str
    metric: str = ""


@dataclass(frozen=True, slots=True)
class PromotionGateReport:
    passed: bool
    checks: list[GateCheckResult] = field(default_factory=list)
    mc_dd_95_r: Decimal = ZERO
    plateau_min_expectancy_r: Decimal = ZERO

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "mc_dd_95_r": str(self.mc_dd_95_r),
            "plateau_min_expectancy_r": str(self.plateau_min_expectancy_r),
            "checks": [
                {"name": c.name, "passed": c.passed, "detail": c.detail, "metric": c.metric}
                for c in self.checks
            ],
        }


class PromotionGate:
    """Validates an evolved parameter candidate against 4 anti-overfitting gates."""

    def __init__(self, config: PromotionGateConfig | None = None) -> None:
        self.cfg = config or PromotionGateConfig()

    @staticmethod
    def monte_carlo_dd_95(
        trades: list[TradeRecord],
        iterations: int = 1000,
        seed: int = 42,
    ) -> Decimal:
        """Shuffle closed-trade R-multiples N times and return the 95th percentile max drawdown (R)."""
        if not trades:
            return ZERO
        r_values = [float(t.realized_r) for t in trades]
        rng = random.Random(seed)
        drawdowns: list[float] = []
        for _ in range(max(1, iterations)):
            shuffled = list(r_values)
            rng.shuffle(shuffled)
            cum = 0.0
            peak = 0.0
            max_dd = 0.0
            for r in shuffled:
                cum += r
                if cum > peak:
                    peak = cum
                dd = peak - cum
                if dd > max_dd:
                    max_dd = dd
            drawdowns.append(max_dd)
        drawdowns.sort()
        idx = min(len(drawdowns) - 1, int(len(drawdowns) * 0.95))
        return Decimal(f"{drawdowns[idx]:.4f}")

    def evaluate(
        self,
        is_expectancy_r: Decimal,
        oos_expectancy_r: Decimal,
        oos_trades: list[TradeRecord],
        params: dict[str, Any],
        numeric_keys: list[str],
        eval_expectancy_fn: Callable[[dict[str, Any]], Decimal] | None = None,
    ) -> PromotionGateReport:
        checks: list[GateCheckResult] = []

        # Gate 1: Minimum OOS closed trades
        n_oos = len(oos_trades)
        g1_pass = n_oos >= self.cfg.min_oos_trades
        checks.append(
            GateCheckResult(
                name="MIN_OOS_TRADES",
                passed=g1_pass,
                detail=f"OOS trades={n_oos} (min {self.cfg.min_oos_trades})",
                metric=str(n_oos),
            )
        )

        # Gate 2: Positive OOS expectancy & OOS/IS decay ratio >= 0.60
        if is_expectancy_r > ZERO:
            decay_ratio = oos_expectancy_r / is_expectancy_r
            g2_pass = (
                oos_expectancy_r > self.cfg.min_oos_expectancy_r
                and decay_ratio >= self.cfg.min_oos_is_ratio
            )
            g2_detail = (
                f"OOS_Exp={oos_expectancy_r:+.3f}R, IS_Exp={is_expectancy_r:+.3f}R, "
                f"ratio={decay_ratio:.2f} (min {self.cfg.min_oos_is_ratio})"
            )
        else:
            decay_ratio = ZERO
            g2_pass = oos_expectancy_r > self.cfg.min_oos_expectancy_r
            g2_detail = f"OOS_Exp={oos_expectancy_r:+.3f}R (IS_Exp={is_expectancy_r:+.3f}R)"
        checks.append(
            GateCheckResult(
                name="OOS_EXPECTANCY_AND_DECAY",
                passed=g2_pass,
                detail=g2_detail,
                metric=f"{oos_expectancy_r:+.4f}",
            )
        )

        # Gate 3: Parameter Plateau Stability (±10% perturbation drop <= 30%)
        plateau_min = oos_expectancy_r
        if eval_expectancy_fn is not None and numeric_keys and oos_expectancy_r > ZERO:
            perturbed_scores: list[Decimal] = []
            for key in numeric_keys:
                if key not in params:
                    continue
                val = params[key]
                try:
                    dec_val = Decimal(str(val))
                except Exception:
                    continue
                for mult in (Decimal("1") - self.cfg.plateau_perturb_pct, Decimal("1") + self.cfg.plateau_perturb_pct):
                    p_copy = dict(params)
                    new_val = dec_val * mult
                    p_copy[key] = int(round(float(new_val))) if isinstance(val, int) else str(round(new_val, 4))
                    perturbed_scores.append(eval_expectancy_fn(p_copy))
            if perturbed_scores:
                plateau_min = min(perturbed_scores)
                allowed_floor = oos_expectancy_r * (Decimal("1") - self.cfg.max_plateau_drop_pct)
                g3_pass = plateau_min >= allowed_floor
                g3_detail = f"min_perturbed={plateau_min:+.3f}R vs floor={allowed_floor:+.3f}R"
            else:
                g3_pass = True
                g3_detail = "No numeric parameters to perturb"
        elif eval_expectancy_fn is None:
            g3_pass = True
            g3_detail = "Plateau check skipped (no evaluator provided)"
        else:
            g3_pass = False
            g3_detail = f"Base OOS expectancy ({oos_expectancy_r:+.3f}R) <= 0"

        checks.append(
            GateCheckResult(
                name="PLATEAU_STABILITY",
                passed=g3_pass,
                detail=g3_detail,
                metric=f"{plateau_min:+.4f}",
            )
        )

        # Gate 4: Monte Carlo 95th-percentile max drawdown
        mc_dd_95 = self.monte_carlo_dd_95(
            oos_trades,
            iterations=self.cfg.mc_iterations,
            seed=self.cfg.mc_seed,
        )
        g4_pass = mc_dd_95 <= self.cfg.max_mc_dd_95_r
        checks.append(
            GateCheckResult(
                name="MONTE_CARLO_DD_95",
                passed=g4_pass,
                detail=f"MC_95_DD={mc_dd_95:.2f}R (max {self.cfg.max_mc_dd_95_r}R)",
                metric=f"{mc_dd_95:.4f}",
            )
        )

        all_passed = all(c.passed for c in checks)
        return PromotionGateReport(
            passed=all_passed,
            checks=checks,
            mc_dd_95_r=mc_dd_95,
            plateau_min_expectancy_r=plateau_min,
        )


def build_param_version_snapshot(
    version_id: str,
    strategy_id: str,
    symbol: str,
    timeframe_pair: str,
    created_at: int,
    params: dict[str, Any],
    source_experiment_id: str,
    notes: str = "Auto-evolved candidate entering SHADOW validation (requires manual approval for live)",
) -> ParamVersionRecord:
    """Create a SHADOW-status ParamVersionRecord (semi-auto governance: never auto-activates live)."""
    return ParamVersionRecord(
        version_id=version_id,
        strategy_id=strategy_id,
        symbol=symbol,
        timeframe_pair=timeframe_pair,
        created_at=created_at,
        params_json=json.dumps(params, ensure_ascii=False, default=str),
        source_experiment_id=source_experiment_id,
        status="SHADOW",
        notes=notes,
    )
