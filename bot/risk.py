"""Risk checks and position sizing."""
from __future__ import annotations

from dataclasses import dataclass

from bot.config import (
    CASH_RESERVE_PCT,
    LLM_MAX_GROSS_EXPOSURE_PCT,
    LLM_MAX_POSITIONS,
    LLM_MAX_SECTOR_EXPOSURE_PCT,
    LLM_MIN_CASH_RESERVE_PCT,
    LLM_RISK_APPETITE_PROFILES,
    MAX_POSITION_PCT,
    MAX_POSITIONS,
    MAX_SECTOR_PCT,
    REBALANCE_TRIM_PCT,
    SECTOR_MAP,
    TRAILING_STOP_PCT,
)

RISK_APPETITE_KEY = "risk_appetite"


def clamp_appetite(raw) -> int:
    """Coerce any stored/user value to a valid dial level. Fail-open to 0
    (neutral) — a corrupt setting must never block trading routines."""
    try:
        level = int(raw)
    except (TypeError, ValueError):
        return 0
    return max(-2, min(2, level))


def current_appetite() -> int:
    """Dial level from the bot_settings store (-2 … +2), neutral on any
    read failure. Read fresh per call — same pattern as regime.latest()."""
    try:
        from bot.db import get_setting
        return clamp_appetite(get_setting(RISK_APPETITE_KEY, "0"))
    except Exception:  # pragma: no cover — DB read, exceptions unexpected
        return 0


def appetite_profile(level: int | None = None) -> dict:
    """Profile dict for a dial level (label, cap multipliers, stops, stance)."""
    lvl = clamp_appetite(current_appetite() if level is None else level)
    return {"level": lvl, **LLM_RISK_APPETITE_PROFILES[lvl]}


@dataclass
class AllocationContext:
    equity: float
    cash: float
    buying_power: float
    current_positions: dict[str, float]  # ticker -> market value


@dataclass(frozen=True)
class BuyRiskAssessment:
    """Pure, auditable result for the LLM order trust boundary."""

    post_position_pct: float
    post_gross_exposure_pct: float
    post_cash_reserve_pct: float
    post_sector_exposure_pct: float
    violations: tuple[str, ...]

    @property
    def allowed(self) -> bool:
        return not self.violations


def sector(ticker: str) -> str:
    return SECTOR_MAP.get(ticker, "Other")


def can_open_new(ctx: AllocationContext, ticker: str) -> tuple[bool, str]:
    if ticker in ctx.current_positions:
        return False, "already holding"
    if len(ctx.current_positions) >= MAX_POSITIONS:
        return False, f"already at MAX_POSITIONS ({MAX_POSITIONS})"
    # Sector cap
    sec = sector(ticker)
    sector_exposure = sum(
        mv for t, mv in ctx.current_positions.items() if sector(t) == sec
    )
    max_sector_dollars = ctx.equity * MAX_SECTOR_PCT
    target_size_dollars = ctx.equity * MAX_POSITION_PCT
    if sector_exposure + target_size_dollars > max_sector_dollars:
        return False, f"sector {sec} would exceed {MAX_SECTOR_PCT*100:.0f}% cap"
    # Preserve cash reserve
    reserve = ctx.equity * CASH_RESERVE_PCT
    if ctx.cash - target_size_dollars < reserve:
        return False, "would breach cash reserve"
    return True, "ok"


def assess_llm_buy(
    ctx: AllocationContext,
    ticker: str,
    notional: float,
    *,
    max_position_pct: float,
    max_positions: int = LLM_MAX_POSITIONS,
    max_gross_exposure_pct: float = LLM_MAX_GROSS_EXPOSURE_PCT,
    min_cash_reserve_pct: float = LLM_MIN_CASH_RESERVE_PCT,
    max_sector_exposure_pct: float = LLM_MAX_SECTOR_EXPOSURE_PCT,
) -> BuyRiskAssessment:
    """Assess a proposed LLM buy against portfolio-level guardrails.

    Alpaca buying power can include margin, so checking buying power alone is
    not enough. This function also preserves a cash reserve and constrains
    gross and same-sector exposure. It is deliberately pure so the order
    boundary can be tested without credentials or network calls.
    """
    violations: list[str] = []
    equity = ctx.equity
    if equity <= 0:
        return BuyRiskAssessment(0.0, 0.0, 0.0, 0.0, ("equity must be positive",))
    if notional <= 0:
        return BuyRiskAssessment(0.0, 0.0, ctx.cash / equity, 0.0, ("notional must be positive",))

    current_mv = ctx.current_positions.get(ticker, 0.0)
    post_position_pct = (current_mv + notional) / equity
    gross = sum(abs(value) for value in ctx.current_positions.values())
    post_gross_pct = (gross + notional) / equity
    post_cash_pct = (ctx.cash - notional) / equity
    target_sector = sector(ticker)
    sector_mv = sum(
        abs(value)
        for symbol, value in ctx.current_positions.items()
        if sector(symbol) == target_sector
    )
    post_sector_pct = (sector_mv + notional) / equity

    if notional > ctx.buying_power + 0.01:
        violations.append(
            f"buying power ${ctx.buying_power:.2f} < notional ${notional:.2f}"
        )
    if ticker not in ctx.current_positions and len(ctx.current_positions) >= max_positions:
        violations.append(
            f"already at max positions ({max_positions}); close one before opening a new name"
        )
    if post_position_pct > max_position_pct + 1e-9:
        violations.append(
            f"post-trade {ticker} weight {post_position_pct:.1%} exceeds "
            f"{max_position_pct:.1%} cap"
        )
    if post_gross_pct > max_gross_exposure_pct + 1e-9:
        violations.append(
            f"post-trade gross exposure {post_gross_pct:.1%} exceeds "
            f"{max_gross_exposure_pct:.1%} cap"
        )
    if post_cash_pct < min_cash_reserve_pct - 1e-9:
        violations.append(
            f"post-trade cash reserve {post_cash_pct:.1%} falls below "
            f"{min_cash_reserve_pct:.1%} floor"
        )
    # "Other" is the catch-all for tickers outside SECTOR_MAP, not a sector;
    # capping it would block unrelated names once a few unmapped holdings
    # add up. Per-position and gross caps still bound those.
    if target_sector != "Other" and post_sector_pct > max_sector_exposure_pct + 1e-9:
        violations.append(
            f"post-trade {target_sector} exposure {post_sector_pct:.1%} exceeds "
            f"{max_sector_exposure_pct:.1%} cap"
        )

    return BuyRiskAssessment(
        post_position_pct=post_position_pct,
        post_gross_exposure_pct=post_gross_pct,
        post_cash_reserve_pct=post_cash_pct,
        post_sector_exposure_pct=post_sector_pct,
        violations=tuple(violations),
    )


def size_new_position(ctx: AllocationContext) -> float:
    """Dollar size for a new entry."""
    return ctx.equity * MAX_POSITION_PCT


def should_trim_for_rebalance(ctx: AllocationContext, ticker: str) -> float:
    """Returns dollars to sell back toward MAX_POSITION_PCT if the position has grown."""
    mv = ctx.current_positions.get(ticker, 0.0)
    if ctx.equity <= 0:
        return 0.0
    weight = mv / ctx.equity
    if weight < REBALANCE_TRIM_PCT:
        return 0.0
    target_mv = ctx.equity * MAX_POSITION_PCT
    return max(0.0, mv - target_mv)


def trailing_stop_triggered(peak_price: float, current_price: float) -> bool:
    if peak_price <= 0:
        return False
    return current_price < peak_price * (1 - TRAILING_STOP_PCT)
