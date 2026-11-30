"""Giga prompt as Groq system prompt: one pitch per offer, shared by every flow.

01_assets/pitch/giga_prompt_private.txt is used verbatim (no fixed stack forced
into the pitch, see commit 7c5334f); only the paste placeholder moves out, since
the offer goes in the user message. Drafts only: sending stays manual (CLAUDE.md).
"""

import logging
import re
from pathlib import Path

import requests

from cold_outreach import groq_chat
from scrapers.getonboard_scraper import whole_words

GIGA_PROMPT = (
    Path(__file__).resolve().parents[1] / "01_assets/pitch/giga_prompt_private.txt"
)
PLACEHOLDER = "[PEGAR AQUÍ LA DESCRIPCIÓN DE LA OFERTA]"
TEMPLATE_MARK = "[TU_NOMBRE]"  # still in the file: the public template, not filled
OFFER_CHARS = 4000  # the post or posting sent to Groq

# Regla 5 of the giga prompt, checked in code: Groq still invents scale and
# metrics (">10M events daily", "massive pipelines"). A claim passes only if
# the profile (system prompt) or the offer says it too.
HYPE = whole_words(
    [
        "massive",
        "at scale",
        "gran escala",
        "high-throughput",
        "high throughput",
        "low-latency",
        "zero-downtime",
        "mission-critical",
        "millions",
        "billions",
        "thousands",
        "petabytes",
        "terabytes",
        "slo",
        "slos",
        "sla",
        "slas",
        "on-call",
        "senior",
    ]
)
# "1,600", "1.600", "1 600" (Groq's thin space), "1.6k", "10M"; not "K8s"
NUMBER = re.compile(
    r"(?<![\w.,])(\d{1,3}(?:[.,   ]\d{3})+|\d+)"
    r"(?:[.,](\d+))?(?:\s?([kKmM])(?![a-zA-Z]))?"
)
SCALE = {"k": 1_000, "m": 1_000_000}
# list markers ("1.", "1️⃣") and "24/7" are not claims
NOT_A_CLAIM = re.compile(r"^\s*(?:\d+[.)]|\d️?⃣)|24\s*/\s*7", re.MULTILINE)
NON_DIGIT = re.compile(r"\D")
RETRY_NOTE = (
    "\n\nREGLA 5: tu respuesta anterior incluyó datos que no están en mi "
    "perfil ni en la oferta: {}. Reescribila sin ellos."
)
REVIEW_FLAG = "⚠️ REVISAR (posible dato inventado: {})"
# the giga prompt says "inglés o español, según el idioma de la oferta", but
# job_message's Spanish labels ("Empresa:", "Ubicación:") pull Groq to Spanish:
# Python counts common words and names the language explicitly
SPANISH_WORDS = whole_words(
    ["el", "la", "los", "las", "de", "del", "que", "y", "en", "con", "para"]
    + ["una", "por", "es", "se", "nuestro", "equipo", "experiencia", "buscamos"]
)
ENGLISH_WORDS = whole_words(
    ["the", "and", "of", "to", "with", "for", "you", "we", "our", "is", "are"]
    + ["in", "will", "your", "an", "team", "experience", "looking"]
)
LANGUAGE_NOTE = {
    "es": "\n\n(Idioma de la oferta: español. Escribí el pitch en español.)",
    "en": "\n\n(Idioma de la oferta: inglés. Escribí el pitch en inglés.)",
}

logger = logging.getLogger(__name__)


def offer_language(offer: str) -> str:
    """ "es" or "en": whichever language's common words the offer uses more."""
    spanish = len(SPANISH_WORDS.findall(offer))
    return "es" if spanish > len(ENGLISH_WORDS.findall(offer)) else "en"


def system_prompt(giga: str) -> str:
    """The giga prompt, with the offer moved to the user message."""
    if TEMPLATE_MARK in giga:
        raise ValueError("fill 01_assets/pitch/giga_prompt_private.txt first")
    return giga.replace(
        PLACEHOLDER, "(La descripción de la oferta viene en el mensaje del usuario.)"
    ).strip()


def load_system_prompt() -> str:
    """OSError if the private giga prompt is missing, ValueError if unfilled."""
    return system_prompt(GIGA_PROMPT.read_text(encoding="utf-8"))


def _numbers(text: str) -> dict[float, str]:
    """{value: as written} for every figure that could be a claim."""
    found = {}
    for match in NUMBER.finditer(NOT_A_CLAIM.sub(" ", text)):
        whole, decimals, unit = match.groups()
        value = float(f"{NON_DIGIT.sub('', whole)}.{decimals or 0}")
        found[value * SCALE.get((unit or "").lower(), 1)] = match.group(0)
    return found


def invented_claims(pitch: str, allowed: str) -> list[str]:
    """Hype words and figures in the pitch that ``allowed`` never mentions."""

    def key(word: str) -> str:  # "SLA" in the pitch, "SLAs" in the offer
        return word.lower().rstrip("s")

    allowed_hype = {key(w) for w in HYPE.findall(allowed)}
    hype = [w for w in HYPE.findall(pitch) if key(w) not in allowed_hype]
    allowed_numbers = _numbers(allowed)
    figures = [n for v, n in _numbers(pitch).items() if v not in allowed_numbers]
    return list(dict.fromkeys(hype + figures))


def _ask(system: str, offer: str, session: requests.Session) -> str | None:
    try:
        return groq_chat(system, offer, session)
    except (requests.RequestException, KeyError, TypeError, ValueError) as error:
        logger.error("groq pitch failed: %s", error)
        return None


def draft(system: str, offer: str, session: requests.Session) -> str | None:
    """One Groq pitch; None (logged) if the call fails, so the caller moves on.

    A pitch with invented claims gets one retry; if those claims stay, it is
    returned flagged for review instead of dropped (sending is manual anyway).
    """
    message = offer + LANGUAGE_NOTE[offer_language(offer)]
    pitch = _ask(system, message, session)
    if pitch is None:
        return None
    allowed = f"{system}\n{offer}"
    invented = invented_claims(pitch, allowed)
    if not invented:
        return pitch
    retry = _ask(system, message + RETRY_NOTE.format(", ".join(invented)), session)
    if retry is not None:
        pitch, invented = retry, invented_claims(retry, allowed)
    if not invented:
        return pitch
    logger.warning("pitch con datos inventados: %s", ", ".join(invented))
    return f"{REVIEW_FLAG.format(', '.join(invented))}\n\n{pitch}"
