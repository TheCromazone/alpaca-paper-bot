from types import SimpleNamespace

import pytest

from api.main import risk_limits
from bot.performance import despike_equity
from bot.config import (
    LLM_MAX_GROSS_EXPOSURE_PCT,
    LLM_MAX_POSITIONS,
    LLM_MAX_SECTOR_EXPOSURE_PCT,
    LLM_MIN_CASH_RESERVE_PCT,
)
from bot.llm.tools import ToolError, _assert_no_open_same_side_order, routine_allows
from bot.risk import AllocationContext, assess_llm_buy


def context(*, cash: float = 30_000, positions: dict[str, float] | None = None):
    return AllocationContext(
        equity=100_000,
        cash=cash,
        buying_power=50_000,
        current_positions=positions or {},
    )


def test_llm_buy_allows_order_inside_every_limit():
    result = assess_llm_buy(
        context(positions={"AAPL": 10_000, "XOM": 10_000}),
        "JPM",
        5_000,
        max_position_pct=0.05,
    )

    assert result.allowed
    assert result.post_position_pct == pytest.approx(0.05)
    assert result.post_gross_exposure_pct == pytest.approx(0.25)
    assert result.post_cash_reserve_pct == pytest.approx(0.25)


def test_llm_buy_blocks_margin_and_cash_reserve_breach():
    positions = {
        "AAPL": 11_000,
        "JPM": 11_000,
        "XOM": 11_000,
        "UNH": 11_000,
        "CAT": 11_000,
        "WMT": 11_000,
        "NEE": 11_000,
        "PLD": 11_000,
    }
    result = assess_llm_buy(
        context(cash=12_000, positions=positions),
        "GLD",
        5_000,
        max_position_pct=0.05,
    )

    assert not result.allowed
    assert any("gross exposure" in message for message in result.violations)
    assert any("cash reserve" in message for message in result.violations)


def test_llm_buy_blocks_sector_concentration_and_risk_off_top_up():
    sector_result = assess_llm_buy(
        context(positions={"AAPL": 12_000, "NVDA": 12_000}),
        "MSFT",
        2_000,
        max_position_pct=0.05,
    )
    top_up_result = assess_llm_buy(
        context(positions={"JPM": 2_000}),
        "JPM",
        1_000,
        max_position_pct=0.025,
    )

    assert any("Tech exposure" in message for message in sector_result.violations)
    assert any("JPM weight" in message for message in top_up_result.violations)


def test_duplicate_open_order_is_rejected_before_submission():
    orders = [
        {"id": "buy-1", "symbol": "AAPL", "side": "buy"},
        {"id": "sell-1", "symbol": "MSFT", "side": "sell"},
    ]

    with pytest.raises(ToolError, match="duplicate submission"):
        _assert_no_open_same_side_order("aapl", "buy", orders)

    _assert_no_open_same_side_order("AAPL", "sell", orders)


def test_order_tools_are_not_visible_to_research_or_logging_routines():
    assert routine_allows("place_buy", "execute")
    assert not routine_allows("place_buy", "premarket")
    assert not routine_allows("place_buy", "midday")
    assert routine_allows("place_sell", "midday")
    assert not routine_allows("place_sell", "close")


def test_dashboard_risk_limits_are_the_execution_limits():
    payload = risk_limits()

    assert payload["max_positions"] == LLM_MAX_POSITIONS
    assert payload["max_gross_exposure_pct"] == LLM_MAX_GROSS_EXPOSURE_PCT
    assert payload["min_cash_reserve_pct"] == LLM_MIN_CASH_RESERVE_PCT
    assert payload["max_sector_exposure_pct"] == LLM_MAX_SECTOR_EXPOSURE_PCT


def test_equity_despike_drops_recovering_glitch_but_keeps_real_move():
    recovering = [
        SimpleNamespace(equity=100.0),
        SimpleNamespace(equity=60.0),
        SimpleNamespace(equity=61.0),
        SimpleNamespace(equity=101.0),
    ]
    sustained = [SimpleNamespace(equity=100.0), SimpleNamespace(equity=60.0)]

    assert [row.equity for row in despike_equity(recovering)] == [100.0, 101.0]
    assert [row.equity for row in despike_equity(sustained)] == [100.0, 60.0]


def test_alpaca_client_is_always_constructed_in_paper_mode(monkeypatch):
    import bot.alpaca_client as module

    seen: dict[str, object] = {}

    class TradingStub:
        def __init__(self, **kwargs):
            seen.update(kwargs)

    class DataStub:
        def __init__(self, **kwargs):
            pass

    monkeypatch.setattr(module, "TradingClient", TradingStub)
    monkeypatch.setattr(module, "StockHistoricalDataClient", DataStub)

    module.AlpacaClient()

    assert seen["paper"] is True
