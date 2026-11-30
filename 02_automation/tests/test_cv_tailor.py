import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from cv_tailor import (
    apply_rewrites,
    check_rewrite,
    classify_keywords,
    export_pdf,
    extract_segments,
    load_outbox_offer,
    mentions,
    tailor_cv,
    write_outputs,
)

FIXTURES = Path(__file__).parent / "fixtures"
CV_HTML = (FIXTURES / "base_cv_tailor.html").read_text(encoding="utf-8")
CV_TEXT = (
    "Data Engineer with Python and SQL. Built a RAG pipeline. "
    "Built the API with FastAPI and vector storage with ChromaDB."
)
OFFER = "Data Engineer. We need Python APIs, Kubernetes, vector databases and SQL."


def groq_session(*replies: str):
    """A session whose successive Groq calls answer ``replies`` in order."""
    responses = []
    for content in replies:
        response = MagicMock(status_code=200, ok=True)
        response.json.return_value = {"choices": [{"message": {"content": content}}]}
        responses.append(response)
    session = MagicMock()
    session.post.side_effect = responses
    return session


# ----- mentions / classify_keywords -----


@pytest.mark.parametrize(
    ("term", "text", "expected"),
    [
        ("python", "Built with Python.", True),
        ("Java", "JavaScript only", False),
        ("C", "C++ and Rust", False),
        ("C", "Python, SQL, C", True),
        ("Node.js", "APIs in Node.js.", True),
        ("CI/CD", "set up CI/CD pipelines", True),
        ("SQL", "PostgreSQL", False),
        ("LLMs", "LLM evaluation", True),
        ("APIs", "Built the API", True),
        ("pandas", "panda", False),
    ],
)
def test_mentions_matches_whole_terms_only(term, text, expected):
    assert mentions(term, text) is expected


def test_classify_splits_covered_and_missing_using_synonyms():
    covered, missing = classify_keywords(
        ["Python", "Python APIs", "vector databases", "Kubernetes", "sql"], CV_TEXT
    )

    assert covered == {
        "Python": "Python",
        "Python APIs": "FastAPI",
        "vector databases": "ChromaDB",
        "sql": "sql",
    }
    assert missing == ["Kubernetes"]


def test_classify_drops_duplicates_and_blanks():
    covered, missing = classify_keywords(["Python", "python", " ", "Go", "go"], CV_TEXT)

    assert list(covered) == ["Python"]
    assert missing == ["Go"]


# ----- extract_segments / apply_rewrites -----


def test_extract_segments_reads_profile_and_bullets_without_labels():
    segments = extract_segments(CV_HTML)

    assert segments == {
        "s0": "Data Engineer with Python and SQL. Built a RAG pipeline and over 300 automated tests.",
        "s1": "FastAPI, PostgreSQL",
        "s2": "pytest, data validation",
        "s3": "Built the API with FastAPI and vector storage with ChromaDB.",
        "s4": "Wrote 300 automated tests with pytest.",
    }


def test_apply_rewrites_keeps_labels_styles_and_escapes_text():
    html = apply_rewrites(
        CV_HTML, {"s1": "FastAPI (REST APIs) & PostgreSQL", "s9": "ignored"}
    )

    assert "<strong>Backend:</strong> FastAPI (REST APIs) &amp; PostgreSQL</li>" in html
    assert "body { font-family: Arial, sans-serif; }" in html
    assert "ignored" not in html
    assert extract_segments(html)["s4"] == "Wrote 300 automated tests with pytest."


# ----- check_rewrite: the golden rule lives here, not in the prompt -----

BULLET = "Built the API with FastAPI and vector storage with ChromaDB."
COVERED = {"Python APIs": "FastAPI", "vector databases": "ChromaDB", "SQL": "SQL"}
OFFER_KEYWORDS = ["Python APIs", "vector databases", "SQL", "Kubernetes"]


def check(rewritten: str, original: str = BULLET, evidence: str = BULLET):
    return check_rewrite(original, rewritten, evidence, COVERED, OFFER_KEYWORDS)


def test_rewrite_naming_a_covered_keyword_backed_by_the_bullet_is_accepted():
    rewritten = "Built Python APIs with FastAPI and vector databases with ChromaDB."

    assert check(rewritten) is None


def test_rewrite_with_a_missing_keyword_is_rejected():
    reason = check("Built the API with FastAPI on Kubernetes, with ChromaDB.")

    assert "Kubernetes" in reason


def test_rewrite_with_a_tech_term_the_offer_never_asked_for_is_rejected():
    reason = check("Built the API with FastAPI and Docker, with ChromaDB.")

    assert "Docker" in reason


def test_covered_keyword_without_evidence_in_this_bullet_is_rejected():
    # SQL is in the CV, but not in this bullet: it can't be moved here
    reason = check("Built the API with FastAPI and SQL, with ChromaDB.")

    assert "SQL" in reason


def test_profile_may_use_evidence_from_the_whole_cv():
    profile = "Data Engineer with Python."

    assert check("Data Engineer building Python APIs.", profile, CV_TEXT) is None


@pytest.mark.parametrize(
    "rewritten",
    [
        "Built the API with FastAPI serving 10,000 users, with ChromaDB.",
        "Five years building the API with FastAPI and ChromaDB.",
    ],
)
def test_rewrite_with_new_figures_or_years_is_rejected(rewritten):
    assert check(rewritten) is not None


def test_rewrite_much_longer_than_the_original_is_rejected():
    stuffed = BULLET + " FastAPI ChromaDB" * 20

    assert "largo" in check(stuffed)


def test_figures_from_the_original_bullet_are_kept():
    original = "Wrote 1,200 automated tests with pytest."

    assert check("Wrote 1.200 automated tests (pytest).", original, original) is None


# ----- tailor_cv: two Groq calls + guardrail -----


def test_tailor_cv_applies_clean_rewrites_and_reports_the_rest():
    extraction = json.dumps(
        {
            "empresa": "Acme",
            "rol": "Data Engineer",
            "keywords": ["Python APIs", "Kubernetes", "vector databases"],
        }
    )
    rewrites = json.dumps(
        {
            "rewrites": {
                "s3": "Built Python APIs with FastAPI and vector databases with ChromaDB.",
                "s4": "Wrote 300 automated tests with pytest on Kubernetes.",
            }
        }
    )
    session = groq_session(f"```json\n{extraction}\n```", rewrites)

    result = tailor_cv(OFFER, CV_HTML, session)

    assert "Built Python APIs with FastAPI" in result.html
    assert "Kubernetes" not in result.html
    assert "Wrote 300 automated tests with pytest.</li>" in result.html
    assert result.empresa == "Acme"
    assert result.missing == ["Kubernetes"]
    assert list(result.rejected) == ["s4"]
    assert "Kubernetes" in result.report
    assert "s4" in result.report
    # the rewrite prompt only ever sees covered keywords
    rewrite_prompt = session.post.call_args_list[1].kwargs["json"]["messages"]
    assert "Kubernetes" not in json.dumps(rewrite_prompt)


def test_tailor_cv_normalizes_unicode_hyphens_and_spaces():
    # gpt-oss writes "production‑ready" with U+2011: an ATS wouldn't match it
    extraction = json.dumps({"keywords": ["Python APIs"]})
    rewrites = json.dumps(
        {
            "rewrites": {
                "s3": "Built Python APIs with FastAPI and vector‑storage with ChromaDB."
            }
        }
    )

    result = tailor_cv(OFFER, CV_HTML, groq_session(extraction, rewrites))

    assert result.accepted == {
        "s3": "Built Python APIs with FastAPI and vector-storage with ChromaDB."
    }


def test_rewrite_that_adds_no_new_keyword_is_ignored():
    # "LLM" -> "LLMs" or a reworded bullet: no ATS gain, only drift from the original
    extraction = json.dumps({"keywords": ["pytest", "Python APIs"]})
    rewrites = json.dumps(
        {"rewrites": {"s4": "Wrote 300 automated tests using pytest."}}
    )

    result = tailor_cv(OFFER, CV_HTML, groq_session(extraction, rewrites))

    assert result.accepted == {}
    assert result.rejected == {}


def test_tailor_cv_without_covered_keywords_skips_the_rewrite_call():
    extraction = json.dumps({"keywords": ["Kubernetes", "Terraform"]})
    session = groq_session(extraction)

    result = tailor_cv(OFFER, CV_HTML, session)

    assert session.post.call_count == 1
    assert extract_segments(result.html) == extract_segments(CV_HTML)
    assert result.missing == ["Kubernetes", "Terraform"]


def test_tailor_cv_with_a_reply_missing_keywords_raises_type_error():
    with pytest.raises(TypeError):
        tailor_cv(OFFER, CV_HTML, groq_session(json.dumps({"foo": 1})))


# ----- inputs and outputs -----


def test_load_outbox_offer_reads_the_draft_job(tmp_path):
    state = tmp_path / "state.json"
    job = {
        "empresa": "Acme",
        "titulo": "Data Eng",
        "ubicacion": "Remote",
        "texto": "Python",
    }
    state.write_text(
        json.dumps({"drafts": {"https://x/1": {"job": job}}}), encoding="utf-8"
    )

    offer = load_outbox_offer(state, "https://x/1")

    assert "Empresa: Acme" in offer
    assert offer.endswith("Python")


def test_load_outbox_offer_with_unknown_link_raises_key_error(tmp_path):
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"drafts": {}}), encoding="utf-8")

    with pytest.raises(KeyError):
        load_outbox_offer(state, "https://x/404")


def test_write_outputs_names_files_by_company_and_role(tmp_path):
    result = tailor_cv(
        OFFER,
        CV_HTML,
        groq_session(
            json.dumps({"empresa": "Ácme Inc", "rol": "Data Eng", "keywords": []})
        ),
    )

    html_path, report_path = write_outputs(result, tmp_path)

    assert html_path.name == "acme-inc_data-eng.html"
    assert report_path.name == "acme-inc_data-eng_report.md"
    assert html_path.read_text(encoding="utf-8") == result.html


def test_export_pdf_prints_with_the_headless_browser(tmp_path, monkeypatch):
    run = MagicMock(return_value=MagicMock(returncode=0))
    monkeypatch.setattr("cv_tailor.subprocess.run", run)
    html_path = tmp_path / "cv.html"
    html_path.write_text("<p>x</p>", encoding="utf-8")
    pdf_path = tmp_path / "cv.pdf"

    assert export_pdf(html_path, pdf_path, browser="chrome.exe") is True

    args = run.call_args.args[0]
    assert args[0] == "chrome.exe"
    assert f"--print-to-pdf={pdf_path}" in args
    assert args[-1] == html_path.resolve().as_uri()


def test_export_pdf_without_a_browser_returns_false(tmp_path, monkeypatch):
    monkeypatch.setattr("cv_tailor.find_browser", lambda: None)

    assert export_pdf(tmp_path / "cv.html", tmp_path / "cv.pdf") is False
