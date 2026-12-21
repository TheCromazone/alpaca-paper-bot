"""Alerts, Loops and brief triggers (spec §B). Validation and plain-English
``describe`` live in ``bot.rules`` so the dashboard and the Desk sign off on
the same text. Mutations are POST-only (a JSON body forces a CORS
preflight, the only CSRF barrier this localhost API has)."""
from __future__ import annotations

from typing import Any, Literal, Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from bot import metrics, rules

router = APIRouter(prefix="/rules", tags=["rules"])


def _fail(exc: rules.RuleError) -> HTTPException:
    return HTTPException(status_code=404 if isinstance(exc, rules.RuleNotFound) else 400, detail=str(exc))


@router.get("")
def list_rules(status: Optional[str] = None) -> dict:
    return {"rules": rules.list_(status)}


class RuleCreate(BaseModel):
    kind: Literal["alert", "loop", "brief"]
    name: str = Field(..., min_length=1, max_length=80)
    condition: Any
    action: Optional[dict] = None
    mode: Literal["auto", "approve"] = "approve"
    severity: int = Field(1, ge=0, le=3)
    cooldown_min: int = Field(60, ge=1, le=10080)
    once: bool = False
    source_text: Optional[str] = Field(None, max_length=2000)


@router.post("")
def create_rule(req: RuleCreate) -> dict:
    try:
        return rules.create(**req.model_dump())
    except rules.RuleError as exc:
        raise _fail(exc)


@router.get("/log")
def rules_log(limit: int = Query(100, ge=1, le=500)) -> dict:
    return {"events": rules.log(limit)}


@router.get("/metrics")
def rules_metrics() -> dict:
    return {"metrics": metrics.catalog(), "ops": list(rules.OPS)}


class StatusRequest(BaseModel):
    status: Literal["active", "paused", "deleted"]


@router.post("/{rid}/status")
def set_status(rid: int, req: StatusRequest) -> dict:
    try:
        return rules.set_status(rid, req.status)
    except rules.RuleError as exc:
        raise _fail(exc)


@router.post("/{rid}/test")
def test_rule(rid: int) -> dict:
    """Evaluate now against live data; fires nothing."""
    try:
        return rules.test(rid)
    except rules.RuleError as exc:
        raise _fail(exc)
