"""Canonical LLM-routine schedule (America/New_York) — one source for the
API's countdown endpoint and the chat agent's status tool. ``bot/main.py``
registers the same times on APScheduler; keep the two in step."""
from __future__ import annotations

from datetime import datetime, timezone

ROUTINE_SCHEDULE: list[dict] = [
    {"name": "premarket",     "day_of_week": "mon-fri", "hour": 7,  "minute": 0},
    {"name": "execute",       "day_of_week": "mon-fri", "hour": 9,  "minute": 30},
    {"name": "midday",        "day_of_week": "mon-fri", "hour": 13, "minute": 0},
    {"name": "close",         "day_of_week": "mon-fri", "hour": 16, "minute": 0},
    {"name": "weekly_review", "day_of_week": "fri",     "hour": 17, "minute": 0},
]


def next_firing_utc(entry: dict, now: datetime | None = None) -> datetime:
    """Next UTC datetime matching the cron tuple; DST handled by the tz."""
    from apscheduler.triggers.cron import CronTrigger
    trig = CronTrigger(
        day_of_week=entry["day_of_week"],
        hour=entry["hour"],
        minute=entry["minute"],
        timezone="America/New_York",
    )
    fire = trig.get_next_fire_time(None, now or datetime.now(timezone.utc))
    return fire.astimezone(timezone.utc)


def next_routines(now: datetime | None = None) -> list[dict]:
    """Every routine with its next firing, soonest first."""
    now = now or datetime.now(timezone.utc)
    out = []
    for entry in ROUTINE_SCHEDULE:
        fire = next_firing_utc(entry, now)
        out.append({
            **entry,
            "next_fire_utc": fire.isoformat(),
            "seconds_until": max(0, int((fire - now).total_seconds())),
        })
    out.sort(key=lambda e: e["seconds_until"])
    return out
