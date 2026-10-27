import pytest

from bot.config import (
    LLM_MAX_POSITION_PCT,
    LLM_RISK_APPETITE_PROFILES,
    LLM_TRAILING_STOP_MAX,
    LLM_TRAILING_STOP_MIN,
)
from bot.risk import appetite_profile, clamp_appetite


def test_clamp_coerces_garbage_to_neutral():
    assert clamp_appetite(None) == 0
    assert clamp_appetite("banana") == 0
    assert clamp_appetite("1") == 1
    assert clamp_appetite(-7) == -2
    assert clamp_appetite(99) == 2


def test_profiles_cover_all_five_levels_with_required_keys():
    assert set(LLM_RISK_APPETITE_PROFILES) == {-2, -1, 0, 1, 2}
    for profile in LLM_RISK_APPETITE_PROFILES.values():
        assert {"label", "position_pct_mult", "max_new_per_day",
                "trailing_stop_pct", "midday_cut_pct", "picks_max_pct", "stance"} <= set(profile)


def test_caps_scale_monotonically_with_appetite():
    mults = [LLM_RISK_APPETITE_PROFILES[l]["position_pct_mult"] for l in (-2, -1, 0, 1, 2)]
    names = [LLM_RISK_APPETITE_PROFILES[l]["max_new_per_day"] for l in (-2, -1, 0, 1, 2)]
    picks = [LLM_RISK_APPETITE_PROFILES[l]["picks_max_pct"] for l in (-2, -1, 0, 1, 2)]
    assert mults == sorted(mults)
    assert names == sorted(names)
    # The pick budget must leave the core room even fully aggressive.
    assert picks == sorted(picks) and picks[-1] < 0.88
    # Neutral is exactly the historical baseline.
    assert LLM_RISK_APPETITE_PROFILES[0]["position_pct_mult"] == 1.0
    assert LLM_RISK_APPETITE_PROFILES[0]["max_new_per_day"] == 2
    assert LLM_RISK_APPETITE_PROFILES[0]["trailing_stop_pct"] == 0.10
    assert LLM_RISK_APPETITE_PROFILES[0]["midday_cut_pct"] == 0.07


def test_dial_never_exceeds_hard_envelope():
    for level, profile in LLM_RISK_APPETITE_PROFILES.items():
        effective_pct = LLM_MAX_POSITION_PCT * profile["position_pct_mult"]
        # Even fully aggressive stays under the 25% sector cap by a wide
        # margin and inside the trailing-stop tool's accepted range.
        assert effective_pct <= 0.08 + 1e-9, level
        assert LLM_TRAILING_STOP_MIN <= profile["trailing_stop_pct"] <= LLM_TRAILING_STOP_MAX
        assert 1 <= profile["max_new_per_day"] <= 4


def test_appetite_profile_resolves_explicit_level_without_db():
    profile = appetite_profile(2)
    assert profile["level"] == 2
    assert profile["label"] == "aggressive"
    assert appetite_profile(-9)["level"] == -2  # clamped


def test_risk_off_composition_math():
    # place_buy: dial scales the base cap, then risk_off halves it.
    aggressive = LLM_MAX_POSITION_PCT * LLM_RISK_APPETITE_PROFILES[2]["position_pct_mult"]
    assert aggressive / 2 == pytest.approx(0.04)  # 8% → 4% in risk_off
    defensive = LLM_MAX_POSITION_PCT * LLM_RISK_APPETITE_PROFILES[-2]["position_pct_mult"]
    assert defensive / 2 == pytest.approx(0.0125)
