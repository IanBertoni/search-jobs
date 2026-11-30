"""Tailor the HTML CV to one job offer for ATS filters, without inventing anything.

Flow: Groq extracts the offer's ATS keywords -> Python splits them into covered
(literally in the CV, or through SYNONYMS) and missing -> Groq rewrites the
profile and bullets using only covered keywords -> check_rewrite() drops any
rewrite that adds a technology, figure or years the original didn't back ->
the base HTML keeps its one-column CSS, only the accepted texts change.
Output: 03_tracking/cv_tailored/<empresa>_<rol>.html + .pdf + _report.md
(missing keywords and discarded rewrites go to the report, never to the CV).
Usage (from 02_automation/): python cv_tailor.py --outbox URL [--cv PATH] [--no-pdf]
                             python cv_tailor.py --file oferta.txt
                             python cv_tailor.py < oferta.txt   (pasted text)
"""

import argparse
import json
import logging
import re
import shutil
import subprocess
import sys
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

import requests
from bs4 import BeautifulSoup, Tag

from cold_outreach import groq_chat
from config import GROQ_API_KEY, TRACKING_DIR, setup_logging
from outbox import STATE as OUTBOX_STATE
from outbox import job_message
from tailoring_engine import CV_HTML, slug

OUT_DIR = TRACKING_DIR / "cv_tailored"
OFFER_CHARS = 8000  # a long JD, without paying tokens for the benefits section
MAX_KEYWORDS = 25
# a rewrite may grow a little (a keyword or two), never turn into keyword stuffing
MAX_GROWTH = 1.5
GROWTH_SLACK = 40  # chars: short skill lines like "FastAPI, PostgreSQL"
PDF_TIMEOUT_S = 60
logger = logging.getLogger(__name__)

# ATS term (lowercase) -> CV terms that honestly back it. Editable: add a pair
# only when the CV term really is that thing ("Python APIs" -> FastAPI is fine,
# "Kubernetes" -> Docker is not).
SYNONYMS: dict[str, tuple[str, ...]] = {
    "python apis": ("FastAPI", "Flask"),
    "python api": ("FastAPI", "Flask"),
    "rest apis": ("FastAPI", "Flask"),
    "rest api": ("FastAPI", "Flask"),
    "restful apis": ("FastAPI", "Flask"),
    "api development": ("FastAPI", "Flask"),
    "backend development": ("FastAPI", "Flask"),
    "vector databases": ("ChromaDB",),
    "vector database": ("ChromaDB",),
    "vector db": ("ChromaDB",),
    "vector store": ("ChromaDB",),
    "vector search": ("ChromaDB",),
    "embeddings": ("ChromaDB",),
    "large language models": ("LLMs", "LLM"),
    "llm": ("LLMs",),
    "generative ai": ("LLMs", "RAG"),
    "genai": ("LLMs", "RAG"),
    "retrieval-augmented generation": ("RAG",),
    "retrieval augmented generation": ("RAG",),
    "relational databases": ("PostgreSQL", "SQLite"),
    "relational database": ("PostgreSQL", "SQLite"),
    "rdbms": ("PostgreSQL", "SQLite"),
    "postgres": ("PostgreSQL",),
    "etl": ("data pipelines", "data pipeline"),
    "etl pipelines": ("data pipelines",),
    "data pipeline": ("data pipelines",),
    "data quality": ("data validation", "data integrity"),
    "automated testing": ("pytest",),
    "test automation": ("pytest",),
    "unit testing": ("pytest",),
    "unit tests": ("pytest",),
    "data analysis": ("pandas",),
    "web scraping": ("robots.txt",),
    "git": ("GitHub",),
    "prompt design": ("prompt engineering",),
    "geospatial": ("GIS",),
}

# technologies the rewrite may never add on its own, asked for by the offer or not
TECH_TERMS = (
    "Python",
    "SQL",
    "Java",
    "JavaScript",
    "TypeScript",
    "Go",
    "Golang",
    "Rust",
    "Scala",
    "C++",
    "C#",
    "Ruby",
    "PHP",
    "R",
    "Node.js",
    "React",
    "Django",
    "Flask",
    "FastAPI",
    "Spring",
    "Docker",
    "Kubernetes",
    "Terraform",
    "AWS",
    "GCP",
    "Azure",
    "Spark",
    "PySpark",
    "Airflow",
    "dbt",
    "Kafka",
    "Snowflake",
    "Databricks",
    "BigQuery",
    "Redshift",
    "Hadoop",
    "MongoDB",
    "Redis",
    "Elasticsearch",
    "PostgreSQL",
    "MySQL",
    "SQLite",
    "ChromaDB",
    "Pinecone",
    "Weaviate",
    "LangChain",
    "LlamaIndex",
    "PyTorch",
    "TensorFlow",
    "scikit-learn",
    "MLflow",
    "Hugging Face",
    "OpenAI",
    "GraphQL",
    "CI/CD",
    "Jenkins",
    "Linux",
    "pandas",
    "NumPy",
    "pytest",
    "Tableau",
    "Power BI",
)

YEARS = re.compile(r"\b(?:years?|años)\b", re.IGNORECASE)
NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
# gpt-oss writes non-breaking hyphens (U+2011) and narrow spaces (U+202F): an
# ATS matching "production-ready" would miss them
UNICODE_PUNCT = str.maketrans(
    {"\u2010": "-", "\u2011": "-", "\u00a0": " ", "\u202f": " "}
)

EXTRACT_PROMPT = f"""You are an ATS (Applicant Tracking System) keyword analyst.
From the job offer, extract the exact keywords an ATS will scan the CV for:
technologies, languages, frameworks, databases, cloud services, tools and
methodologies, written exactly as the offer writes them. Only skill names a
recruiter would search for (e.g. "Python", "PostgreSQL", "vector search",
"LLM evaluation", "CI/CD"). Skip soft skills, the company's own product or
component names, internal jargon and generic nouns ("experience", "team",
"database", "storage", "compiler"). In English if the offer is not. At most
{MAX_KEYWORDS} keywords, most important first.
Answer ONLY a JSON object: {{"empresa": "<company or empty>",
"rol": "<job title or empty>", "keywords": ["...", "..."]}}"""

REWRITE_PROMPT = """You tailor a CV for an ATS without inventing anything.
You get CV segments (id -> text) and the offer keywords the CV covers, each with
the CV term that backs it (keyword -> evidence).
Rewrite segments so the exact offer keywords appear naturally, e.g. "Built the
API with FastAPI" -> "Built Python APIs with FastAPI" for keyword
"Python APIs" backed by "FastAPI".
Hard rules:
- Add a keyword to a bullet ONLY if that bullet already mentions its evidence.
  The profile (first segment) may use any covered keyword.
- Never add technologies, tools, figures, years, seniority or results that are
  not already in that segment. Keep every figure exactly as written.
- Keep each segment about the same length; English; no keyword lists.
- Only return segments you actually changed.
Answer ONLY a JSON object: {"rewrites": {"<id>": "<new text>"}}"""


@dataclass(frozen=True)
class TailoredCV:
    empresa: str
    rol: str
    html: str
    report: str
    covered: dict[str, str] = field(default_factory=dict)
    missing: list[str] = field(default_factory=list)
    accepted: dict[str, str] = field(default_factory=dict)
    rejected: dict[str, tuple[str, str]] = field(default_factory=dict)


# ----- keywords -----


def _term_pattern(term: str) -> str:
    # whole terms: "SQL" not in "PostgreSQL", "C" not in "C++", "Java" not in
    # "JavaScript"; an optional plural so "API" backs "APIs", and an acronym
    # plural backed by its singular ("LLMs" by "LLM", but "pandas" not by "panda")
    stem = term[:-1] if re.search(r"[A-Z]s$", term) else term
    return rf"(?<![\w+#./]){re.escape(stem)}(?:e?s)?(?![\w+#]|\.\w)"


def mentions(term: str, text: str) -> bool:
    return re.search(_term_pattern(term), text, re.IGNORECASE) is not None


def classify_keywords(
    keywords: Iterable[str], cv_text: str
) -> tuple[dict[str, str], list[str]]:
    """Split keywords into covered (keyword -> CV evidence) and missing."""
    covered: dict[str, str] = {}
    missing: list[str] = []
    seen: set[str] = set()
    for raw in keywords:
        keyword = raw.strip()
        if not keyword or keyword.lower() in seen:
            continue
        seen.add(keyword.lower())
        candidates = (keyword, *SYNONYMS.get(keyword.lower(), ()))
        evidence = next((c for c in candidates if mentions(c, cv_text)), None)
        if evidence:
            covered[keyword] = evidence
        else:
            missing.append(keyword)
    return covered, missing


# ----- the guardrail: decided in Python, never trusted to the model -----


def _numbers(text: str) -> set[str]:
    # "1,200" and "1.200" are the same figure
    return {re.sub(r"[.,]", "", n) for n in NUMBER.findall(text)}


def check_rewrite(
    original: str,
    rewritten: str,
    evidence: str,
    covered: dict[str, str],
    offer_keywords: Iterable[str],
) -> str | None:
    """Why ``rewritten`` claims more than ``original`` backs, or None if clean.

    ``evidence`` is the text the new keywords must be backed by: the bullet
    itself, or the whole CV for the profile.
    """
    if len(rewritten) > len(original) * MAX_GROWTH + GROWTH_SLACK:
        return "demasiado largo (keyword stuffing)"
    if YEARS.search(rewritten) and not YEARS.search(original):
        return "menciona años de experiencia"
    invented = _numbers(rewritten) - _numbers(original)
    if invented:
        return f"cifras que no estaban: {', '.join(sorted(invented))}"
    remaining = rewritten
    for keyword, backing in covered.items():
        if not mentions(keyword, rewritten):
            continue
        if not mentions(keyword, original) and not mentions(backing, evidence):
            return f"agrega '{keyword}' sin respaldo en este texto"
        # "Python APIs" is clean: its "Python" must not trip the scan below
        remaining = re.sub(_term_pattern(keyword), " ", remaining, flags=re.IGNORECASE)
    covered_lower = {k.lower() for k in covered}
    for term in (*offer_keywords, *TECH_TERMS):
        if term.lower() in covered_lower or not mentions(term, remaining):
            continue
        if not mentions(term, original) and not mentions(term, evidence):
            return f"agrega '{term}', que no está en el CV"
    return None


# ----- the HTML: only profile and bullet texts change -----


def _targets(soup: BeautifulSoup) -> list[Tag]:
    return [*soup.select("p.profile"), *soup.select("main li")]


def _label(tag: Tag) -> Tag | None:
    # "<li><strong>QA &amp; Testing:</strong> text": the label is kept as is
    first = next((c for c in tag.contents if str(c).strip()), None)
    return first if isinstance(first, Tag) and first.name == "strong" else None


def _body(tag: Tag) -> str:
    label = _label(tag)
    parts = [c.get_text() if isinstance(c, Tag) else str(c) for c in tag.contents]
    if label is not None:
        parts = parts[tag.contents.index(label) + 1 :]
    return " ".join("".join(parts).split())


def extract_segments(html: str) -> dict[str, str]:
    """Profile and bullet texts by id ("s0", "s1"...), labels excluded."""
    soup = BeautifulSoup(html, "html.parser")
    return {f"s{i}": _body(tag) for i, tag in enumerate(_targets(soup))}


def _profile_ids(html: str) -> set[str]:
    soup = BeautifulSoup(html, "html.parser")
    return {
        f"s{i}"
        for i, tag in enumerate(_targets(soup))
        if "profile" in (tag.get("class") or [])
    }


def apply_rewrites(html: str, rewrites: dict[str, str]) -> str:
    """The base HTML with those segment texts replaced; unknown ids ignored."""
    soup = BeautifulSoup(html, "html.parser")
    for i, tag in enumerate(_targets(soup)):
        text = rewrites.get(f"s{i}")
        if text is None:
            continue
        label = _label(tag)
        tag.clear()
        if label is not None:
            tag.append(label)
            text = f" {text}"
        tag.append(text)  # a plain string: bs4 escapes it on output
    return str(soup)


def _cv_text(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    for style in soup.find_all("style"):
        style.decompose()
    return " ".join(soup.get_text(" ").split())


# ----- Groq -----


def _ask_json(system: str, user: str, session: requests.Session) -> dict:
    """One Groq call answered with a JSON object (```json fences tolerated)."""
    content = groq_chat(system, user, session)
    match = re.search(r"\{.*\}", content, re.DOTALL)
    if not match:
        raise ValueError(f"Groq no devolvió JSON: {content[:200]}")
    data = json.loads(match.group())
    if not isinstance(data, dict):
        raise TypeError("Groq devolvió JSON que no es un objeto")
    return data


def _extract(offer: str, session: requests.Session) -> dict:
    data = _ask_json(EXTRACT_PROMPT, offer[:OFFER_CHARS], session)
    keywords = data.get("keywords")
    if not isinstance(keywords, list):
        raise TypeError("la extracción no trae 'keywords'")
    return {
        "empresa": str(data.get("empresa") or ""),
        "rol": str(data.get("rol") or ""),
        "keywords": [str(k) for k in keywords[:MAX_KEYWORDS]],
    }


def _rewrite(
    segments: dict[str, str], covered: dict[str, str], session: requests.Session
) -> dict[str, str]:
    # only covered keywords reach this prompt: missing ones can't leak in
    user = json.dumps(
        {"covered_keywords": covered, "segments": segments}, ensure_ascii=False
    )
    rewrites = _ask_json(REWRITE_PROMPT, user, session).get("rewrites")
    if not isinstance(rewrites, dict):
        raise TypeError("la reescritura no trae 'rewrites'")
    return {str(k): v for k, v in rewrites.items() if isinstance(v, str)}


# ----- the pipeline -----


def _screen(
    proposals: dict[str, str],
    segments: dict[str, str],
    profile_ids: set[str],
    cv_text: str,
    covered: dict[str, str],
    keywords: list[str],
) -> tuple[dict[str, str], dict[str, tuple[str, str]]]:
    accepted: dict[str, str] = {}
    rejected: dict[str, tuple[str, str]] = {}
    for sid, text in proposals.items():
        original = segments.get(sid)
        text = " ".join(text.translate(UNICODE_PUNCT).split())
        if original is None or text == original:
            continue
        evidence = cv_text if sid in profile_ids else original
        reason = check_rewrite(original, text, evidence, covered, keywords)
        if reason:
            logger.warning("%s descartado: %s", sid, reason)
            rejected[sid] = (text, reason)
        elif _adds_keyword(original, text, covered):
            accepted[sid] = text
        else:
            logger.info("%s sin keywords nuevas: queda el original", sid)
    return accepted, rejected


def _adds_keyword(original: str, rewritten: str, covered: dict[str, str]) -> bool:
    # a rewrite that adds no keyword ("LLM" -> "LLMs") only drifts from the original
    return any(
        mentions(keyword, rewritten) and not mentions(keyword, original)
        for keyword in covered
    )


def tailor_cv(offer: str, cv_html: str, session: requests.Session) -> TailoredCV:
    """Two Groq calls (keywords, rewrites); every rewrite goes through the guardrail."""
    extraction = _extract(offer, session)
    cv_text = _cv_text(cv_html)
    covered, missing = classify_keywords(extraction["keywords"], cv_text)
    segments = extract_segments(cv_html)
    proposals = _rewrite(segments, covered, session) if covered else {}
    accepted, rejected = _screen(
        proposals,
        segments,
        _profile_ids(cv_html),
        cv_text,
        covered,
        extraction["keywords"],
    )
    draft = TailoredCV(
        empresa=extraction["empresa"],
        rol=extraction["rol"],
        html=apply_rewrites(cv_html, accepted),
        report="",
        covered=covered,
        missing=missing,
        accepted=accepted,
        rejected=rejected,
    )
    return TailoredCV(**{**draft.__dict__, "report": render_report(draft, segments)})


def render_report(result: TailoredCV, segments: dict[str, str]) -> str:
    total = len(result.covered) + len(result.missing)
    covered = "\n".join(f"- {k} ← {v}" for k, v in result.covered.items())
    missing = "\n".join(f"- {k}" for k in result.missing)
    changes = "\n".join(
        f"- **{sid}**\n  - antes: {segments[sid]}\n  - ahora: {text}"
        for sid, text in result.accepted.items()
    )
    dropped = "\n".join(
        f"- **{sid}** ({reason})\n  - propuesta: {text}"
        for sid, (text, reason) in result.rejected.items()
    )
    return (
        f"# CV adaptado — {result.rol or '?'} @ {result.empresa or '?'}\n\n"
        f"Cobertura ATS: {len(result.covered)}/{total} keywords\n\n"
        f"## Cubiertas (keyword ← evidencia en el CV)\n\n{covered or '-'}\n\n"
        "## Faltantes (no van al CV; si las tenés de verdad, sumalas al CV base)"
        f"\n\n{missing or '-'}\n\n"
        f"## Cambios aplicados\n\n{changes or '-'}\n\n"
        f"## Descartados por el guardrail\n\n{dropped or '-'}\n"
    )


# ----- inputs and outputs -----


def load_outbox_offer(state_path: Path, link: str) -> str:
    """The offer text of an OUTBOX draft; KeyError if the link isn't there."""
    state = json.loads(state_path.read_text(encoding="utf-8"))
    return job_message(state["drafts"][link]["job"])


def write_outputs(result: TailoredCV, out_dir: Path) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    name = f"{slug(result.empresa or 'oferta')}_{slug(result.rol or 'cv')}"
    html_path = out_dir / f"{name}.html"
    report_path = out_dir / f"{name}_report.md"
    html_path.write_text(result.html, encoding="utf-8")
    report_path.write_text(result.report, encoding="utf-8")
    return html_path, report_path


BROWSER_PATHS = (
    Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
    Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
    Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
    Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
)


def find_browser() -> str | None:
    for name in ("chrome", "google-chrome", "chromium", "msedge"):
        if found := shutil.which(name):
            return found
    return next((str(p) for p in BROWSER_PATHS if p.exists()), None)


def export_pdf(html_path: Path, pdf_path: Path, browser: str | None = None) -> bool:
    """Print the HTML to PDF with headless Chrome/Edge (the CSS sets A4)."""
    browser = browser or find_browser()
    if not browser:
        logger.warning("sin Chrome/Edge: abrí el HTML y usá Imprimir -> PDF")
        return False
    command = [
        browser,
        "--headless=new",
        "--disable-gpu",
        "--no-pdf-header-footer",
        f"--print-to-pdf={pdf_path}",
        html_path.resolve().as_uri(),
    ]
    try:
        done = subprocess.run(
            command, capture_output=True, timeout=PDF_TIMEOUT_S, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        logger.error("PDF falló: %s", error)
        return False
    return done.returncode == 0


def _read_offer(args: argparse.Namespace) -> str:
    if args.outbox:
        try:
            return load_outbox_offer(OUTBOX_STATE, args.outbox)
        except (OSError, KeyError, ValueError):
            sys.exit(f"no está en el OUTBOX: {args.outbox}")
    if args.file:
        return args.file.read_text(encoding="utf-8")
    return sys.stdin.read()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--outbox", metavar="URL", help="link de una oferta del OUTBOX")
    source.add_argument("--file", type=Path, help="archivo con la oferta pegada")
    parser.add_argument("--cv", type=Path, default=CV_HTML, help="CV base en HTML")
    parser.add_argument("--out-dir", type=Path, default=OUT_DIR)
    parser.add_argument("--no-pdf", action="store_true", help="solo HTML + reporte")
    parser.add_argument("--verbose", action="store_true", help="log INFO too")
    args = parser.parse_args()
    setup_logging(args.verbose)
    if not GROQ_API_KEY:
        sys.exit("GROQ_API_KEY missing in 02_automation/.env")
    if not args.cv.exists():
        sys.exit(f"no existe el CV base: {args.cv}")
    offer = _read_offer(args)
    if not offer.strip():
        sys.exit("oferta vacía: usá --outbox, --file o pegala por stdin")
    try:
        result = tailor_cv(
            offer, args.cv.read_text(encoding="utf-8"), requests.Session()
        )
    except (requests.RequestException, ValueError, TypeError) as error:
        sys.exit(f"Groq falló: {error}")
    html_path, report_path = write_outputs(result, args.out_dir)
    total = len(result.covered) + len(result.missing)
    print(
        f"Cobertura ATS: {len(result.covered)}/{total} | faltan: {', '.join(result.missing) or '-'}"
    )
    print(f"HTML: {html_path}\nReporte: {report_path}")
    if not args.no_pdf:
        pdf_path = html_path.with_suffix(".pdf")
        if export_pdf(html_path, pdf_path):
            print(f"PDF: {pdf_path}")


if __name__ == "__main__":
    main()
