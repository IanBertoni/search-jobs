import json
from datetime import date
from unittest.mock import MagicMock

import outbox
from analytics import Application, load_applications
from outbox import job_message, load_state, mark_sent, render, save_state, update

EMPTY = {"drafts": {}, "skipped": [], "sent": [], "order": []}


def job(slug: str, **extra) -> dict:
    return {
        "empresa": slug,
        "titulo": "Data Engineer",
        "ubicacion": "Remote - LATAM",
        "remoto": True,
        "link": f"https://jobs.ashbyhq.com/{slug}/1",
        "texto": "Python, SQL and Airflow pipelines.",
        "publicado": "2026-11-20",
        **extra,
    }


def fake_screen(verdicts: dict):
    """ats_radar.screen stand-in: drops "skip", merges the verdict like the real one."""

    def screen(jobs, _session):
        return [
            {**j, "verdict": verdicts[j["empresa"]], "min_years": 1, "reason": "ok"}
            for j in jobs
            if verdicts[j["empresa"]] != "skip"
        ]

    return screen


def test_job_message_carries_the_raw_posting():
    message = job_message(job("posthog"))

    for part in ("posthog", "Data Engineer", "Remote - LATAM", "Airflow"):
        assert part in message


def test_load_state_returns_an_empty_state_when_missing_or_corrupt(tmp_path, caplog):
    corrupt = tmp_path / "bad.json"
    corrupt.write_text("{not json", encoding="utf-8")

    assert load_state(tmp_path / "nope.json") == EMPTY
    assert load_state(corrupt) == EMPTY
    assert "corrupt" in caplog.text


def test_state_round_trips_through_disk(tmp_path):
    path = tmp_path / "state.json"
    state = {**EMPTY, "sent": ["https://x/1"]}

    save_state(path, state)

    assert load_state(path) == state


def test_update_screens_new_jobs_and_drafts_a_pitch_for_the_ones_that_fit(
    monkeypatch,
):
    monkeypatch.setattr(outbox, "screen", fake_screen({"a": "apply", "b": "skip"}))
    calls = []
    monkeypatch.setattr(
        outbox, "draft", lambda system, user, _s: calls.append(system) or "PITCH A"
    )

    state = update([job("a"), job("b")], EMPTY, MagicMock(), "SYS")

    assert list(state["drafts"]) == [job("a")["link"]]
    assert state["drafts"][job("a")["link"]]["pitch"] == "PITCH A"
    assert state["drafts"][job("a")["link"]]["job"]["verdict"] == "apply"
    assert state["skipped"] == [job("b")["link"]]
    assert state["order"] == [job("a")["link"]]
    assert calls == ["SYS"]
    assert EMPTY == {"drafts": {}, "skipped": [], "sent": [], "order": []}


def test_update_never_rescreens_drafted_skipped_or_sent_jobs(monkeypatch):
    screened = []

    def screen(jobs, _session):
        screened.extend(j["empresa"] for j in jobs)
        return [{**j, "verdict": "apply", "reason": "ok"} for j in jobs]

    monkeypatch.setattr(outbox, "screen", screen)
    monkeypatch.setattr(outbox, "draft", lambda *_a: "P")
    state = {
        **EMPTY,
        "drafts": {job("a")["link"]: {"job": job("a"), "pitch": "old"}},
        "skipped": [job("b")["link"]],
        "sent": [job("c")["link"]],
    }

    new = update([job(s) for s in "abcd"], state, MagicMock(), "S", limit=5)

    assert screened == ["d"]
    assert new["drafts"][job("a")["link"]]["pitch"] == "old"


def test_update_respects_the_limit(monkeypatch):
    monkeypatch.setattr(outbox, "screen", fake_screen(dict.fromkeys("abc", "apply")))
    monkeypatch.setattr(outbox, "draft", lambda *_a: "P")

    state = update([job(s) for s in "abc"], EMPTY, MagicMock(), "S", limit=2)

    assert len(state["drafts"]) == 2


def test_update_retries_a_failed_pitch_next_run(monkeypatch):
    monkeypatch.setattr(outbox, "screen", fake_screen({"a": "apply"}))
    monkeypatch.setattr(outbox, "draft", lambda *_a: None)

    state = update([job("a")], EMPTY, MagicMock(), "S")

    assert state["drafts"] == {}
    assert state["skipped"] == []


def test_mark_sent_adds_links_without_duplicates_or_mutation():
    state = {**EMPTY, "sent": ["x"]}

    assert mark_sent(state, ["x", "y"])["sent"] == ["x", "y"]
    assert state["sent"] == ["x"]


def test_render_lists_unsent_drafts_apply_first_with_a_checkbox():
    def entry(slug, verdict):
        return {"job": {**job(slug), "verdict": verdict, "reason": "r"}, "pitch": slug}

    links = [job(s)["link"] for s in "abc"]
    state = {
        **EMPTY,
        "drafts": {
            links[0]: entry("a", "stretch"),
            links[1]: entry("b", "apply"),
            links[2]: entry("c", "apply"),
        },
        "sent": [links[2]],
        "order": links,
    }

    text = render(state)

    assert text.index("**b — Data Engineer**") < text.index("**a — Data Engineer**")
    assert "- [ ]" in text
    assert "**c — Data Engineer**" not in text
    assert f"python outbox.py --sent {links[1]}" in text


def test_render_says_so_when_the_outbox_is_empty():
    assert "vacío" in render(EMPTY)


def test_build_runs_the_ats_radar_saves_state_and_writes_the_outbox(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(outbox, "STATE", tmp_path / "state.json")
    monkeypatch.setattr(outbox, "OUTPUT", tmp_path / "OUTBOX.md")
    monkeypatch.setattr(outbox, "fetch_all", lambda _s: [job("a"), job("x")])
    monkeypatch.setattr(outbox, "candidates", lambda jobs: jobs[:1])
    monkeypatch.setattr(outbox, "fetch_getonboard", lambda _s: [])
    monkeypatch.setattr(outbox, "load_system_prompt", lambda: "SYS")
    monkeypatch.setattr(outbox, "screen", fake_screen({"a": "apply"}))
    monkeypatch.setattr(outbox, "draft", lambda *_a: "THE PITCH")
    monkeypatch.setattr(outbox, "load_applied", dict)

    state = outbox.build(MagicMock(), today=date(2026, 11, 30))

    assert list(state["drafts"]) == [job("a")["link"]]
    saved = json.loads((tmp_path / "state.json").read_text("utf-8"))
    assert saved["order"] == [job("a")["link"]]
    assert "THE PITCH" in (tmp_path / "OUTBOX.md").read_text("utf-8")


def test_build_skips_companies_in_applied_txt_before_groq(tmp_path, monkeypatch):
    monkeypatch.setattr(outbox, "STATE", tmp_path / "state.json")
    monkeypatch.setattr(outbox, "OUTPUT", tmp_path / "OUTBOX.md")
    monkeypatch.setattr(outbox, "fetch_all", lambda _s: [job("a"), job("posthog")])
    monkeypatch.setattr(outbox, "fetch_getonboard", lambda _s: [])
    monkeypatch.setattr(outbox, "candidates", lambda jobs: jobs)
    monkeypatch.setattr(outbox, "load_system_prompt", lambda: "SYS")
    monkeypatch.setattr(outbox, "load_applied", lambda: {"posthog": "aplicado"})
    screened = []

    def screen(jobs, _session):
        screened.extend(j["empresa"] for j in jobs)
        return [{**j, "verdict": "apply", "reason": "ok"} for j in jobs]

    monkeypatch.setattr(outbox, "screen", screen)
    monkeypatch.setattr(outbox, "draft", lambda *_a: "P")

    outbox.build(MagicMock(), today=date(2026, 11, 30))

    assert screened == ["a"]


def test_sent_applications_take_company_and_title_from_the_draft():
    link = job("supabase")["link"]
    state = {**EMPTY, "drafts": {link: {"job": job("supabase"), "pitch": "P"}}}

    apps = outbox.sent_applications(
        state, [link, "https://other/9"], date(2026, 11, 28)
    )

    assert apps[0] == Application(
        date(2026, 11, 28), "supabase", "Data Engineer", link, "ats", "pending"
    )
    # a link the outbox never drafted is still recorded, to fill in by hand
    assert (apps[1].empresa, apps[1].link) == ("", "https://other/9")


def test_main_sent_marks_the_state_and_records_the_application(tmp_path, monkeypatch):
    link = job("percona")["link"]
    save_state(
        tmp_path / "state.json",
        {**EMPTY, "drafts": {link: {"job": job("percona"), "pitch": "P"}}},
    )
    monkeypatch.setattr(outbox, "STATE", tmp_path / "state.json")
    monkeypatch.setattr(outbox, "OUTPUT", tmp_path / "OUTBOX.md")
    monkeypatch.setattr(outbox, "APPLICATIONS_CSV", tmp_path / "applications.csv")
    monkeypatch.setattr(outbox, "setup_logging", lambda _v: None)
    monkeypatch.setattr("sys.argv", ["outbox.py", "--sent", link])

    outbox.main()

    assert load_state(tmp_path / "state.json")["sent"] == [link]
    [recorded] = load_applications(tmp_path / "applications.csv")
    assert (recorded.empresa, recorded.link, recorded.estado) == (
        "percona",
        link,
        "pending",
    )


def test_main_run_records_the_run_and_sends_the_daily_digest(tmp_path, monkeypatch):
    link = job("a")["link"]
    state = {**EMPTY, "drafts": {link: {"job": job("a"), "pitch": "P"}}}
    state["order"] = [link]
    monkeypatch.setattr(outbox, "GROQ_API_KEY", "key")
    monkeypatch.setattr(outbox, "setup_logging", lambda _v: None)
    monkeypatch.setattr(outbox, "build", lambda _s: state)
    runs, digests = [], []
    monkeypatch.setattr(outbox, "record_run", lambda *a: runs.append(a))
    monkeypatch.setattr(
        outbox, "send_digest", lambda st, _s, followups: digests.append((st, followups))
    )
    # follow-ups run before the digest and land in it (never on the real files)
    monkeypatch.setattr(outbox, "daily_followups", lambda: "Seguimientos: 1 nuevos")
    monkeypatch.setattr("sys.argv", ["outbox.py"])

    outbox.main()

    assert runs == [("outbox", {"pendientes": 1})]
    assert digests == [(state, "Seguimientos: 1 nuevos")]


def entry(slug: str, n: int, verdict: str = "apply", publicado: str = "2026-11-20"):
    posting = {
        **job(slug),
        "link": f"https://jobs.ashbyhq.com/{slug}/{n}",
        "titulo": f"Role {n}",
        "verdict": verdict,
        "reason": "r",
        "publicado": publicado,
    }
    return posting["link"], {"job": posting, "pitch": "P"}


def test_render_shows_at_most_three_pitches_per_company_and_counts_the_rest():
    entries = [entry("bigco", n) for n in range(5)] + [entry("small", 0)]
    state = {**EMPTY, "drafts": dict(entries), "order": [x for x, _ in entries]}

    text = render(state, today=date(2026, 11, 30))

    assert text.count("**bigco — ") == 3
    assert "**small — Role 0**" in text
    assert "bigco: 2 pitches más" in text


def test_render_keeps_the_best_verdicts_of_a_company_when_it_caps():
    entries = [entry("bigco", n, "stretch") for n in range(3)] + [
        entry("bigco", 9, "apply")
    ]
    state = {**EMPTY, "drafts": dict(entries), "order": [x for x, _ in entries]}

    assert "**bigco — Role 9**" in render(state, today=date(2026, 11, 30))


def test_render_marks_postings_open_for_more_than_six_months():
    entries = [entry("a", 0, publicado="2021-03-01"), entry("b", 0)]
    state = {**EMPTY, "drafts": dict(entries), "order": [x for x, _ in entries]}

    blocks = render(state, today=date(2026, 11, 30)).split("\n---\n")
    (a,) = [x for x in blocks if "**a — " in x]
    (b,) = [x for x in blocks if "**b — " in x]

    assert "abierta hace 2100 días" in a
    assert "abierta hace" not in b


def test_update_skips_stretch_outside_the_priority_roles_without_a_pitch(monkeypatch):
    monkeypatch.setattr(outbox, "screen", fake_screen({"a": "stretch", "b": "stretch"}))
    pitched = []
    monkeypatch.setattr(
        outbox, "draft", lambda _s, user, _x: pitched.append(user) or "P"
    )
    jobs = [job("a", titulo="Golang Engineer"), job("b", titulo="Support Engineer")]

    state = update(jobs, EMPTY, MagicMock(), "S")

    assert list(state["drafts"]) == [job("b")["link"]]
    assert state["skipped"] == [job("a")["link"]]
    assert len(pitched) == 1  # no Groq call spent on the Golang role


def test_render_hides_stored_drafts_no_longer_worth_the_outbox():
    golang = {**job("a", titulo="Golang Engineer"), "verdict": "stretch", "reason": "r"}
    data = {**job("b"), "verdict": "apply", "reason": "r"}
    state = {
        **EMPTY,
        "drafts": {
            golang["link"]: {"job": golang, "pitch": "PG"},
            data["link"]: {"job": data, "pitch": "PD"},
        },
        "order": [golang["link"], data["link"]],
    }

    text = render(state, date(2026, 11, 30))

    assert "PD" in text
    assert "Golang" not in text


def test_build_adds_getonboard_and_drops_old_postings_before_groq(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(outbox, "STATE", tmp_path / "state.json")
    monkeypatch.setattr(outbox, "OUTPUT", tmp_path / "OUTBOX.md")
    monkeypatch.setattr(
        outbox, "fetch_all", lambda _s: [job("old", publicado="2026-10-01"), job("ats")]
    )
    monkeypatch.setattr(
        outbox, "fetch_getonboard", lambda _s: [job("gob", publicado="2026-11-29")]
    )
    monkeypatch.setattr(outbox, "candidates", lambda jobs: jobs)
    monkeypatch.setattr(outbox, "load_system_prompt", lambda: "SYS")
    monkeypatch.setattr(outbox, "load_applied", dict)
    screened = []

    def screen(jobs, _session):
        screened.extend(j["empresa"] for j in jobs)
        return [{**j, "verdict": "apply", "reason": "ok"} for j in jobs]

    monkeypatch.setattr(outbox, "screen", screen)
    monkeypatch.setattr(outbox, "draft", lambda *_a: "P")

    outbox.build(MagicMock(), today=date(2026, 11, 30))

    assert screened == ["ats", "gob"]  # the 60-day-old posting never reached Groq


def test_sent_applications_record_get_on_board_as_portal():
    gob = job("hedge", link="https://www.getonbrd.com/jobs/backend-hedge-remote")
    state = {**EMPTY, "drafts": {gob["link"]: {"job": gob, "pitch": "P"}}}

    apps = outbox.sent_applications(state, [gob["link"]], date(2026, 11, 30))

    assert apps[0].canal == "portal"  # like the Get on Board rows added by hand
