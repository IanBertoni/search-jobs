import json
import logging

import pytest

import config
from config import setup_logging


@pytest.fixture(autouse=True)
def restore_root_logger():
    yield
    logging.basicConfig(force=True)  # close the file handler so tmp_path can go


@pytest.mark.parametrize(("verbose", "info_logged"), [(False, False), (True, True)])
def test_setup_logging_writes_dated_file_at_requested_level(
    tmp_path, verbose, info_logged
):
    setup_logging(verbose=verbose, log_dir=tmp_path)

    logging.getLogger("scrapers.demo").info("detalle")
    logging.getLogger("scrapers.demo").warning("cuidado")

    (log_file,) = tmp_path.glob("scraper_????-??-??.log")
    text = log_file.read_text(encoding="utf-8")
    assert " - WARNING - scrapers.demo - cuidado" in text
    assert ("detalle" in text) == info_logged


def test_env_casts_values_and_names_the_bad_variable(monkeypatch):
    monkeypatch.setenv("MIN_SCORE", "5")
    assert config._env("MIN_SCORE", "4", int) == 5

    monkeypatch.setenv("MIN_SCORE", "alto")
    with pytest.raises(ValueError, match="MIN_SCORE='alto'"):
        config._env("MIN_SCORE", "4", int)


def test_keywords_splits_and_trims():
    assert config._keywords(" data, machine learning ,,ia ") == [
        "data",
        "machine learning",
        "ia",
    ]


def test_target_regions_default_to_argentina_latam_and_worldwide():
    assert {"argentina", "latam", "worldwide", "global"} <= set(config.TARGET_REGIONS)


def test_target_regions_can_be_set_in_env(monkeypatch):
    monkeypatch.setenv("TARGET_REGIONS", "Europe, EMEA ,worldwide")

    regions = config._env("TARGET_REGIONS", "", config._keywords)

    assert regions == ["Europe", "EMEA", "worldwide"]


@pytest.mark.parametrize("region", config.TARGET_REGIONS)
def test_every_radar_accepts_each_target_region(region):
    import ats_radar
    import cold_outreach
    from scrapers import getonboard_scraper

    location = f"Remote - {region}"
    assert ats_radar.FROM_TARGET_REGION.search(location)
    assert cold_outreach.OPEN_REGION.search(location)
    assert getonboard_scraper.ANYWHERE.search(location)


def test_load_profile_reads_the_private_file(tmp_path):
    private = tmp_path / "profile.json"
    private.write_text(json.dumps({**config.PROFILE, "name": "Sam"}), "utf-8")

    assert config.load_profile(private, tmp_path / "none.json")["name"] == "Sam"


def test_load_profile_falls_back_to_the_example(tmp_path, caplog):
    profile = config.load_profile(tmp_path / "missing.json", config.PROFILE_EXAMPLE)

    assert profile["github"] == "github.com/your-user"
    assert "profile.example.json" in caplog.text


def test_load_profile_names_the_missing_fields(tmp_path):
    broken = tmp_path / "profile.json"
    broken.write_text(json.dumps({"name": "Sam"}), "utf-8")

    with pytest.raises(ValueError, match="github"):
        config.load_profile(broken, config.PROFILE_EXAMPLE)


def test_tests_run_on_the_public_example_profile():
    assert config.PROFILE["github"] == "github.com/your-user"
