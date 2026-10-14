"""Agent control plane API: PAUSE, approval modes, the activity ledger, the
proposal queue and what-if reviews. Mutations are POST-only (a JSON body
forces a CORS preflight, the only CSRF barrier this localhost API has)."""
from __future__ import annotations

from typing import Literal, Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from bot import control, events, proposals
from bot.llm import tools as base

router = APIRouter(prefix="/agent", tags=["agent"])

_WHATIF_THESIS = (
    "Dashboard what-if review: a dry run through every cap and guard; no order is placed "
    "and nothing is recorded for it by this review."
)


@router.get("/state")
def agent_state() -> dict:
    latest = events.recent(limit=1)
    return {**control.state(), "pending": proposals.pending_count(),
            "last_event_id": latest[0]["id"] if latest else 0}


class PauseRequest(BaseModel):
    paused: bool
    reason: str = Field("", max_length=300)


@router.post("/pause")
def agent_pause(req: PauseRequest) -> dict:
    return control.set_paused(req.paused, by="user", reason=req.reason)


class ModeRequest(BaseModel):
    routine: Literal["execute", "midday"]
    mode: Literal["auto", "approve"]


@router.post("/mode")
def agent_mode(req: ModeRequest) -> dict:
    return control.set_approval_mode(req.routine, req.mode, by="user")


@router.get("/events")
def agent_events(
    since: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
    kinds: Optional[str] = Query(None, description="comma-separated"),
    symbol: Optional[str] = None,
) -> dict:
    ks = [k.strip() for k in kinds.split(",") if k.strip()] if kinds else None
    return {"events": events.recent(since_id=since, limit=limit, kinds=ks, symbol=symbol)}


@router.get("/proposals")
def agent_proposals(status: Optional[str] = None, limit: int = Query(50, ge=1, le=200)) -> dict:
    return {"proposals": proposals.list_(status, limit=limit), **control.state()}


@router.post("/proposals/{pid}/approve")
def approve(pid: int) -> dict:
    try:
        return proposals.approve(pid, by="user")
    except proposals.ProposalError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


class DeclineRequest(BaseModel):
    reason: str = Field("", max_length=500)


@router.post("/proposals/{pid}/decline")
def decline(pid: int, req: DeclineRequest) -> dict:
    try:
        return proposals.decline(pid, by="user", reason=req.reason)
    except proposals.ProposalError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


class ReviewRequest(BaseModel):
    side: Literal["buy", "sell"]
    symbol: str = Field(..., min_length=1, max_length=12)
    notional_usd: Optional[float] = Field(None, gt=0)
    qty: Optional[float] = Field(None, gt=0)


@router.post("/review")
def review(req: ReviewRequest) -> dict:
    """The what-if card: the bot's caps applied to a hypothetical order."""
    try:
        if req.side == "buy":
            if not req.notional_usd:
                raise HTTPException(status_code=400, detail="notional_usd is required for a buy")
            return base._h_review_buy({"symbol": req.symbol, "notional_usd": req.notional_usd,
                                       "thesis": _WHATIF_THESIS})
        return base._h_review_sell({"symbol": req.symbol, "qty": req.qty or "all",
                                    "reason": _WHATIF_THESIS})
    except base.ToolError as exc:  # argument errors before the review starts
        raise HTTPException(status_code=400, detail=str(exc))
