"""Checks for the reliability fixes: transient-retry classifier, client-side
web_search fallback, and the "Other"-sector exemption in the buy guardrail."""
from datetime import datetime, timezone

import pytest

from bot.config import LLM_WEB_SEARCH_DAILY_CAP
from bot.llm import tools
from bot.llm.tools import ToolError, tools_for_routine
from bot.main import _is_transient_llm_error
from bot.risk import AllocationContext, assess_llm_buy


def test_transient_classifier_matches_provider_faults_only():
    assert _is_transient_llm_error("APIError('Our servers are currently overloaded.')")
    assert _is_transient_llm_error("AuthenticationError('token_expired')")
    assert _is_transient_llm_error("APIConnectionError('Connection reset')")
    assert not _is_transient_llm_error("hit 20-iteration ceiling without end_turn")
    assert not _is_transient_llm_error(None)


_RSS = b"""<?xml version="1.0"?><rss version="2.0"><channel><title>x</title>
<item><title>NVDA beats on data center</title><link>https://example.com/a</link>
<pubDate>Mon, 01 Sep 2026 11:00:00 GMT</pubDate><source url="https://cnbc.com">CNBC</source></item>
<item><title>Fed minutes preview</title><link>https://example.com/b</link></item>
</channel></rss>"""


class _Resp:
    content = _RSS

    def raise_for_status(self):
        pass


def test_web_search_parses_google_news_and_enforces_daily_cap(monkeypatch):
    import requests

    monkeypatch.setattr(requests, "get", lambda *a, **k: _Resp())
    monkeypatch.setattr(tools, "_web_search_uses", {})

    out = tools._h_web_search({"query": "NVDA earnings"})
    assert [r["title"] for r in out["results"]] == [
        "NVDA beats on data center", "Fed minutes preview",
    ]
    assert out["results"][0]["source"] == "CNBC"
    assert out["searches_left_today"] == LLM_WEB_SEARCH_DAILY_CAP - 1

    today = datetime.now(timezone.utc).date().isoformat()
    tools._web_search_uses[today] = LLM_WEB_SEARCH_DAILY_CAP
    with pytest.raises(ToolError, match="daily cap"):
        tools._h_web_search({"query": "NVDA earnings"})


def test_web_search_only_visible_to_research_routines_and_excludable():
    names = lambda defs: {d["name"] for d in defs}
    assert "web_search" in names(tools_for_routine("premarket"))
    assert "web_search" in names(tools_for_routine("weekly_review"))
    assert "web_search" not in names(tools_for_routine("execute"))
    assert "web_search" not in names(tools_for_routine("premarket", exclude=("web_search",)))


def test_sector_cap_ignores_unmapped_other_bucket():
    ctx = AllocationContext(
        equity=100_000, cash=60_000, buying_power=60_000,
        current_positions={"ZZZA": 15_000, "ZZZB": 15_000},  # both unmapped -> "Other"
    )
    result = assess_llm_buy(ctx, "ZZZC", 5_000, max_position_pct=0.05)
    assert result.allowed, result.violations
    # A real sector is still capped.
    tech = AllocationContext(
        equity=100_000, cash=60_000, buying_power=60_000,
        current_positions={"AAPL": 12_000, "NVDA": 12_000},
    )
    assert any("Tech exposure" in v for v in assess_llm_buy(tech, "MSFT", 2_000, max_position_pct=0.05).violations)
