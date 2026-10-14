"""Intelligence API (``/intel/*``): Portfolio Digest, PORT-lite attribution,
the strategy-drift audit, the events timeline and the ranked screener.
Read-only over the local DB (see ``bot.intel``); ``/screen`` is a POST only
because its filter list is a JSON body. Percents are percent points."""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from bot import intel

router = APIRouter(prefix="/intel", tags=["intel"])


@router.get("/digest")
def digest() -> dict:
    return intel.digest()


@router.get("/attribution")
def attribution(days: int = Query(30, ge=1, le=365)) -> dict:
    return intel.attribution(days)


@router.get("/drift")
def drift() -> dict:
    return intel.drift()


@router.get("/timeline")
def timeline(days: int = Query(21, ge=1, le=120)) -> dict:
    return intel.timeline(days)


class ScreenFilter(BaseModel):
    metric: str = Field(..., max_length=40)
    op: str = Field(..., max_length=4)
    value: float


class ScreenRank(BaseModel):
    metric: str = Field(..., max_length=40)
    weight: float = 1.0
    direction: str = "high"


class ScreenRequest(BaseModel):
    filters: list[ScreenFilter] = Field(default_factory=list, max_length=20)
    rank_by: Optional[list[ScreenRank]] = Field(None, max_length=10)
    limit: int = Field(25, ge=1, le=100)
    universe: str = "full"


@router.post("/screen")
def screen(req: ScreenRequest) -> dict:
    """Same metric ids as the rule DSL (``GET /rules/metrics``); unknown
    metric, op, direction or universe → 400."""
    try:
        return intel.screen(
            [f.model_dump() for f in req.filters],
            [r.model_dump() for r in req.rank_by] if req.rank_by else None,
            limit=req.limit, universe=req.universe,
        )
    except intel.ScreenError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
