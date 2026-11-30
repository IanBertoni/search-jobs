import json
from datetime import UTC, date, datetime, timedelta
from unittest.mock import MagicMock

import daily_digest
from config import record_run
from daily_digest import digest_message, error_count, recent_runs, send_digest

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


def run_line(script: str, hours_ago: float, **summary) -> str:
    at = (NOW - timedelta(hours=hours_ago)).isoformat(timespec="seconds")
    return json.dumps({"at": at, "script": script, **summary})


def outbox_state(**drafts) -> dict:
    """drafts: link -> (creado ISO date, pitch); none sent."""
    return {
        "drafts": {
            link: {"job": {}, "pitch": pitch, "creado": f"{creado}T09:00+00:00"}
            for link, (creado, pitch) in drafts.items()
        },
        "skipped": [],
        "sent": ["old"],
        "order": [*drafts, "old"],
    }


def test_record_run_appends_one_json_line_per_run(tmp_path):
    log = tmp_path / "logs" / "runs.jsonl"

    record_run("radar_watch", {"avisados": 2}, log, now=NOW)
    record_run("outbox", {"nuevos": 1}, log, now=NOW)

    lines = [json.loads(x) for x in log.read_text("utf-8").splitlines()]
    assert lines == [
        {"at": "2026-12-01T12:00:00+00:00", "script": "radar_watch", "avisados": 2},
        {"at": "2026-12-01T12:00:00+00:00", "script": "outbox", "nuevos": 1},
    ]


def test_record_run_never_breaks_the_run_it_records(tmp_path, caplog):
    folder_not_file = tmp_path / "runs.jsonl"
    folder_not_file.mkdir()

    record_run("outbox", {}, folder_not_file, now=NOW)

    assert "runs.jsonl" in caplog.text


def test_recent_runs_keeps_the_last_24_hours_and_skips_corrupt_lines(tmp_path):
    log = tmp_path / "runs.jsonl"
    log.write_text(
        "\n".join(
            [
                run_line("radar_watch", 30),
                run_line("radar_watch", 2, avisados=1),
                "{not json",
                run_line("outbox", 1),
            ]
        ),
        encoding="utf-8",
    )

    runs = recent_runs(log, NOW)

    assert [r["script"] for r in runs] == ["radar_watch", "outbox"]


def test_recent_runs_is_empty_without_a_log(tmp_path):
    assert recent_runs(tmp_path / "missing.jsonl", NOW) == []


def test_error_count_reads_todays_and_yesterdays_logs(tmp_path):
    (tmp_path / "scraper_2026-12-01.log").write_text(
        "x - ERROR - a - boom\nx - WARNING - a - meh\n", encoding="utf-8"
    )
    (tmp_path / "scraper_2026-11-30.log").write_text(
        "x - ERROR - b - boom\n", encoding="utf-8"
    )
    (tmp_path / "scraper_2026-11-29.log").write_text(
        "x - ERROR - c - old\n", encoding="utf-8"
    )

    assert error_count(tmp_path, date(2026, 12, 1)) == 2


def test_digest_message_reports_radar_runs_alerts_new_pitches_and_errors():
    runs = [
        json.loads(run_line("radar_watch", 3, avisados=2)),
        json.loads(run_line("radar_watch", 1, avisados=1)),
    ]
    state = outbox_state(
        a=("2026-12-01", "P"),
        b=("2026-12-01", "⚠️ REVISAR (posible dato inventado: massive)\n\nP"),
        c=("2026-11-27", "P"),
    )

    text = digest_message(state, runs, errors=1, today=date(2026, 12, 1))

    assert "HN radar: 2 corridas en 24 h, 3 avisos" in text
    assert "Outbox: 2 pitches nuevos (1 a revisar), 3 pendientes" in text
    assert "Errores en los logs de ayer y hoy: 1" in text


def test_digest_message_warns_when_the_radar_did_not_run():
    text = digest_message(outbox_state(), [], errors=0, today=date(2026, 12, 1))

    assert "⚠️ HN radar: 0 corridas en 24 h" in text
    assert "HNRadar" in text
    assert "Errores" not in text


def test_send_digest_sends_one_telegram_message(monkeypatch, tmp_path):
    sent = MagicMock()
    monkeypatch.setattr(daily_digest, "send_telegram", sent)
    monkeypatch.setattr(daily_digest, "RUNS_LOG", tmp_path / "runs.jsonl")
    monkeypatch.setattr(daily_digest, "LOG_DIR", tmp_path)

    send_digest(outbox_state(), MagicMock(), now=NOW)

    (text, _session), _ = sent.call_args
    assert text.startswith("📊 Resumen diario 2026-12-01")


def test_send_digest_logs_a_telegram_failure_instead_of_raising(
    monkeypatch, tmp_path, caplog
):
    monkeypatch.setattr(
        daily_digest, "send_telegram", MagicMock(side_effect=RuntimeError("401"))
    )
    monkeypatch.setattr(daily_digest, "RUNS_LOG", tmp_path / "runs.jsonl")
    monkeypatch.setattr(daily_digest, "LOG_DIR", tmp_path)

    send_digest(outbox_state(), MagicMock(), now=NOW)

    assert "401" in caplog.text


def test_digest_message_includes_the_followups_line():
    text = digest_message(
        outbox_state(), [], 0, date(2026, 12, 1), followups="Seguimientos: 2 nuevos"
    )

    assert text.endswith("Seguimientos: 2 nuevos")


def test_send_digest_passes_the_followups_line(monkeypatch, tmp_path):
    sent = MagicMock()
    monkeypatch.setattr(daily_digest, "send_telegram", sent)
    monkeypatch.setattr(daily_digest, "RUNS_LOG", tmp_path / "runs.jsonl")
    monkeypatch.setattr(daily_digest, "LOG_DIR", tmp_path)

    send_digest(outbox_state(), MagicMock(), now=NOW, followups="Seguimientos: x")

    assert "Seguimientos: x" in sent.call_args.args[0]
