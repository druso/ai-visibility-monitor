"""The configuration folder (config.CONFIG_DIR) and its settings.yaml: overrides merge into the settings, unknown
names stop the start, and a folder without seeds or analyses gives empty tables (docs/configuration.md)."""
import copy

import pytest

import config
from llm import definitions
from storage import config_tables as ct
from storage import db
from tasks import analyse


def settings():
    return {name: copy.deepcopy(getattr(config, name)) for name in config.OVERRIDABLE}


def write(tmp_path, text):
    path = tmp_path / "settings.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def test_no_settings_file_changes_nothing(tmp_path):
    target = settings()
    assert config.apply_settings(tmp_path / "missing.yaml", target) == {}
    assert target == settings()


def test_mappings_merge_and_others_replace(tmp_path):
    target = settings()
    config.apply_settings(write(tmp_path, "locations: [GB, DE]\n"
                                          "providers:\n  oxylabs:\n    budget: 12\n"
                                          "tasks:\n  analyse_answer:\n    batch_models: [my-batch]\n"
                                          "llm_prices:\n  my-batch: {input: 1, output: 2}\n"), target)
    assert target["LOCATIONS"] == ["GB", "DE"]
    assert target["PROVIDERS"]["oxylabs"] == {**config.PROVIDERS["oxylabs"], "budget": 12}
    assert target["PROVIDERS"]["brightdata"] == config.PROVIDERS["brightdata"]
    assert target["TASKS"]["analyse_answer"]["batch_models"] == ["my-batch"]
    assert target["TASKS"]["analyse_answer"]["max_attempts"] == config.TASKS["analyse_answer"]["max_attempts"]
    assert target["LLM_PRICES"]["my-batch"] == {"input": 1, "output": 2}


@pytest.mark.parametrize("text, message", [
    ("location: [GB]\n", "unknown setting 'location'"),
    ("providers:\n  scrapingco:\n    budget: 1\n", "unknown providers entry 'scrapingco'"),
    ("tasks:\n  analyse_everything: {}\n", "unknown tasks entry 'analyse_everything'"),
    ("tasks: 3\n", "tasks must be a mapping"),
    ("- a list\n", "expected a mapping"),
    ("redirects: first\n", "redirects must be a mapping"),
    ("redirects:\n  robots: false\n", "unknown redirects entry 'robots'"),
    ("redirects:\n  proxy: off\n", "redirects.proxy must be one of never, fallback, first"),
    ("scraper:\n  obey_robots: 'no'\n", "scraper.obey_robots must be true or false"),
    ("scraper:\n  routes: [direct]\n", "use scraper.proxy"),
])
def test_unknown_names_stop_the_start(tmp_path, text, message):
    with pytest.raises(config.SettingsError, match=message):
        config.apply_settings(write(tmp_path, text), settings())


def test_the_default_perspective_is_a_name_or_null(tmp_path):
    target = settings()
    config.apply_settings(write(tmp_path, "perspective: River Cabins\n"), target)
    assert target["PERSPECTIVE"] == "River Cabins"
    config.apply_settings(write(tmp_path, "perspective: null\n"), target)
    assert target["PERSPECTIVE"] is None
    assert settings()["PERSPECTIVE"] is None                     # unset: our brands as one
    for text in ("perspective: [River Cabins]\n", "perspective: 3\n", "perspective: ''\n"):
        with pytest.raises(config.SettingsError, match="perspective must be one of our brands"):
            config.apply_settings(write(tmp_path, text), settings())


def test_an_empty_config_folder_gives_empty_tables(tmp_path, monkeypatch):
    empty = tmp_path / "config"
    empty.mkdir()
    for name, file in [("BRANDS_FILE", "brands.json"), ("PROMPTS_FILE", "prompts.csv"),
                       ("DOMAIN_TYPES_FILE", "domain_types.csv")]:
        monkeypatch.setattr(config, name, empty / file)
    monkeypatch.setattr(config, "ANALYSES_DIR", empty / "analyses")
    monkeypatch.setattr(config, "BRANDS", {})
    con = db.connect(tmp_path / "t.db")
    db.seed(con)
    assert analyse.sync_definitions(con, config.ANALYSES_DIR) == {}
    for table in ("brands", "prompts", "domain_labels", "analyses"):
        assert con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
    assert ct.setting(con, "scheduler") == {"enabled": False}
    assert ct.setting(con, "main_analysis") is None
    assert definitions.load_all(empty / "analyses") == {}
    con.close()
