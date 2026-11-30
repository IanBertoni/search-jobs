import json
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock

import pytest

import kit
from cv_tailor import TailoredCV
from kit import build_kit, build_kits, pick, render_index

TODAY = date(2026, 11, 30)
CV_HTML = (Path(__file__).parent / "fixtures" / "base_cv_tailor.html").read_text(
    encoding="utf-8"
)


def job(link: str, empresa: str, publicado: str, verdict: str = "apply") -> dict:
    return {
        "empresa": empresa,
        "titulo": f"Data Engineer {link[-1]}",
        "ubicacion": "Remote",
        "link": link,
        "texto": "Python and SQL",
        "publicado": publicado,
        "verdict": verdict,
    }


def state_with(*jobs: dict, sent: tuple[str, ...] = ()) -> dict:
    return {
        "drafts": {
            j["link"]: {"job": j, "pitch": f"pitch {j['link']}", "creado": "2026-11-29"}
            for j in jobs
        },
        "skipped": [],
        "sent": list(sent),
        "order": [j["link"] for j in jobs],
    }


STATE = state_with(
    job("https://x/1", "Acme", "2026-11-10"),
    job("https://x/2", "Beta", "2026-11-28", "stretch"),
    job("https://x/3", "Gamma", "2026-11-25"),
    job("https://x/4", "Delta", "2026-08-01"),  # too old
    job("https://x/5", "Sent Co", "2026-11-29"),
    sent=("https://x/5",),
)


# ----- pick: freshest unsent postings first -----


def test_pick_returns_unsent_fresh_postings_newest_first():
    picked = pick(STATE, TODAY, top=10, max_age=30, applied={})

    assert [d["job"]["link"] for d in picked] == [
        "https://x/2",
        "https://x/3",
        "https://x/1",
    ]


def test_pick_stops_at_top():
    assert len(pick(STATE, TODAY, top=2, max_age=30, applied={})) == 2


def test_pick_skips_companies_in_applied_txt():
    picked = pick(STATE, TODAY, top=10, max_age=30, applied={"beta": "applied"})

    assert "https://x/2" not in [d["job"]["link"] for d in picked]


def test_pick_skips_drafts_no_longer_on_the_boards():
    state = {**STATE, "order": ["https://x/1"]}

    assert [d["job"]["link"] for d in pick(state, TODAY, 10, 30, {})] == ["https://x/1"]


def test_pick_caps_postings_per_company():
    many = state_with(
        *(job(f"https://y/{i}", "Acme", f"2026-11-2{i}") for i in range(5))
    )

    assert len(pick(many, TODAY, top=10, max_age=30, applied={})) == kit.MAX_PER_COMPANY


def test_pick_keeps_postings_without_a_date_last():
    state = state_with(
        job("https://x/9", "Undated", ""), job("https://x/1", "Acme", "2026-11-20")
    )

    links = [d["job"]["link"] for d in pick(state, TODAY, 10, 30, {})]

    assert links == ["https://x/1", "https://x/9"]


# ----- build_kit: one folder per posting -----


def tailored(covered: int = 2, missing: int = 1) -> TailoredCV:
    return TailoredCV(
        empresa="Acme",
        rol="Data Engineer",
        html="<html>tailored</html>",
        report="# report",
        covered={f"k{i}": f"k{i}" for i in range(covered)},
        missing=[f"m{i}" for i in range(missing)],
    )


@pytest.fixture
def fake_tailor(monkeypatch):
    tailor = MagicMock(return_value=tailored())
    monkeypatch.setattr(kit, "tailor_cv", tailor)
    monkeypatch.setattr(kit, "export_pdf", MagicMock(return_value=True))
    return tailor


def test_build_kit_writes_cv_pitch_link_and_coverage(tmp_path, fake_tailor):
    draft = STATE["drafts"]["https://x/1"]

    folder = build_kit(draft, tmp_path, CV_HTML, MagicMock(), pdf=True)

    assert folder == tmp_path / "acme_data-engineer-1"
    assert (folder / "cv.html").read_text(encoding="utf-8") == "<html>tailored</html>"
    assert (folder / "pitch.md").read_text(encoding="utf-8") == "pitch https://x/1"
    assert (folder / "cv_report.md").exists()
    sheet = (folder / "kit.md").read_text(encoding="utf-8")
    assert "https://x/1" in sheet
    assert "Cobertura ATS: 2/3" in sheet
    assert "python outbox.py --sent https://x/1" in sheet
    meta = json.loads((folder / "kit.json").read_text(encoding="utf-8"))
    assert meta == {
        "link": "https://x/1",
        "empresa": "Acme",
        "titulo": "Data Engineer 1",
        "publicado": "2026-11-10",
        "cubiertas": 2,
        "total": 3,
    }
    pdf_path = kit.export_pdf.call_args.args[1]
    assert pdf_path.parent == folder
    # named after the base CV <title>: what the recruiter sees when downloading
    assert pdf_path.name == "Alex Doe - Data Engineer CV.pdf"


def test_build_kit_flags_low_coverage(tmp_path, monkeypatch, fake_tailor):
    fake_tailor.return_value = tailored(covered=1, missing=9)

    folder = build_kit(STATE["drafts"]["https://x/1"], tmp_path, CV_HTML, MagicMock())

    assert "cobertura baja" in (folder / "kit.md").read_text(encoding="utf-8")


def test_build_kit_reuses_an_existing_kit_without_calling_groq(tmp_path, fake_tailor):
    draft = STATE["drafts"]["https://x/1"]
    build_kit(draft, tmp_path, CV_HTML, MagicMock(), pdf=False)

    build_kit(draft, tmp_path, CV_HTML, MagicMock(), pdf=False)

    assert fake_tailor.call_count == 1


def test_build_kits_logs_a_failed_posting_and_keeps_going(
    tmp_path, caplog, fake_tailor
):
    fake_tailor.side_effect = [ValueError("bad json"), tailored()]
    drafts = [STATE["drafts"]["https://x/1"], STATE["drafts"]["https://x/3"]]

    folders = build_kits(drafts, tmp_path, CV_HTML, MagicMock(), pdf=False)

    assert [f.name for f in folders] == ["gamma_data-engineer-3"]
    assert "bad json" in caplog.text


# ----- INDEX.md: pending kits, freshest first -----


def test_index_lists_unsent_kits_newest_first(tmp_path, fake_tailor):
    for link in ("https://x/1", "https://x/3", "https://x/5"):
        build_kit(STATE["drafts"][link], tmp_path, CV_HTML, MagicMock(), pdf=False)

    index = render_index(STATE, tmp_path)

    assert index.index("Gamma") < index.index("Acme")
    assert "Sent Co" not in index
    assert "2/3" in index


def test_index_puts_low_coverage_kits_in_their_own_section(tmp_path, fake_tailor):
    fake_tailor.side_effect = [tailored(covered=1, missing=20), tailored()]
    build_kit(STATE["drafts"]["https://x/2"], tmp_path, CV_HTML, MagicMock(), pdf=False)
    build_kit(STATE["drafts"]["https://x/1"], tmp_path, CV_HTML, MagicMock(), pdf=False)

    index = render_index(STATE, tmp_path)

    low = index.index("Cobertura baja")
    assert index.index("Acme") < low < index.index("Beta")


def test_pick_hides_drafts_no_longer_worth_the_outbox():
    golang = {
        **job("https://z/1", "Gol", "2026-11-29", "stretch"),
        "titulo": "Golang Engineer",
    }
    state = state_with(golang, job("https://z/2", "Acme", "2026-11-20"))

    assert [d["job"]["link"] for d in pick(state, TODAY, 10, 30, {})] == ["https://z/2"]


def test_index_hides_kits_of_drafts_no_longer_worth_the_outbox(tmp_path, fake_tailor):
    golang = {
        **job("https://z/1", "Gol", "2026-11-29", "stretch"),
        "titulo": "Golang Engineer",
    }
    state = state_with(golang)
    build_kit(state["drafts"]["https://z/1"], tmp_path, CV_HTML, MagicMock(), pdf=False)

    assert "Gol" not in render_index(state, tmp_path)
