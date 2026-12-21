"""Research lab API: routine replay, backtests, virtual sleeves. Read-only
over the DB; the backtest is POST only because its spec is a JSON body."""
from __future__ import annotations

from typing import Any, Optional, Union

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from bot import lab

router = APIRouter(prefix="/lab", tags=["lab"])


@router.get("/runs")
def lab_runs(limit: int = Query(30, ge=1, le=200)) -> dict:
    return {"runs": lab.runs(limit)}


@router.get("/runs/{run_id}/replay")
def lab_replay(run_id: int) -> dict:
    out = lab.replay(run_id)
    if out is None:
        raise HTTPException(status_code=404, detail=f"run {run_id} not found")
    return out


class BacktestRequest(BaseModel):
    # Loose on purpose: lab.parse_strategy validates and answers 400 with a
    # message the dashboard can show, where pydantic would answer 422.
    strategy: Union[dict[str, Any], str]
    start: Optional[str] = None
    end: Optional[str] = None
    symbols: Optional[Union[list[str], str]] = None
    capital: float = 100_000.0


@router.post("/backtest")
def lab_backtest(req: BacktestRequest) -> dict:
    try:
        return lab.backtest(req.strategy, start=req.start, end=req.end,
                            symbols=req.symbols, capital=req.capital)
    except lab.LabError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/sleeves")
def lab_sleeves() -> dict:
    return {"sleeves": lab.sleeves()}
