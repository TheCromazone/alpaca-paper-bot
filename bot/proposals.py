"""Proposal queue — the "AI Instructions" tab (IBKR) / trade approvals
(Robinhood Agents).

A proposal is a parked ``place_buy`` / ``place_sell`` call. Approval re-runs
the real handler with every cap against a fresh portfolio snapshot (the
handler is the trust boundary, not this table). Queue time reserves no
capacity: two proposals that each fit can't both be approved past a cap,
because the second approval sees the first one's order.
"""
from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import desc, select

from bot import control, events
from bot.db import Proposal, SessionLocal

NY = ZoneInfo("America/New_York")


class ProposalError(Exception):
    pass


def _session_close(now: datetime) -> datetime:
    """16:00 ET today, or tomorrow's if it already passed. A proposal never
    outlives the session it was made for — a missed approval is no trade,
    never a stale fill."""
    ny = now.astimezone(NY)
    close = datetime.combine(ny.date(), time(16, 0), tzinfo=NY)
    if ny >= close:
        close += timedelta(days=1)
    return close.astimezone(timezone.utc)


def _aware(dt: datetime | None) -> datetime | None:
    if dt is not None and dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def as_dict(p: Proposal) -> dict:
    iso = lambda d: _aware(d).isoformat() if d else None  # noqa: E731
    return {
        "id": p.id, "created_at": iso(p.created_at), "expires_at": iso(p.expires_at),
        "decided_at": iso(p.decided_at), "source": p.source, "side": p.side,
        "symbol": p.symbol, "args": p.args or {}, "thesis": p.thesis,
        "review": p.review or {}, "status": p.status, "result": p.result, "error": p.error,
    }


def queue(side: str, symbol: str, args: dict, *, thesis: str | None, review: dict) -> dict:
    now = datetime.now(timezone.utc)
    src = control.current_source() or "desk"
    with SessionLocal.begin() as s:
        p = Proposal(
            created_at=now, expires_at=_session_close(now), source=src[:32], side=side,
            symbol=symbol, args=dict(args), thesis=thesis, review=review, status="pending",
        )
        s.add(p)
        s.flush()
        out = as_dict(p)
    notional = args.get("notional_usd")
    size = f"${float(notional):,.0f}" if notional else f"{args.get('qty', 'all')} sh"
    events.record(
        "proposal", src, f"Approve? {side.upper()} {symbol} {size}",
        symbol=symbol, detail=thesis, severity=2, ref=out["id"],
        payload={"proposal_id": out["id"], "side": side, "review": review},
    )
    return {"status": "queued", "proposal_id": out["id"], "symbol": symbol, "side": side,
            "expires_at": out["expires_at"],
            "note": "queued for the user's approval; caps re-run at approval time"}


def source_of(pid: int) -> str | None:
    with SessionLocal() as s:
        p = s.get(Proposal, pid)
        return p.source if p else None


def get(pid: int) -> dict | None:
    with SessionLocal() as s:
        p = s.get(Proposal, pid)
        return as_dict(p) if p else None


def list_(status: str | None = None, limit: int = 50) -> list[dict]:
    q = select(Proposal).order_by(desc(Proposal.id)).limit(max(1, min(limit, 200)))
    if status:
        q = q.where(Proposal.status == status)
    with SessionLocal() as s:
        return [as_dict(p) for p in s.scalars(q).all()]


def _claim(pid: int, new_status: str) -> Proposal:
    """Move a pending proposal to ``new_status`` atomically, so a double
    click (or the dashboard and the Desk at once) can't approve it twice."""
    now = datetime.now(timezone.utc)
    with SessionLocal.begin() as s:
        p = s.get(Proposal, pid)
        if p is None:
            raise ProposalError(f"proposal {pid} not found")
        if p.status != "pending":
            raise ProposalError(f"proposal {pid} is already {p.status}")
        if _aware(p.expires_at) <= now:
            p.status, p.decided_at = "expired", now
            s.flush()
            raise ProposalError(f"proposal {pid} expired at {_aware(p.expires_at).isoformat()}")
        p.status, p.decided_at = new_status, now
        s.flush()
        s.expunge(p)
        return p


def approve(pid: int, *, by: str = "user") -> dict:
    from bot.llm import tools

    p = _claim(pid, "approving")
    handler = tools._h_place_buy if p.side == "buy" else tools._h_place_sell
    try:
        with control.acting_as(f"proposal:{pid}", bypass=True):
            result = handler(dict(p.args or {}))
    except tools.ToolError as exc:
        _finish(pid, "failed", error=str(exc))
        events.record("error", by, f"Approved {p.side.upper()} {p.symbol} refused by caps",
                      symbol=p.symbol, detail=str(exc), severity=2, ref=pid)
        raise ProposalError(str(exc)) from exc
    except Exception as exc:
        _finish(pid, "failed", error=repr(exc))
        raise
    _finish(pid, "executed", result=result)
    events.record("approved", by, f"Approved {p.side.upper()} {p.symbol}", symbol=p.symbol,
                  ref=pid, payload={"order_id": result.get("order_id")})
    return {"proposal": get(pid), "result": result}


def decline(pid: int, *, by: str = "user", reason: str = "") -> dict:
    p = _claim(pid, "declined")
    if reason:
        _finish(pid, "declined", error=reason)
    events.record("declined", by, f"Declined {p.side.upper()} {p.symbol}", symbol=p.symbol,
                  detail=reason or None, ref=pid)
    return get(pid) or {}


def _finish(pid: int, status: str, *, result: dict | None = None, error: str | None = None) -> None:
    with SessionLocal.begin() as s:
        p = s.get(Proposal, pid)
        p.status = status
        if result is not None:
            p.result = result
        if error is not None:
            p.error = error[:2000]


def expire_stale() -> int:
    now = datetime.now(timezone.utc)
    with SessionLocal.begin() as s:
        rows = s.scalars(select(Proposal).where(Proposal.status == "pending")).all()
        stale = [p for p in rows if _aware(p.expires_at) <= now]
        for p in stale:
            p.status, p.decided_at = "expired", now
        gone = [(p.id, p.side, p.symbol) for p in stale]
    for pid, side, sym in gone:
        events.record("expired", "system", f"Expired unapproved {side.upper()} {sym}",
                      symbol=sym, ref=pid)
    return len(gone)


def pending_count() -> int:
    from sqlalchemy import func
    with SessionLocal() as s:
        return s.scalar(select(func.count()).select_from(Proposal)
                        .where(Proposal.status == "pending")) or 0
