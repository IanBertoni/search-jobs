"""Follow-ups: applications pending for 7+ days get one short follow-up, once.

Reads 03_tracking/applications.csv. Each application due (estado pending,
fecha_envio at least FOLLOWUP_DAYS ago, never followed up) gets:
- a Gmail draft (never sent) if there is an email: 03_tracking/contacts.txt
  (`empresa | email`, one per line) or an address in the link column;
- the email text to send by hand, if Gmail isn't authorized yet;
- otherwise a LinkedIn note (<= 300 chars) for the recruiter or hiring manager,
  who you look up by hand (scraping LinkedIn breaks its terms).
State in 03_tracking/followup_state.json, so nobody gets two follow-ups; texts
in 03_tracking/FOLLOWUPS.md. outbox.py runs this daily before the Telegram
digest, which gets one line about it.
Usage (from 02_automation/): python followup.py [--dry-run]
"""

import argparse
import json
import logging
from datetime import date
from pathlib import Path

import requests

from analytics import APPLICATIONS_CSV, Application, load_applications
from config import PROFILE, TRACKING_DIR, setup_logging
from gmail_drafts import cached_session, create_draft, find_email

FOLLOWUP_DAYS = 7
LINKEDIN_NOTE_MAX = 300  # LinkedIn's limit for a connection request note
STATE = TRACKING_DIR / "followup_state.json"
CONTACTS = TRACKING_DIR / "contacts.txt"
OUTPUT = TRACKING_DIR / "FOLLOWUPS.md"
logger = logging.getLogger(__name__)


def key(app: Application) -> str:
    # email applications have no link: company + role tells them apart
    return app.link or f"{app.empresa}|{app.puesto}".lower()


def due(
    apps: list[Application], done: dict, today: date, days: int = FOLLOWUP_DAYS
) -> list[Application]:
    """Pending applications sent ``days``+ days ago, not followed up; oldest first."""
    ready = [
        a
        for a in apps
        if a.estado == "pending"
        and a.fecha_envio is not None
        and (today - a.fecha_envio).days >= days
        and key(a) not in done
    ]
    return sorted(ready, key=lambda a: a.fecha_envio)


def load_contacts(path: Path) -> dict[str, str]:
    """{lowercase company: email} from `empresa | email` lines; # comments."""
    if not path.exists():
        return {}
    contacts = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        company, sep, email = (part.strip() for part in line.partition("|"))
        if sep and company and "@" in email:
            contacts[company.lower()] = email
    return contacts


def _sent_on(app: Application) -> str:
    return f"{app.fecha_envio:%B} {app.fecha_envio.day}"


def email_text(app: Application, profile: dict) -> tuple[str, str]:
    # one line: a CR/LF from the CSV would break (or inject into) the header
    subject = f"Following up on my application: {' '.join(app.puesto.split())}"
    body = (
        f"Hi {app.empresa} team,\n\n"
        f"I applied for the {app.puesto} position on {_sent_on(app)} and wanted "
        "to briefly follow up: I'm still very interested in the role.\n\n"
        f"My recent work is public at {profile['github']}. I'm happy to answer "
        "any questions or complete a technical exercise.\n\n"
        f"Thanks for your time,\n{profile['name']}\n"
    )
    return subject, body


def linkedin_note(app: Application, profile: dict) -> str:
    def note(role: str) -> str:
        return (
            f"Hi! I applied for the {role} role at {app.empresa} on {_sent_on(app)}"
            f" and I'm still very interested. My work: {profile['github']}."
            f" Happy to share more. Thanks! {profile['name']}"
        )

    room = LINKEDIN_NOTE_MAX - len(note(""))
    role = app.puesto if len(app.puesto) <= room else app.puesto[: room - 1] + "…"
    return note(role)


def _entry(app: Application, today: date, canal: str, to: str, texto: str) -> dict:
    return {
        "fecha": today.isoformat(),
        "empresa": app.empresa,
        "puesto": app.puesto,
        "canal": canal,
        "to": to,
        "texto": texto,
    }


def follow_up(
    apps: list[Application],
    contacts: dict[str, str],
    gmail: requests.Session | None,
    today: date,
    profile: dict,
) -> dict[str, dict]:
    """{key: entry} for each follow-up made; a failed Gmail draft is retried tomorrow."""
    done = {}
    for app in apps:
        to = contacts.get(app.empresa.lower()) or find_email(app.link)
        if not to:
            note = linkedin_note(app, profile)
            done[key(app)] = _entry(app, today, "linkedin", "", note)
            continue
        subject, body = email_text(app, profile)
        if gmail is None:
            done[key(app)] = _entry(app, today, "email", to, f"{subject}\n\n{body}")
            continue
        try:
            create_draft(gmail, to, subject, body)
        # broad on purpose: a bad header (ValueError) or a Google token refresh
        # error must not lose the drafts already made in this run (they'd be
        # duplicated tomorrow) nor crash outbox.py before the digest
        except Exception as error:  # noqa: BLE001
            logger.error("follow-up %s: %s", app.empresa, error)
            continue
        done[key(app)] = _entry(app, today, "gmail", to, f"{subject}\n\n{body}")
    return done


def render(done: dict[str, dict], apps: list[Application]) -> str:
    """FOLLOWUPS.md: follow-ups whose application is still pending, newest first."""
    pending = {key(a) for a in apps if a.estado == "pending"}
    shown = sorted(
        (e for k, e in done.items() if k in pending),
        key=lambda e: e["fecha"],
        reverse=True,
    )
    how = {
        "gmail": "borrador en Gmail, revisalo y envialo",
        "email": "mandalo por mail (Gmail sin autorizar)",
        "linkedin": "buscá al recruiter o hiring manager en LinkedIn y mandale esta nota",
    }
    blocks = [
        f"## {e['empresa']} — {e['puesto']} ({e['fecha']})\n\n"
        f"- {how[e['canal']]}{f': {e['to']}' if e['to'] else ''}\n\n"
        f"```\n{e['texto']}\n```\n"
        for e in shown
    ]
    header = (
        "# Seguimientos pendientes\n\n"
        "Cuando una empresa conteste, actualizá `estado` en applications.csv.\n\n"
    )
    return header + ("\n".join(blocks) if blocks else "Nada por ahora.\n")


def digest_line(new: dict[str, dict]) -> str:
    if not new:
        return "Seguimientos: ninguno vencido hoy"
    canales = [e["canal"] for e in new.values()]
    gmail, linkedin = canales.count("gmail"), canales.count("linkedin")
    email = canales.count("email")
    return (
        f"Seguimientos: {len(new)} nuevos ({gmail} borrador en Gmail, "
        f"{email} por mail a mano, {linkedin} para LinkedIn) -> FOLLOWUPS.md"
    )


def _load_state(path: Path) -> dict:
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def run_followups(
    today: date | None = None, gmail: requests.Session | None = None
) -> str:
    """The daily run: follow-ups, state and FOLLOWUPS.md. Never raises (digest line)."""
    today = today or date.today()
    try:
        apps = load_applications(APPLICATIONS_CSV)
        done = _load_state(STATE)
        new = follow_up(
            due(apps, done, today), load_contacts(CONTACTS), gmail, today, PROFILE
        )
        merged = {**done, **new}
        STATE.write_text(
            json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        OUTPUT.write_text(render(merged, apps), encoding="utf-8")
    except (OSError, ValueError) as error:
        logger.error("follow-ups: %s", error)
        return f"Seguimientos: error ({error}), revisá los logs"
    return digest_line(new)


def daily_followups() -> str:
    """outbox.py's daily run: Gmail only if already authorized (no browser)."""
    try:
        gmail = cached_session()
    # libs missing, bad token, a network error refreshing it: no Gmail today,
    # but the digest still goes out
    except Exception as error:  # noqa: BLE001
        logger.error("gmail: %s", error)
        gmail = None
    return run_followups(gmail=gmail)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dry-run", action="store_true", help="solo listar los vencidos"
    )
    parser.add_argument("--verbose", action="store_true", help="log INFO too")
    args = parser.parse_args()
    setup_logging(args.verbose)
    if args.dry_run:
        apps = due(
            load_applications(APPLICATIONS_CSV), _load_state(STATE), date.today()
        )
        for app in apps:
            print(f"{app.fecha_envio} | {app.empresa} | {app.puesto} | {app.canal}")
        print(f"{len(apps)} seguimientos vencidos")
        return
    print(daily_followups())
    print(f"-> {OUTPUT}")


if __name__ == "__main__":
    main()
