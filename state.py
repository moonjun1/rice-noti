"""
State persistence module.

Stores and retrieves the last seen Instagram post ID and the last date
the noon notification was sent, so duplicate Slack messages are avoided
across process restarts.

Data is persisted to ``state.json`` in the same directory as this file.

Schema::

    {
      "last_post_id": "ABC123xyz",
      "last_noon_sent_date": "2024-06-01"
    }
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

STATE_FILE: Path = Path(__file__).parent / "state.json"


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _load() -> dict:
    """Read state.json and return its contents as a dict (empty dict on any error)."""
    if not STATE_FILE.exists():
        return {}
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception as exc:
        logger.warning("Could not read state file %s: %s", STATE_FILE, exc)
        return {}


def _save(state: dict) -> None:
    """Write *state* to state.json atomically."""
    try:
        STATE_FILE.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")
    except Exception as exc:
        logger.warning("Could not write state file %s: %s", STATE_FILE, exc)


# ---------------------------------------------------------------------------
# Public API — last seen post
# ---------------------------------------------------------------------------


def get_last_post_id() -> Optional[str]:
    """Return the last seen Instagram post ID, or None if not set."""
    return _load().get("last_post_id")


def set_last_post_id(post_id: str) -> None:
    """Persist *post_id* as the last seen Instagram post ID."""
    state = _load()
    state["last_post_id"] = post_id
    _save(state)
    logger.debug("State: last_post_id updated to %s", post_id)


# ---------------------------------------------------------------------------
# Public API — noon notification date
# ---------------------------------------------------------------------------


def get_last_noon_sent_date() -> Optional[str]:
    """Return the ISO date (YYYY-MM-DD) of the last noon notification, or None."""
    return _load().get("last_noon_sent_date")


def set_last_noon_sent_date(date_str: str) -> None:
    """Persist *date_str* (YYYY-MM-DD) as the date the noon notification was last sent."""
    state = _load()
    state["last_noon_sent_date"] = date_str
    _save(state)
    logger.debug("State: last_noon_sent_date updated to %s", date_str)


# ---------------------------------------------------------------------------
# Public API — per-meal sent date (lunch / dinner / weekly)
# ---------------------------------------------------------------------------


def _get_date(key: str) -> Optional[str]:
    return _load().get(key)


def _set_date(key: str, date_str: str) -> None:
    state = _load()
    state[key] = date_str
    _save(state)
    logger.debug("State: %s updated to %s", key, date_str)


def get_last_lunch_sent_date() -> Optional[str]:
    return _get_date("last_lunch_sent_date")


def set_last_lunch_sent_date(date_str: str) -> None:
    _set_date("last_lunch_sent_date", date_str)


def get_last_dinner_sent_date() -> Optional[str]:
    return _get_date("last_dinner_sent_date")


def set_last_dinner_sent_date(date_str: str) -> None:
    _set_date("last_dinner_sent_date", date_str)


def get_last_weekly_sent_date() -> Optional[str]:
    return _get_date("last_weekly_sent_date")


def set_last_weekly_sent_date(date_str: str) -> None:
    _set_date("last_weekly_sent_date", date_str)
