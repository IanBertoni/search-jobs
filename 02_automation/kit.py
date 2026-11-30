"""Application kits: one folder per OUTBOX posting, freshest first, ready to send.

Each folder (03_tracking/kits/<empresa>_<titulo>/) holds the ATS-tailored CV
(PDF + HTML, cv_tailor.py), the pitch from the OUTBOX, the link and the ATS
coverage. 03_tracking/kits/INDEX.md lists the pending kits, newest postings
first. Applying stays manual (CLAUDE.md): open the kit, paste, upload, send,
then `python outbox.py --sent <link>`.
A kit is built once: re-running reuses existing folders without calling Groq.
Usage (from 02_automation/): python kit.py [--top N] [--max-age DAYS] [--cv PATH] [--no-pdf]
"""

import argparse
import json
import logging
import re
import sys
from collections import Counter
from datetime import date
from pathlib import Path

import requests
from bs4 import BeautifulSoup

from applied import drop_applied, load_applied
from ats_radar import outbox_worthy
from config import GROQ_API_KEY, PROFILE, TRACKING_DIR, setup_logging
from cv_tailor import export_pdf, tailor_cv
from outbox import MAX_PER_COMPANY, STATE, job_message, load_state
from tailoring_engine import CV_HTML, slug

KITS_DIR = TRACKING_DIR / "kits"
TOP_N = 5  # two Groq calls each, and about what you can send in a sitting
MAX_AGE_DAYS = 30  # older postings rarely answer: the kit is for fresh ones
LOW_COVERAGE = 0.25  # below this share of ATS keywords, the kit says so
META = "kit.json"
UNSAFE_FILENAME = re.compile(r'[<>:"/\\|?*]')  # not allowed in Windows names
logger = logging.getLogger(__name__)


def _age_days(publicado: str, today: date) -> int | None:
    try:
        return (today - date.fromisoformat(publicado[:10])).days
    except ValueError:
        return None


def pick(
    state: dict, today: date, top: int, max_age: int, applied: dict[str, str]
) -> list[dict]:
    """Unsent drafts still on the boards, newest postings first (undated last).

    Skips companies in applied.txt and postings older than ``max_age`` days;
    at most MAX_PER_COMPANY per company, like the OUTBOX.
    """
    sent = set(state["sent"])
    live = [
        state["drafts"][link]
        for link in state["order"]
        if link in state["drafts"]
        and link not in sent
        and outbox_worthy(state["drafts"][link]["job"])
    ]
    allowed = {j["link"] for j in drop_applied([d["job"] for d in live], applied)}
    fresh = [
        d
        for d in live
        if d["job"]["link"] in allowed
        and (_age_days(d["job"]["publicado"], today) or 0) <= max_age
    ]
    # "0" sorts before any ISO date: undated postings land last, newest first
    fresh.sort(key=lambda d: d["job"]["publicado"] or "0", reverse=True)
    per_company: Counter[str] = Counter()
    picked = []
    for draft in fresh:
        per_company[draft["job"]["empresa"]] += 1
        if per_company[draft["job"]["empresa"]] <= MAX_PER_COMPANY:
            picked.append(draft)
    return picked[:top]


def kit_dir(job: dict, root: Path) -> Path:
    return root / f"{slug(job['empresa'])}_{slug(job['titulo'])}"


def _sheet(
    job: dict, covered: int, total: int, missing: list[str], pdf_name: str
) -> str:
    low = (
        "\n> ⚠️ cobertura baja: ¿vale la pena? Mirá las faltantes antes de mandar.\n"
        if _low(covered, total)
        else ""
    )
    return (
        f"# {job['empresa']} — {job['titulo']}\n\n"
        f"- Link: {job['link']}\n"
        f"- Publicado: {job['publicado'] or '?'} · Veredicto: {job.get('verdict', '?')}\n"
        f"- Cobertura ATS: {covered}/{total} · Faltan: {', '.join(missing) or '-'}\n"
        f"{low}\n"
        "## Pasos\n\n"
        f"1. Abrí el link y subí `{pdf_name}`.\n"
        "2. Pegá el pitch de `pitch.md` (revisalo antes).\n"
        "3. Enviá y marcalo: "
        f"`python outbox.py --sent {job['link']}`\n"
    )


def pdf_filename(cv_html: str) -> str:
    """The base CV <title> ("Name - Role CV"): what the recruiter downloads."""
    title = BeautifulSoup(cv_html, "html.parser").title
    name = title.get_text(strip=True) if title else f"{PROFILE['name']} - CV"
    return f"{UNSAFE_FILENAME.sub('', name)}.pdf"


def build_kit(
    draft: dict,
    root: Path,
    cv_html: str,
    session: requests.Session,
    pdf: bool = True,
) -> Path:
    """The kit folder for one draft; an existing kit is reused as is."""
    job = draft["job"]
    folder = kit_dir(job, root)
    if (folder / META).exists():
        return folder
    result = tailor_cv(job_message(job), cv_html, session)
    folder.mkdir(parents=True, exist_ok=True)
    covered, total = len(result.covered), len(result.covered) + len(result.missing)
    pdf_name = pdf_filename(cv_html)
    (folder / "cv.html").write_text(result.html, encoding="utf-8")
    (folder / "cv_report.md").write_text(result.report, encoding="utf-8")
    (folder / "pitch.md").write_text(draft["pitch"], encoding="utf-8")
    (folder / "kit.md").write_text(
        _sheet(job, covered, total, result.missing, pdf_name), encoding="utf-8"
    )
    if pdf and not export_pdf(folder / "cv.html", folder / pdf_name):
        logger.warning("%s: sin PDF, imprimí cv.html a mano", folder.name)
    meta = {
        "link": job["link"],
        "empresa": job["empresa"],
        "titulo": job["titulo"],
        "publicado": job["publicado"],
        "cubiertas": covered,
        "total": total,
    }
    # written last: a kit that crashed halfway is rebuilt on the next run
    (folder / META).write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    return folder


def build_kits(
    drafts: list[dict],
    root: Path,
    cv_html: str,
    session: requests.Session,
    pdf: bool = True,
) -> list[Path]:
    """One kit per draft; a failed one is logged and skipped."""
    folders = []
    for draft in drafts:
        job = draft["job"]
        try:
            folders.append(build_kit(draft, root, cv_html, session, pdf))
        except (requests.RequestException, ValueError, TypeError) as error:
            logger.error("%s | %s: %s", job["empresa"], job["titulo"], error)
    return folders


def render_index(state: dict, root: Path) -> str:
    """INDEX.md: kits whose posting isn't sent yet, newest postings first."""
    sent = set(state["sent"])
    metas = [
        json.loads(path.read_text(encoding="utf-8")) for path in root.glob(f"*/{META}")
    ]
    pending = sorted(
        (
            m
            for m in metas
            if m["link"] not in sent
            # kits built before the OUTBOX rules got stricter (ats_radar)
            and (
                m["link"] not in state["drafts"]
                or outbox_worthy(state["drafts"][m["link"]]["job"])
            )
        ),
        key=lambda m: m["publicado"] or "0",
        reverse=True,
    )
    good = [m for m in pending if not _low(m["cubiertas"], m["total"])]
    low = [m for m in pending if _low(m["cubiertas"], m["total"])]
    return (
        "# Kits de postulación pendientes (más frescos primero)\n\n"
        f"## Para mandar\n\n{_table(good, root)}\n"
        f"## Cobertura baja (menos de {LOW_COVERAGE:.0%} de las keywords del ATS:"
        f" ¿vale la pena?)\n\n{_table(low, root)}"
    )


def _low(covered: int, total: int) -> bool:
    return bool(total) and covered / total < LOW_COVERAGE


def _table(metas: list[dict], root: Path) -> str:
    if not metas:
        return "-\n"
    rows = "".join(
        f"| {m['publicado'] or '?'} | {m['empresa']} | {m['titulo']} "
        f"| {m['cubiertas']}/{m['total']} | {kit_dir(m, root).name}/kit.md |\n"
        for m in metas
    )
    return (
        "| Publicado | Empresa | Rol | Cobertura ATS | Kit |\n|---|---|---|---|---|\n"
        + rows
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--top", type=int, default=TOP_N, help=f"kits (default {TOP_N})"
    )
    parser.add_argument("--max-age", type=int, default=MAX_AGE_DAYS, help="días")
    parser.add_argument("--cv", type=Path, default=CV_HTML, help="CV base en HTML")
    parser.add_argument("--no-pdf", action="store_true", help="sin PDF")
    parser.add_argument("--verbose", action="store_true", help="log INFO too")
    args = parser.parse_args()
    setup_logging(args.verbose)
    if not GROQ_API_KEY:
        sys.exit("GROQ_API_KEY missing in 02_automation/.env")
    if not args.cv.exists():
        sys.exit(f"no existe el CV base: {args.cv}")
    state = load_state(STATE)
    drafts = pick(state, date.today(), args.top, args.max_age, load_applied())
    cv_html = args.cv.read_text(encoding="utf-8")
    folders = build_kits(drafts, KITS_DIR, cv_html, requests.Session(), not args.no_pdf)
    KITS_DIR.mkdir(parents=True, exist_ok=True)
    index = KITS_DIR / "INDEX.md"
    index.write_text(render_index(state, KITS_DIR), encoding="utf-8")
    print(f"{len(folders)}/{len(drafts)} kits -> {KITS_DIR}\nÍndice: {index}")


if __name__ == "__main__":
    main()
