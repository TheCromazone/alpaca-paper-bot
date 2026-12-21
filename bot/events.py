"""The agent activity ledger (``agent_events``). See ``bot.db.AgentEvent``.

``record`` never raises: an event is a side-channel of something that
already happened (an order, a run), and failing to log it must not undo or
fail the thing itself.
"""
from __future__ import annotations

from datetime import datetime, timezone

from loguru import logger
from sqlalchemy import desc, select

from bot.db import AgentEvent, SessionLocal

SEVERITY = {"info": 0, "watch": 1, "act": 2, "breach": 3}


def record(kind: str, source: str | None, title: str, *, symbol: str | None = None,
           detail: str | None = None, severity: int = 0, payload: dict | None = None,
           ref: str | int | None = None) -> int | None:
    try:
        with SessionLocal.begin() as s:
            ev = AgentEvent(
                at=datetime.now(timezone.utc), kind=kind[:16], source=(source or "system")[:32],
                severity=int(severity), symbol=(symbol or None) and symbol.upper()[:16],
                title=title[:500], detail=(detail or None) and detail[:4000],
                payload=payload or {}, ref=None if ref is None else str(ref)[:64],
            )
            s.add(ev)
            s.flush()
            return ev.id
    except Exception as exc:  # pragma: no cover — DB contention only
        logger.warning("agent event {} not recorded: {}", kind, exc)
        return None


def as_dict(ev: AgentEvent) -> dict:
    at = ev.at if ev.at.tzinfo else ev.at.replace(tzinfo=timezone.utc)
    return {
        "id": ev.id, "at": at.isoformat(), "kind": ev.kind, "source": ev.source,
        "severity": ev.severity, "symbol": ev.symbol, "title": ev.title,
        "detail": ev.detail, "payload": ev.payload or {}, "ref": ev.ref,
    }


def recent(*, since_id: int = 0, limit: int = 100, kinds: list[str] | None = None,
           symbol: str | None = None) -> list[dict]:
    """Newest first; ``since_id`` returns only rows after that id (the
    dashboard's notification poll)."""
    q = select(AgentEvent).order_by(desc(AgentEvent.id)).limit(max(1, min(limit, 500)))
    if since_id:
        q = q.where(AgentEvent.id > since_id)
    if kinds:
        q = q.where(AgentEvent.kind.in_(kinds))
    if symbol:
        q = q.where(AgentEvent.symbol == symbol.upper())
    with SessionLocal() as s:
        return [as_dict(e) for e in s.scalars(q).all()]
