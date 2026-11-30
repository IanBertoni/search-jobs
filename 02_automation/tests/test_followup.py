import json
from datetime import date
from unittest.mock import MagicMock

import followup
from analytics import Application
from followup import (
    LINKEDIN_NOTE_MAX,
    digest_line,
    due,
    email_text,
    follow_up,
    linkedin_note,
    load_contacts,
    render,
    run_followups,
)

TODAY = date(2026, 12, 1)
PROFILE = {"name": "Alex", "github": "github.com/alex"}


def app(
    empresa: str,
    sent: date | None,
    estado: str = "pending",
    link: str = "",
    puesto: str = "Data Engineer",
    canal: str = "ats",
) -> Application:
    return Application(sent, empresa, puesto, link, canal, estado)


APPS = [
    app("Acme", date(2026, 11, 24), link="https://x/acme"),  # 7 days: due
    app("Beta", date(2026, 11, 10), link="https://x/beta"),  # older: still due
    app("Gamma", date(2026, 11, 25)),  # 6 days: not yet
    app("Delta", date(2026, 11, 1), estado="rejected"),  # answered
    app("Undated", None),  # unknown date: never due
]


# ----- due: >= 7 days, pending, not followed up yet -----


def test_due_returns_pending_applications_at_least_seven_days_old_oldest_first():
    assert [a.empresa for a in due(APPS, {}, TODAY)] == ["Beta", "Acme"]


def test_due_skips_applications_already_followed_up():
    assert [a.empresa for a in due(APPS, {"https://x/beta": {}}, TODAY)] == ["Acme"]


def test_due_keys_applications_without_link_by_company_and_role():
    no_link = [app("SadServers", date(2026, 11, 20), canal="email")]

    assert due(no_link, {"sadservers|data engineer": {}}, TODAY) == []


# ----- contacts -----


def test_load_contacts_reads_company_and_email_ignoring_comments(tmp_path):
    path = tmp_path / "contacts.txt"
    path.write_text(
        "# empresa | email\nSadServers | Jobs@SadServers.com  # founder\nbad line\n",
        encoding="utf-8",
    )

    assert load_contacts(path) == {"sadservers": "Jobs@SadServers.com"}


def test_load_contacts_without_file_is_empty(tmp_path):
    assert load_contacts(tmp_path / "missing.txt") == {}


# ----- texts: short, from the profile, nothing invented -----


def test_email_text_names_role_date_and_profile():
    subject, body = email_text(APPS[0], PROFILE)

    assert "Data Engineer" in subject
    assert "November 24" in body
    assert "github.com/alex" in body
    assert body.rstrip().endswith("Alex")


def test_linkedin_note_fits_the_connection_note_limit():
    long_role = app("Acme", date(2026, 11, 24), puesto="Senior " * 80)

    note = linkedin_note(long_role, PROFILE)

    assert len(note) <= LINKEDIN_NOTE_MAX
    assert "github.com/alex" in note


# ----- follow_up: Gmail draft when there's an email, LinkedIn note otherwise -----


def test_follow_up_drafts_gmail_when_there_is_an_email(monkeypatch):
    create = MagicMock(return_value="draft-1")
    monkeypatch.setattr(followup, "create_draft", create)
    gmail = MagicMock()

    done = follow_up([APPS[0], APPS[1]], {"acme": "hr@acme.io"}, gmail, TODAY, PROFILE)

    assert done["https://x/acme"]["canal"] == "gmail"
    assert done["https://x/acme"]["to"] == "hr@acme.io"
    assert create.call_args.args[:2] == (gmail, "hr@acme.io")
    assert done["https://x/beta"]["canal"] == "linkedin"
    assert len(done["https://x/beta"]["texto"]) <= LINKEDIN_NOTE_MAX
    assert done["https://x/beta"]["fecha"] == "2026-12-01"


def test_follow_up_without_gmail_leaves_the_email_text_to_send_by_hand():
    done = follow_up([APPS[0]], {"acme": "hr@acme.io"}, None, TODAY, PROFILE)

    assert done["https://x/acme"]["canal"] == "email"
    assert "github.com/alex" in done["https://x/acme"]["texto"]


def test_follow_up_failed_gmail_draft_is_not_marked_done(monkeypatch, caplog):
    monkeypatch.setattr(
        followup, "create_draft", MagicMock(side_effect=RuntimeError("gmail 500"))
    )

    done = follow_up([APPS[0]], {"acme": "hr@acme.io"}, MagicMock(), TODAY, PROFILE)

    assert done == {}
    assert "gmail 500" in caplog.text


# ----- FOLLOWUPS.md and the digest line -----


def test_render_lists_followups_of_still_pending_applications():
    done = {
        "https://x/acme": {
            "fecha": "2026-12-01",
            "empresa": "Acme",
            "puesto": "Data Engineer",
            "canal": "linkedin",
            "to": "",
            "texto": "Hi Acme!",
        },
        "https://x/delta": {
            "fecha": "2026-11-20",
            "empresa": "Delta",
            "puesto": "Data Engineer",
            "canal": "linkedin",
            "to": "",
            "texto": "Hi Delta!",
        },
    }
    apps = [APPS[0], app("Delta", date(2026, 11, 1), "rejected", "https://x/delta")]

    text = render(done, apps)

    assert "Hi Acme!" in text
    assert "Delta" not in text


def test_digest_line_counts_channels():
    new = {
        "a": {"canal": "gmail"},
        "b": {"canal": "linkedin"},
        "c": {"canal": "linkedin"},
    }

    line = digest_line(new)

    assert "3" in line
    assert "1 borrador" in line
    assert "2 para LinkedIn" in line


def test_digest_line_without_followups_says_so():
    assert "ninguno" in digest_line({})


# ----- run_followups: the daily run, files in tmp -----


def test_run_followups_saves_state_and_never_repeats(tmp_path, monkeypatch):
    csv = tmp_path / "applications.csv"
    csv.write_text(
        "fecha_envio,empresa,puesto,link,canal,estado\n"
        "2026-11-24,Acme,Data Engineer,https://x/acme,ats,pending\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(followup, "APPLICATIONS_CSV", csv)
    monkeypatch.setattr(followup, "STATE", tmp_path / "state.json")
    monkeypatch.setattr(followup, "CONTACTS", tmp_path / "contacts.txt")
    monkeypatch.setattr(followup, "OUTPUT", tmp_path / "FOLLOWUPS.md")
    monkeypatch.setattr(followup, "PROFILE", PROFILE)

    first = run_followups(TODAY, gmail=None)
    second = run_followups(TODAY, gmail=None)

    assert "1" in first
    assert "ninguno" in second
    state = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))
    assert list(state) == ["https://x/acme"]
    assert "Acme" in (tmp_path / "FOLLOWUPS.md").read_text(encoding="utf-8")


def test_run_followups_never_raises(monkeypatch, caplog):
    monkeypatch.setattr(
        followup, "load_applications", MagicMock(side_effect=OSError("disk"))
    )

    line = run_followups(TODAY, gmail=None)

    assert "error" in line.lower()
    assert "disk" in caplog.text


def test_email_subject_is_a_single_line_even_with_a_multiline_role():
    weird = app("Acme", date(2026, 11, 24), puesto="Data\nEngineer\r\nBcc: x@y.z")

    subject, _ = email_text(weird, PROFILE)

    assert "\n" not in subject and "\r" not in subject


def test_one_failing_draft_does_not_lose_the_others(monkeypatch, caplog):
    # any error (bad header, Google token refresh...) stays with its application
    create = MagicMock(side_effect=[ValueError("bad header"), "draft-2"])
    monkeypatch.setattr(followup, "create_draft", create)
    contacts = {"acme": "hr@acme.io", "beta": "hr@beta.io"}

    done = follow_up([APPS[0], APPS[1]], contacts, MagicMock(), TODAY, PROFILE)

    assert list(done) == ["https://x/beta"]
    assert "bad header" in caplog.text


def test_daily_followups_without_gmail_when_the_token_fails(monkeypatch, caplog):
    monkeypatch.setattr(
        followup, "cached_session", MagicMock(side_effect=ConnectionError("dns"))
    )
    runs = []
    monkeypatch.setattr(
        followup, "run_followups", lambda gmail: runs.append(gmail) or "L"
    )

    assert followup.daily_followups() == "L"
    assert runs == [None]
    assert "dns" in caplog.text
