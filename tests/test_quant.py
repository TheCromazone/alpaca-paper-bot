"""Deterministic factor layer (bot/quant.py) and risk-adjusted metrics."""
from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

from bot import quant
from bot.performance import risk_stats


def _panel(rows=320, cols=12, seed=0) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    rets = rng.normal(0.0005, 0.015, size=(rows, cols))
    idx = pd.bdate_range("2025-01-02", periods=rows)
    return pd.DataFrame(100 * np.cumprod(1 + rets, axis=0), index=idx,
                        columns=[f"T{i}" for i in range(cols)])


def test_price_factors_have_no_lookahead():
    # Vibe-Trading's perturbation test: corrupt the future, the past is unchanged.
    close = _panel()
    t = 280
    before = {k: v.iloc[t].copy() for k, v in quant.price_factors(close).items()}
    poisoned = close.copy()
    poisoned.iloc[t + 1:] = 1e10
    after = quant.price_factors(poisoned)
    for k, v in before.items():
        pd.testing.assert_series_equal(v, after[k].iloc[t], check_names=False)


def test_ear_and_flow_panels_have_no_lookahead():
    close = _panel()
    close["SPY"] = close.mean(axis=1)
    day = close.index[250]
    ear = quant.ear_panel(close, [("T1", day, "amc")])
    assert ear["T1"].iloc[:251].isna().all()           # nothing before the reaction day
    assert ear["T1"].iloc[251:251 + quant.EAR_WINDOW].notna().all()
    flow = quant.flow_panel(close, [("T2", day, "buy"), ("T2", day, "buy")])
    assert flow["T2"].iloc[:251].isna().all()           # counted from the next session
    assert flow["T2"].iloc[251] == pytest.approx(2 / quant.POL_SCALE)


def test_composite_abstention_is_not_neutral():
    idx, cols = [0], ["A", "B"]
    z = {"x": pd.DataFrame([[2.0, 2.0]], index=idx, columns=cols),
         "y": pd.DataFrame([[np.nan, 0.0]], index=idx, columns=cols)}
    comp = quant.composite(z, {"x": 1.0, "y": 1.0})
    # A abstains on y → its composite is x alone; B's neutral y counts.
    assert comp.loc[0, "A"] == pytest.approx(2.0)
    assert comp.loc[0, "B"] == pytest.approx(1.0)


def test_bench_labels_a_predictive_factor_alive_and_its_mirror_reversed():
    close = _panel(rows=400, cols=30, seed=1)
    h = quant.BENCH_HORIZON
    fwd = close.shift(-1 - h) / close.shift(-1) - 1
    noise = pd.DataFrame(np.random.default_rng(2).normal(0, 0.01, fwd.shape),
                         index=fwd.index, columns=fwd.columns)
    good = fwd + noise  # cheating factor: knows the future, so its IC is high
    out = quant.bench({"good": good, "bad": -good}, close)
    assert out["good"]["label"] == "alive" and out["good"]["ic"] > 0.5
    assert out["bad"]["label"] == "reversed"
    # Minimum detectable IC (t = 2 on this many samples): what "dead" can't rule out.
    ic_sd = out["good"]["mde_ic"] * np.sqrt(out["good"]["n"]) / 2
    assert 0 < out["good"]["mde_ic"] < out["good"]["ic"] and ic_sd < 1
    assert quant.live_weights({"mom_12_1": {"label": "reversed"}})["mom_12_1"] == 0.0


def test_size_multiplier_only_shrinks():
    assert quant.size_multiplier({"vol60": 0.20, "avg_corr": 0.1}) == (1.0, "")
    m, why = quant.size_multiplier({"vol60": 0.70, "avg_corr": 0.85})
    assert m == pytest.approx(0.5 * 0.70) and "vol" in why and "corr" in why
    assert quant.size_multiplier({"vol60": None, "avg_corr": None})[0] == 1.0


def test_empty_db_model_is_harmless():
    assert quant.score_for("AAPL") is None
    assert quant.risk_stats("AAPL", ["MSFT"]) == {"vol60": None, "avg_corr": None}
    assert quant.ranking()["top"] == []
    assert quant.flow_basket_backtest() == {"periods": 0}


def test_risk_stats_against_itself_and_a_levered_copy():
    spy = list(_panel(rows=120, cols=1, seed=3)["T0"])
    same = risk_stats(spy, spy)
    assert same["beta"] == pytest.approx(1.0) and same["excess_return"] == pytest.approx(0.0)
    assert same["tracking_error"] == pytest.approx(0.0)
    # 2× daily returns: beta 2, drawdown deeper.
    lev = [spy[0]]
    for i in range(1, len(spy)):
        lev.append(lev[-1] * (1 + 2 * (spy[i] / spy[i - 1] - 1)))
    two = risk_stats(lev, spy)
    assert two["beta"] == pytest.approx(2.0, rel=1e-6)
    assert two["max_drawdown"] <= same["max_drawdown"]
    assert math.isfinite(two["information_ratio"])
    assert risk_stats(spy[:10], spy[:10])["available"] is False
