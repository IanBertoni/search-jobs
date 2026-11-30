"""Outbox: ATS radar leads -> pitches drafted by Groq with the giga prompt.

Runs the ATS radar (Greenhouse/Lever/Ashby careers pages, see ats_radar.py), lets
Groq judge only postings it has never seen (apply/stretch/skip), and drafts a
pitch with 01_assets/pitch/giga_prompt_private.txt for each one that fits.
Only drafts: you copy the pitch, apply by hand and mark it sent (CLAUDE.md).
State (drafts, skipped, sent, last order): 03_tracking/ats_outbox_state.json,
so a posting is judged and drafted once and a sent one never comes back.
Output: 03_tracking/OUTBOX.md, plus the daily Telegram digest (daily_digest.py)
Usage (from 02_automation/): python outbox.py [--verbose]
                             python outbox.py --sent URL [URL ...]
"""

import argparse
import json
import logging
import sys
from collections import Counter
from datetime import UTC, date, datetime
from pathlib import Path

import requests

from analytics import APPLICATIONS_CSV, Application, append_applications
from applied import drop_applied, load_applied
from ats_radar import (
    VERDICT_ORDER,
    candidates,
    fetch_all,
    fetch_getonboard,
    fresh,
    outbox_worthy,
    screen,
)
from config import GROQ_API_KEY, TRACKING_DIR, record_run, setup_logging
from daily_digest import send_digest
from followup import daily_followups
from pitch import OFFER_CHARS, draft, load_system_prompt

STATE = TRACKING_DIR / "ats_outbox_state.json"
OUTPUT = TRACKING_DIR / "OUTBOX.md"
MAX_NEW = 15  # postings judged per run: two Groq calls each (verdict + pitch)
# 37 of 59 pitches were one company: applying to all of them reads as spam
MAX_PER_COMPANY = 3
STALE_DAYS = 180  # evergreen postings (some open since 2019): flagged, not dropped

logger = logging.getLogger(__name__)


def job_message(job: dict) -> str:
    return (
        f"Empresa: {job['empresa']}\n"
        f"Rol: {job['titulo']}\n"
        f"Ubicación: {job['ubicacion']}\n\n"
        f"{job['texto'][:OFFER_CHARS]}"
    )


def _empty() -> dict:
    return {"drafts": {}, "skipped": [], "sent": [], "order": []}


def load_state(path: Path) -> dict:
    """Empty state if the file is missing or corrupt (logged)."""
    if not path.exists():
        return _empty()
    try:
        return {**_empty(), **json.loads(path.read_text(encoding="utf-8"))}
    except (json.JSONDecodeError, TypeError) as error:
        logger.error("corrupt %s, starting empty: %s", path, error)
        return _empty()


def save_state(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")


def update(
    jobs: list[dict],
    state: dict,
    session: requests.Session,
    system: str,
    limit: int = MAX_NEW,
) -> dict:
    """New state: unseen jobs judged, a pitch for each that fits (none mutated)."""
    seen = set(state["drafts"]) | set(state["skipped"]) | set(state["sent"])
    new = [j for j in jobs if j["link"] not in seen][:limit]
    # before the pitch: an off-profile "stretch" costs no second Groq call
    fits = [j for j in screen(new, session) if outbox_worthy(j)]
    fit_links = {j["link"] for j in fits}
    drafts = dict(state["drafts"])
    for job in fits:
        pitch = draft(system, job_message(job), session)
        if pitch is None:
            continue  # neither drafted nor skipped: retried next run
        drafts[job["link"]] = {
            "job": job,
            "pitch": pitch,
            "creado": datetime.now(UTC).isoformat(timespec="minutes"),
        }
    skipped = [j["link"] for j in new if j["link"] not in fit_links]
    return {
        **state,
        "drafts": drafts,
        "skipped": list(state["skipped"]) + skipped,
        "order": [j["link"] for j in jobs if j["link"] in drafts],
    }


def mark_sent(state: dict, links: list[str]) -> dict:
    sent = list(state["sent"]) + [x for x in links if x not in state["sent"]]
    return {**state, "sent": sent}


def sent_applications(state: dict, links: list[str], today: date) -> list[Application]:
    """applications.csv rows for links marked sent, company and title from the draft."""
    apps = []
    for link in links:
        job = state["drafts"].get(link, {}).get("job", {})
        if not job:
            logger.warning(
                "%s: no está en el outbox, completá empresa y puesto a mano", link
            )
        apps.append(
            Application(
                today,
                job.get("empresa", ""),
                job.get("titulo", ""),
                link,
                # Get on Board is a job portal; the rest are company ATS boards
                "portal" if "getonbrd.com" in link else "ats",
                "pending",
            )
        )
    return apps


def _age_days(publicado: str, today: date) -> int | None:
    try:
        return (today - date.fromisoformat(publicado[:10])).days
    except ValueError:
        return None


def _block(draft: dict, today: date) -> str:
    j = draft["job"]
    age = _age_days(j["publicado"], today)
    stale = (
        f" · ⏳ abierta hace {age} días (¿búsqueda permanente?)"
        if age is not None and age > STALE_DAYS
        else ""
    )
    return (
        f"## - [ ] **{j['empresa']} — {j['titulo']}**\n\n"
        f"- Veredicto: {j['verdict']} · {j.get('reason') or '?'}\n"
        f"- Ubicación: {j['ubicacion']} · Publicado: {j['publicado']}{stale}\n"
        f"- Link: {j['link']}\n"
        f"- Marcar enviado: `python outbox.py --sent {j['link']}`\n\n"
        f"{draft['pitch']}\n"
    )


def render(state: dict, today: date | None = None) -> str:
    """Unsent drafts still on the boards: apply before stretch, newest first.

    At most MAX_PER_COMPANY per company (the best ones): the rest stay in the
    state and show up as each shown one is sent.
    """
    today = today or date.today()
    sent = set(state["sent"])
    ready = [
        state["drafts"][link]
        for link in state["order"]
        if link in state["drafts"]
        and link not in sent
        and outbox_worthy(state["drafts"][link]["job"])
    ]
    newest = sorted(ready, key=lambda d: d["job"]["publicado"], reverse=True)
    ordered = sorted(newest, key=lambda d: VERDICT_ORDER.get(d["job"]["verdict"], 9))
    per_company = Counter()
    shown = []
    for d in ordered:
        per_company[d["job"]["empresa"]] += 1
        if per_company[d["job"]["empresa"]] <= MAX_PER_COMPANY:
            shown.append(d)
    header = (
        "# OUTBOX — careers pages de startups (ATS)\n\n"
        f"Generado: {datetime.now(UTC):%Y-%m-%d %H:%M} UTC. Revisá, copiá el pitch, "
        "aplicá a mano y marcalo: `python outbox.py --sent <link>`.\n"
    )
    if not shown:
        return header + "\nOutbox vacío: no hay pitches nuevos.\n"
    hidden = [
        f"{company}: {n - MAX_PER_COMPANY} pitches más"
        for company, n in per_company.items()
        if n > MAX_PER_COMPANY
    ]
    if hidden:
        header += (
            f"\nMáximo {MAX_PER_COMPANY} por empresa; en espera: "
            + "; ".join(hidden)
            + ".\n"
        )
    blocks = [_block(d, today) for d in shown]
    return header + "\n" + "\n---\n\n".join(blocks)


def build(session: requests.Session, today: date | None = None) -> dict:
    """ATS boards + Get on Board -> new pitches; save the state, rewrite OUTBOX.md.

    Free filters first (title, location, age, applied.txt): an old or
    off-profile posting never costs a Groq call. Drafts that drop out of the
    current job list (closed, or now older than MAX_AGE_DAYS) leave the OUTBOX.
    """
    system = load_system_prompt()
    posted = fetch_all(session) + fetch_getonboard(session)
    recent = fresh(candidates(posted), today or date.today())
    jobs = drop_applied(recent, load_applied())
    state = update(jobs, load_state(STATE), session, system)
    save_state(STATE, state)
    OUTPUT.write_text(render(state), encoding="utf-8")
    return state


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sent", nargs="+", metavar="URL", help="mark applied")
    parser.add_argument("--verbose", action="store_true", help="log INFO too")
    args = parser.parse_args()
    setup_logging(args.verbose)
    if args.sent:
        state = mark_sent(load_state(STATE), args.sent)
        save_state(STATE, state)
        OUTPUT.write_text(render(state), encoding="utf-8")
        added = append_applications(
            sent_applications(state, args.sent, date.today()), APPLICATIONS_CSV
        )
        print(f"enviados: {len(args.sent)} -> {OUTPUT}")
        print(f"applications.csv: {added} filas nuevas")
        return
    if not GROQ_API_KEY:
        sys.exit("GROQ_API_KEY missing in 02_automation/.env")
    session = requests.Session()
    state = build(session)
    pending = [x for x in state["order"] if x not in set(state["sent"])]
    record_run("outbox", {"pendientes": len(pending)})
    # daily run: follow-ups first so the digest reports them; the digest also
    # proves the radar is alive
    send_digest(state, session, followups=daily_followups())
    print(f"{len(pending)} pitches en el outbox -> {OUTPUT}")


if __name__ == "__main__":
    main()
