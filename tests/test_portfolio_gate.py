from decimal import Decimal

from quant_engine.config import RiskConfig
from quant_engine.domain.enums import (
    ExitMode,
    MarketRegime,
    OrderType,
    PositionState,
    RiskDecision,
    Side,
    SignalSource,
    ZoneKind,
    ZoneRole,
)
from quant_engine.domain.models import (
    AccountState,
    EntrySpec,
    ExitPolicySpec,
    InstrumentSpec,
    PositionContext,
    PriceZone,
    TradePlan,
)
from quant_engine.risk.portfolio_gate import PortfolioRiskGate
from quant_engine.strategy.htf_context import KeyZoneRegistry


def _instruments() -> dict[str, InstrumentSpec]:
    return {
        "BTCUSDT": InstrumentSpec("BTCUSDT", Decimal("0.1"), Decimal("0.001"), Decimal("5"), "CRYPTO_MAJOR"),
        "ETHUSDT": InstrumentSpec("ETHUSDT", Decimal("0.01"), Decimal("0.001"), Decimal("5"), "CRYPTO_MAJOR"),
    }


def _plan(signal_id: str = "sig-1", symbol: str = "BTCUSDT", entry: str = "50000", sl: str = "49500") -> TradePlan:
    return TradePlan(
        signal_id=signal_id,
        symbol=symbol,
        side=Side.LONG,
        scenario_tag="TREND_PULLBACK",
        source=SignalSource.PYTHON_PA,
        ts_event=1700006400000,
        entry_spec=EntrySpec(OrderType.STOP_MARKET, Decimal(entry)),
        initial_stop_loss=Decimal(sl),
        exit_policy=ExitPolicySpec(ExitMode.TARGET_THEN_TRAIL),
        regime=MarketRegime.TREND_PULLBACK,
    )


def test_risk_gate_sizing_and_dedup() -> None:
    gate = PortfolioRiskGate(RiskConfig(), _instruments())
    account = AccountState(equity=Decimal("10000"))
    reg = KeyZoneRegistry()

    ev = gate.evaluate(_plan(), account, {}, reg, Decimal("50000"), 1700006400000)
    assert ev.decision is RiskDecision.APPROVED
    # 1% of 10000 = 100 risk; SL dist = 500 -> qty = 0.200
    assert ev.approved_quantity == Decimal("0.200")

    dup = gate.evaluate(_plan(), account, {}, reg, Decimal("50000"), 1700006400000)
    assert dup.decision is RiskDecision.REJECTED
    assert dup.reject_reason == "DUPLICATE_SIGNAL"


def test_risk_gate_rejects_tight_sl_and_opposing_zone() -> None:
    gate = PortfolioRiskGate(RiskConfig(), _instruments())
    account = AccountState(equity=Decimal("10000"))
    reg = KeyZoneRegistry()

    # SL too tight (< 0.4%)
    tight = gate.evaluate(_plan("sig-tight", sl="49900"), account, {}, reg, Decimal("50000"), 1700006400000)
    assert tight.decision is RiskDecision.REJECTED
    assert tight.reject_reason == "SL_TOO_TIGHT"

    # Opposing resistance too close (< 1.5R)
    reg.add_or_merge(
        PriceZone(
            zone_id="res-1",
            symbol="BTCUSDT",
            low=Decimal("50400"),
            high=Decimal("50500"),
            kind=ZoneKind.SWING,
            role=ZoneRole.RESISTANCE,
            strength=Decimal("1.0"),
            created_ts=1000,
        )
    )
    blocked = gate.evaluate(_plan("sig-rr", sl="49500"), account, {}, reg, Decimal("50000"), 1700006400000)
    assert blocked.decision is RiskDecision.REJECTED
    assert blocked.reject_reason == "INSUFFICIENT_RR_SPACE"


def test_risk_gate_correlated_portfolio_cap() -> None:
    cfg = RiskConfig(risk_per_trade_pct=Decimal("0.01"), max_correlated_risk_pct=Decimal("0.015"))
    gate = PortfolioRiskGate(cfg, _instruments())
    account = AccountState(equity=Decimal("10000"))
    reg = KeyZoneRegistry()

    existing_plan = _plan("sig-btc", "BTCUSDT", "50000", "49500")
    active = {
        "pos_1": PositionContext(
            position_id="pos_1",
            plan=existing_plan,
            quantity=Decimal("0.200"),
            state=PositionState.OPEN_INITIAL,
            filled_qty=Decimal("0.200"),
            avg_entry_price=Decimal("50000"),
            current_stop_loss=Decimal("49500"),
        )
    }
    # Adding ETHUSDT LONG (1% more in same CRYPTO_MAJOR group) breaches 1.5% cap
    eth_plan = _plan("sig-eth", "ETHUSDT", "3000", "2970")
    ev = gate.evaluate(eth_plan, account, active, reg, Decimal("3000"), 1700006400000)
    assert ev.decision is RiskDecision.REJECTED
    assert ev.reject_reason == "CORRELATED_RISK_CAP"
