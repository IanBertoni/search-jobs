"""Daily Telegram digest: proof the automation is alive, plus what is waiting.

Silence from radar_watch.py means "nothing new" or "broken"; this message tells
them apart. Every run of radar_watch.py and outbox.py appends one line to
03_tracking/logs/runs.jsonl (config.record_run), and outbox.py (Task Scheduler, daily
9:00) sends the digest after its own run: radar runs and alerts in the last
24 h, new and pending pitches, and ERROR lines in yesterday's and today's log.
"""

import json
import logging
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import requests

from config import RUNS_LOG, TRACKING_DIR
from radar_watch import send_telegram

LOG_DIR = TRACKING_DIR / "logs"
WINDOW = timedelta(hours=24)
REVIEW_MARK = "⚠️"  # pitch.REVIEW_FLAG starts with it

logger = logging.getLogger(__name__)


def recent_runs(path: Path, now: datetime, window: timedelta = WINDOW) -> list[dict]:
    """Runs inside the window, oldest first; corrupt lines are skipped."""
    if not path.exists():
        return []
    runs = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            run = json.loads(line)
            at = datetime.fromisoformat(run["at"])
        except (json.JSONDecodeError, KeyError, TypeError, ValueError):
            continue
        if now - at <= window:
            runs.append(run)
    return runs


def error_count(log_dir: Path, today: date) -> int:
    """ERROR lines in yesterday's and today's scraper_YYYY-MM-DD.log."""
    total = 0
    for day in (today - timedelta(days=1), today):
        log = log_dir / f"scraper_{day.isoformat()}.log"
        if log.exists():
            text = log.read_text(encoding="utf-8", errors="replace")
            total += text.count(" - ERROR - ")
    return total


def _radar_line(runs: list[dict]) -> str:
    radar = [r for r in runs if r.get("script") == "radar_watch"]
    if not radar:
        return (
            "⚠️ HN radar: 0 corridas en 24 h. Revisá la tarea HNRadar en el "
            "Programador de Tareas (¿la PC estuvo apagada?)."
        )
    alerts = sum(r.get("avisados", 0) for r in radar)
    return f"HN radar: {len(radar)} corridas en 24 h, {alerts} avisos"


def _outbox_line(state: dict, today: date) -> str:
    sent = set(state["sent"])
    pending = [state["drafts"][x] for x in state["order"] if x not in sent]
    new = [d for d in pending if d["creado"].startswith(today.isoformat())]
    review = sum(d["pitch"].startswith(REVIEW_MARK) for d in new)
    return (
        f"Outbox: {len(new)} pitches nuevos ({review} a revisar), "
        f"{len(pending)} pendientes"
    )


def digest_message(
    state: dict, runs: list[dict], errors: int, today: date, followups: str = ""
) -> str:
    lines = [
        f"📊 Resumen diario {today.isoformat()}",
        _radar_line(runs),
        _outbox_line(state, today),
    ]
    if errors:
        lines.append(f"Errores en los logs de ayer y hoy: {errors} (03_tracking/logs)")
    if followups:  # followup.py's line, from outbox.py's daily run
        lines.append(followups)
    return "\n".join(lines)


def send_digest(
    state: dict,
    session: requests.Session,
    now: datetime | None = None,
    followups: str = "",
) -> None:
    """Build and send the digest; a Telegram failure is logged, never raised."""
    now = now or datetime.now(UTC)
    text = digest_message(
        state,
        recent_runs(RUNS_LOG, now),
        error_count(LOG_DIR, now.date()),
        now.date(),
        followups,
    )
    try:
        send_telegram(text, session)
    except RuntimeError as error:
        logger.error("resumen diario: %s", error)
