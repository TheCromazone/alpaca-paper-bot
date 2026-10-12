"""Company profile lookup — yfinance behind a 30-day SQLite cache.

Shared by the API's ``/company/{ticker}`` (holdings dossier) and the
dashboard chat agent's ``lookup_company`` tool. Serves a stale row rather
than erroring when yfinance is unreachable; returns None only when we have
nothing at all.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from loguru import logger

from bot.db import CompanyProfile, SessionLocal

PROFILE_TTL = timedelta(days=30)
TICKER_RX = re.compile(r"^[A-Z][A-Z0-9.\-]{0,9}$")


def _fetch_profile_yf(ticker: str) -> dict | None:
    """Pull company metadata from yfinance. None on any failure — callers
    fall back to a stale cache row. Import is deferred so the API still
    boots if yfinance is missing/broken."""
    try:
        import yfinance as yf
        info = yf.Ticker(ticker).info or {}
    except Exception as exc:
        logger.warning("yfinance profile fetch failed for {}: {}", ticker, exc)
        return None
    name = info.get("longName") or info.get("shortName")
    description = info.get("longBusinessSummary")
    if not name and not description:
        return None
    return {
        "name": name,
        "sector": info.get("sector"),
        "industry": info.get("industry"),
        "description": description,
        "website": info.get("website"),
        "exchange": info.get("exchange"),
        "country": info.get("country"),
        "market_cap": info.get("marketCap"),
        "employees": info.get("fullTimeEmployees"),
    }


def profile_dict(row: CompanyProfile) -> dict:
    fetched = row.fetched_at
    if fetched is not None and fetched.tzinfo is None:
        fetched = fetched.replace(tzinfo=timezone.utc)
    return {
        "ticker": row.ticker,
        "name": row.name,
        "sector": row.sector,
        "industry": row.industry,
        "description": row.description,
        "website": row.website,
        "exchange": row.exchange,
        "country": row.country,
        "market_cap": row.market_cap,
        "employees": row.employees,
        "fetched_at": fetched.isoformat() if fetched else None,
    }


def get_profile(ticker: str) -> dict | None:
    """Read-through cache. Raises ValueError on a malformed ticker."""
    ticker = ticker.upper().strip()
    if not TICKER_RX.match(ticker):
        raise ValueError(f"invalid ticker {ticker!r}")
    now = datetime.now(timezone.utc)
    with SessionLocal() as s:
        row = s.get(CompanyProfile, ticker)
    fetched = row.fetched_at if row else None
    if fetched is not None and fetched.tzinfo is None:
        fetched = fetched.replace(tzinfo=timezone.utc)
    if fetched is None or (now - fetched) > PROFILE_TTL:
        data = _fetch_profile_yf(ticker)
        if data:
            with SessionLocal.begin() as s:
                row = s.merge(CompanyProfile(ticker=ticker, fetched_at=now, **data))
                return profile_dict(row)
        # else: yfinance failed — serve the stale row if we have one.
    return profile_dict(row) if row else None
