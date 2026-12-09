"""Strategy health & drift monitor (rolling expectancy, CUSUM, MFE capture, DD, Regime Shift)."""

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Callable

from quant_engine.adapters.notifier import Notifier
from quant_engine.domain.enums import DriftSeverity
from quant_engine.domain.models import TradeRecord

ZERO = Decimal("0")


@dataclass(frozen=True, slots=True)
class DriftMonitorConfig:
    """Thresholds governing GREEN -> YELLOW -> RED drift escalation."""

    rolling_window: int = 20
    min_trades_for_alert: int = 10
    baseline_expectancy_r: Decimal = Decimal("0.15")
    baseline_mfe_capture: Decimal = Decimal("0.40")
    baseline_max_dd_r: Decimal = Decimal("6.0")
    cusum_allowance_r: Decimal = Decimal("0.10")
    cusum_yellow_threshold: Decimal = Decimal("3.0")
    cusum_red_threshold: Decimal = Decimal("5.0")
    mfe_capture_yellow_ratio: Decimal = Decimal("0.60")
    dd_yellow_ratio: Decimal = Decimal("0.75")
    dd_red_ratio: Decimal = Decimal("1.00")
    regime_shift_threshold: float = 0.35


@dataclass(frozen=True, slots=True)
class DriftReport:
    """Diagnostic health report emitted by DriftMonitor."""

    severity: DriftSeverity
    sample_trades: int
    rolling_expectancy_r: Decimal
    cusum_neg_r: Decimal
    mfe_capture_ratio: Decimal
    current_dd_r: Decimal
    regime_shift_score: float
    by_scenario_exp: dict[str, str] = field(default_factory=dict)
    by_close_reason_count: dict[str, int] = field(default_factory=dict)
    triggers: list[str] = field(default_factory=list)
    summary_zh: str = ""
    should_trigger_evolution: bool = False


class DriftMonitor:
    """Monitors closed-trade performance & regime shift to trigger alerts and re-evolution."""

    def __init__(self, config: DriftMonitorConfig | None = None) -> None:
        self.cfg = config or DriftMonitorConfig()

    @staticmethod
    def _compute_cusum_neg(
        trades: list[TradeRecord], target_r: Decimal, allowance_r: Decimal
    ) -> Decimal:
        """One-sided negative CUSUM tracking cumulative negative drift below target_r."""
        s_neg = ZERO
        max_s = ZERO
        for t in trades:
            # Positive increment when realized_r underperforms (target_r - allowance_r)
            s_neg = max(ZERO, s_neg + (target_r - t.realized_r - allowance_r))
            if s_neg > max_s:
                max_s = s_neg
        return max_s

    @staticmethod
    def _compute_current_dd_r(trades: list[TradeRecord]) -> Decimal:
        cum = ZERO
        peak = ZERO
        for t in trades:
            cum += t.realized_r
            if cum > peak:
                peak = cum
        return peak - cum

    @staticmethod
    def _compute_mfe_capture(trades: list[TradeRecord]) -> Decimal:
        valid = [t for t in trades if t.mfe_r > Decimal("0.2")]
        if not valid:
            return ZERO
        return sum((t.realized_r / t.mfe_r for t in valid), ZERO) / Decimal(len(valid))

    @staticmethod
    def _compute_regime_shift(
        baseline_dist: dict[str, float] | None,
        current_dist: dict[str, float] | None,
    ) -> float:
        """Total variation distance (0..1) between baseline and current regime distributions."""
        if not baseline_dist or not current_dist:
            return 0.0
        keys = set(baseline_dist.keys()) | set(current_dist.keys())
        tvd = 0.5 * sum(abs(baseline_dist.get(k, 0.0) - current_dist.get(k, 0.0)) for k in keys)
        return round(tvd, 4)

    def evaluate(
        self,
        trades: list[TradeRecord],
        baseline_regime_dist: dict[str, float] | None = None,
        current_regime_dist: dict[str, float] | None = None,
    ) -> DriftReport:
        window = trades[-self.cfg.rolling_window :] if trades else []
        n = len(window)
        regime_shift = self._compute_regime_shift(baseline_regime_dist, current_regime_dist)

        if n == 0:
            return DriftReport(
                severity=DriftSeverity.GREEN,
                sample_trades=0,
                rolling_expectancy_r=ZERO,
                cusum_neg_r=ZERO,
                mfe_capture_ratio=ZERO,
                current_dd_r=ZERO,
                regime_shift_score=regime_shift,
                summary_zh="暂无闭环交易样本，策略状态正常。",
            )

        rolling_exp = sum((t.realized_r for t in window), ZERO) / Decimal(n)
        cusum_neg = self._compute_cusum_neg(window, self.cfg.baseline_expectancy_r, self.cfg.cusum_allowance_r)
        mfe_capture = self._compute_mfe_capture(window)
        current_dd = self._compute_current_dd_r(window)

        # Diagnostic attribution by scenario and close_reason
        by_scen_groups: dict[str, list[TradeRecord]] = {}
        by_reason: dict[str, int] = {}
        for t in window:
            by_scen_groups.setdefault(t.open_scenario, []).append(t)
            by_reason[t.close_reason.value] = by_reason.get(t.close_reason.value, 0) + 1
        by_scen_exp = {
            k: f"{(sum((x.realized_r for x in v), ZERO) / Decimal(len(v))):+.2f}R ({len(v)}笔)"
            for k, v in sorted(by_scen_groups.items())
        }

        triggers: list[str] = []
        severity = DriftSeverity.GREEN

        if n >= self.cfg.min_trades_for_alert:
            # 1. CUSUM drift
            if cusum_neg >= self.cfg.cusum_red_threshold:
                severity = DriftSeverity.RED
                triggers.append(f"CUSUM负向漂移严重({cusum_neg:.2f}R >= {self.cfg.cusum_red_threshold}R)")
            elif cusum_neg >= self.cfg.cusum_yellow_threshold:
                severity = max(severity, DriftSeverity.YELLOW, key=lambda s: [DriftSeverity.GREEN, DriftSeverity.YELLOW, DriftSeverity.RED].index(s))
                triggers.append(f"CUSUM负向漂移预警({cusum_neg:.2f}R >= {self.cfg.cusum_yellow_threshold}R)")

            # 2. Drawdown vs historical baseline
            if self.cfg.baseline_max_dd_r > ZERO:
                dd_ratio = current_dd / self.cfg.baseline_max_dd_r
                if dd_ratio >= self.cfg.dd_red_ratio:
                    severity = DriftSeverity.RED
                    triggers.append(f"当前回撤({current_dd:.2f}R)已突破历史上限({self.cfg.baseline_max_dd_r}R)")
                elif dd_ratio >= self.cfg.dd_yellow_ratio:
                    if severity is DriftSeverity.GREEN:
                        severity = DriftSeverity.YELLOW
                    triggers.append(f"当前回撤({current_dd:.2f}R)逼近历史上限({dd_ratio * 100:.0f}%)")

            # 3. MFE capture degradation
            if self.cfg.baseline_mfe_capture > ZERO and mfe_capture < (
                self.cfg.baseline_mfe_capture * self.cfg.mfe_capture_yellow_ratio
            ):
                if severity is DriftSeverity.GREEN:
                    severity = DriftSeverity.YELLOW
                triggers.append(
                    f"MFE捕获率退化({mfe_capture:.2f} < 基线{self.cfg.baseline_mfe_capture}×{self.cfg.mfe_capture_yellow_ratio})"
                )

            # 4. Regime Shift
            if regime_shift >= self.cfg.regime_shift_threshold:
                if severity is DriftSeverity.GREEN:
                    severity = DriftSeverity.YELLOW
                triggers.append(f"行情Regime分布显著偏移(TVD={regime_shift:.2f})")

        should_evolve = severity is DriftSeverity.RED
        if severity is DriftSeverity.GREEN:
            summary_zh = (
                f"[GREEN] 近{n}笔交易健康：滚动期望={rolling_exp:+.2f}R，CUSUM={cusum_neg:.2f}R，"
                f"MFE捕获率={mfe_capture:.2f}，回撤={current_dd:.2f}R。"
            )
        else:
            scen_str = " | ".join(f"{k}:{v}" for k, v in by_scen_exp.items())
            reason_str = ", ".join(f"{k}={v}" for k, v in sorted(by_reason.items()))
            action_hint = "将自动触发后台 EvolutionJob 生成新候选参数包（需人工审批上线）。" if should_evolve else "建议关注复盘看板诊断。"
            summary_zh = (
                f"[{severity.value}] 近{n}笔交易检测到退化：{'；'.join(triggers)}。"
                f"滚动期望={rolling_exp:+.2f}R，回撤={current_dd:.2f}R，MFE捕获={mfe_capture:.2f}。"
                f"按场景：{scen_str}；按平仓原因：{reason_str}。{action_hint}"
            )

        return DriftReport(
            severity=severity,
            sample_trades=n,
            rolling_expectancy_r=rolling_exp,
            cusum_neg_r=cusum_neg,
            mfe_capture_ratio=mfe_capture,
            current_dd_r=current_dd,
            regime_shift_score=regime_shift,
            by_scenario_exp=by_scen_exp,
            by_close_reason_count=by_reason,
            triggers=triggers,
            summary_zh=summary_zh,
            should_trigger_evolution=should_evolve,
        )

    def evaluate_and_notify(
        self,
        trades: list[TradeRecord],
        notifier: Notifier | None = None,
        baseline_regime_dist: dict[str, float] | None = None,
        current_regime_dist: dict[str, float] | None = None,
        on_red_evolution_callback: Callable[[DriftReport], None] | None = None,
    ) -> DriftReport:
        """Evaluate drift, dispatch Feishu/Telegram/Console alerts, and optionally trigger re-evolution on RED."""
        report = self.evaluate(
            trades=trades,
            baseline_regime_dist=baseline_regime_dist,
            current_regime_dist=current_regime_dist,
        )
        if notifier is not None and report.severity in (DriftSeverity.YELLOW, DriftSeverity.RED):
            level = "CRITICAL" if report.severity is DriftSeverity.RED else "WARNING"
            notifier.send(
                title=f"策略退化监控告警 ({report.severity.value})",
                message=report.summary_zh,
                level=level,
            )
        if report.should_trigger_evolution and on_red_evolution_callback is not None:
            on_red_evolution_callback(report)
        return report
