from unittest.mock import MagicMock

import pytest
import requests

import pitch
from pitch import (
    LANGUAGE_NOTE,
    PLACEHOLDER,
    draft,
    load_system_prompt,
    offer_language,
    system_prompt,
)

GIGA = (
    f"Perfil: Alex, Data & AI Engineer.\n\nLA OFERTA:\n{PLACEHOLDER}\n\nSalida: pitch."
)


def groq_session(*contents: str) -> MagicMock:
    session = MagicMock()
    session.post.side_effect = [
        MagicMock(ok=True, json=lambda c=c: {"choices": [{"message": {"content": c}}]})
        for c in contents
    ]
    return session


def test_system_prompt_is_the_giga_prompt_without_the_paste_placeholder():
    prompt = system_prompt(GIGA)

    assert PLACEHOLDER not in prompt
    assert prompt.startswith("Perfil: Alex, Data & AI Engineer.")
    assert "mensaje del usuario" in prompt


def test_system_prompt_rejects_the_unfilled_public_template():
    with pytest.raises(ValueError, match="giga_prompt_private"):
        system_prompt("Soy [TU_NOMBRE], [TU_ROL]\n" + PLACEHOLDER)


def test_load_system_prompt_reads_the_private_giga_prompt(tmp_path, monkeypatch):
    giga = tmp_path / "giga.txt"
    giga.write_text(GIGA, encoding="utf-8")
    monkeypatch.setattr(pitch, "GIGA_PROMPT", giga)

    assert load_system_prompt() == system_prompt(GIGA)


def test_draft_sends_the_giga_prompt_as_system_and_the_offer_as_user():
    session = groq_session("THE PITCH")

    assert draft("SYS", "the offer", session) == "THE PITCH"
    messages = session.post.call_args.kwargs["json"]["messages"]
    assert messages == [
        {"role": "system", "content": "SYS"},
        {"role": "user", "content": "the offer" + LANGUAGE_NOTE["en"]},
    ]


def test_draft_returns_none_and_logs_when_groq_fails(caplog):
    session = MagicMock()
    session.post.side_effect = requests.ConnectionError("down")

    assert draft("SYS", "offer", session) is None
    assert "down" in caplog.text


PROFILE = "Perfil: demo-monitor, más de 1,600 tests; search-jobs, más de 300 tests."


@pytest.mark.parametrize(
    "text",
    [
        "demo-monitor runs 1,600+ automated tests.",
        "demo-monitor runs 1 600+ tests and 1.6k+ checks, 24/7.",
        "más de 1.600 tests y más de 300 tests.",
        "1. Match: demo-monitor\n2. Pitch: K8s-ready, 300+ tests.\n1️⃣ Questions",
        "The offer asks for SLAs and I like that: SLA work is fun.",
    ],
)
def test_invented_claims_accepts_profile_and_offer_facts(text):
    assert pitch.invented_claims(text, f"{PROFILE}\nOffer: you own our SLAs.") == []


@pytest.mark.parametrize(
    ("text", "claim"),
    [
        ("It processes >10M events daily.", "10M"),
        ("Handles >10 k data events per minute.", "10 k"),
        ("I run massive data pipelines.", "massive"),
        ("Automated testing at scale.", "at scale"),
        ("A high-throughput backend.", "high-throughput"),
        ("Pruebas a gran escala.", "gran escala"),
        ("A senior engineer with 5 years of experience.", "senior"),
    ],
)
def test_invented_claims_flags_scale_and_metrics_the_profile_lacks(text, claim):
    assert claim in pitch.invented_claims(text, PROFILE)


def test_draft_retries_once_when_the_pitch_invents_a_metric():
    session = groq_session("It handles 10M events daily.", "It runs 1,600+ tests.")

    assert draft(PROFILE, "the offer", session) == "It runs 1,600+ tests."
    retry = session.post.call_args.kwargs["json"]["messages"][1]["content"]
    assert retry.startswith("the offer")
    assert "10M" in retry


def test_draft_flags_the_pitch_for_review_when_the_retry_still_invents(caplog):
    session = groq_session("A massive pipeline.", "Still a massive pipeline.")

    result = draft(PROFILE, "the offer", session)

    assert result.startswith("⚠️ REVISAR")
    assert "massive" in result.splitlines()[0]
    assert result.endswith("Still a massive pipeline.")
    assert "massive" in caplog.text


def test_draft_keeps_the_flagged_first_pitch_when_the_retry_fails():
    session = MagicMock()
    first = MagicMock(
        ok=True, json=lambda: {"choices": [{"message": {"content": "Massive."}}]}
    )
    session.post.side_effect = [first, requests.ConnectionError("down")]

    result = draft(PROFILE, "offer", session)

    assert result.startswith("⚠️ REVISAR")
    assert result.endswith("Massive.")


ES_OFFER = (
    "Empresa: Codeable\nRol: Analista de Datos\nUbicación: Peru\n\n"
    "Buscamos una persona con experiencia en el diseño de dashboards para el "
    "equipo de datos y que trabaje con SQL."
)
EN_OFFER = (
    "Empresa: Acme\nRol: Data Engineer\nUbicación: Remote\n\n"
    "We are looking for an engineer with experience in Python and SQL to join "
    "our data team and build the pipelines for our customers."
)


def test_offer_language_ignores_the_spanish_labels_of_job_message():
    assert offer_language(ES_OFFER) == "es"
    assert offer_language(EN_OFFER) == "en"


def test_draft_asks_for_the_pitch_in_the_language_of_the_offer():
    session = groq_session("EL PITCH")

    draft("SYS", ES_OFFER, session)

    user = session.post.call_args.kwargs["json"]["messages"][1]["content"]
    assert user == ES_OFFER + LANGUAGE_NOTE["es"]
    assert "español" in LANGUAGE_NOTE["es"]
