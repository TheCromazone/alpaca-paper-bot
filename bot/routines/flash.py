"""Flash brief — a research-only routine fired by a market trigger (a
``brief`` rule) instead of the clock: Bloomberg ASKB's "brief on a market
trigger". Same toolbox as premarket, so it can never place an order.
"""
from __future__ import annotations

from bot.llm import prompts
from bot.llm.runner import run_routine


def run(trigger: str = "manual request from the user") -> int:
    token = prompts.FLASH_TRIGGER.set(trigger[:300])
    try:
        return run_routine("flash")
    finally:
        prompts.FLASH_TRIGGER.reset(token)
