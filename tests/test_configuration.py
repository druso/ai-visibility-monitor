"""The configuration folder (config.CONFIG_DIR) and its settings.yaml: overrides merge into the settings, unknown
names and values stop the start, and a folder without seeds or analyses gives empty tables (docs/configuration.md)."""
import copy
import os
import subprocess
import sys
from pathlib import Path

import pytest

import config
from llm import definitions
from storage import config_tables as ct
from storage import db
from tasks import analyse

SRC = Path(__file__).parent.parent / "src"


def settings():
    return {name: copy.deepcopy(getattr(config, name)) for name in config.OVERRIDABLE}


def write(tmp_path, text):
    path = tmp_path / "settings.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def problems(tmp_path, text, target=None):
    """What applying this settings.yaml says, setting by setting, as one list."""
    found = config.apply_settings(write(tmp_path, text), settings() if target is None else target)
    return [p for messages in found.values() for p in messages]


def test_no_settings_file_changes_nothing(tmp_path):
    target = settings()
    assert config.apply_settings(tmp_path / "missing.yaml", target) == {}
    assert target == settings()


def test_mappings_merge_and_others_replace(tmp_path):
    target = settings()
    config.apply_settings(write(tmp_path, "locations: [GB]\n"
                                          "provider_prices:\n  oxylabs:\n    chatgpt: 0.002\n"
                                          "tasks:\n  analyse_answer:\n    batch_models: [gpt-4.1-ours]\n"
                                          "llm_prices:\n  gpt-4.1-ours: {input: 1, output: 2}\n"), target)
    assert target["LOCATIONS"] == ["GB"]
    assert target["PROVIDER_PRICES"] == {**config.PROVIDER_PRICES,
                                         "oxylabs": {**config.PROVIDER_PRICES["oxylabs"], "chatgpt": 0.002}}
    assert target["TASKS"]["analyse_answer"]["batch_models"] == ["gpt-4.1-ours"]
    assert target["TASKS"]["analyse_answer"]["max_attempts"] == config.TASKS["analyse_answer"]["max_attempts"]
    assert target["LLM_PRICES"]["gpt-4.1-ours"] == {"input": 1, "output": 2}


@pytest.mark.parametrize("text, message", [
    ("location: [GB]\n", "unknown setting 'location'"),
    ("provider_prices:\n  scrapingco:\n    chatgpt: 1\n", "unknown provider_prices entry 'scrapingco'"),
    ("provider_prices:\n  oxylabs:\n    chatgtp: 1\n", "provider_prices.oxylabs must give prices for chatgpt"),
    ("llm_prices:\n  my-batch: {input: 1}\n", "llm_prices.my-batch needs both input and output"),
    ("llm_prices:\n  my-batch: {input: 1, output: '2 USD'}\n", "llm_prices.my-batch must give prices"),
    ("llm_monthly_limit_usd: 10 USD\n", "llm_monthly_limit_usd must be an amount in USD"),
    ("llm_monthly_limit_usd: -1\n", "llm_monthly_limit_usd must be an amount in USD"),
    ("providers:\n  oxylabs:\n    budget: 5\n", "unknown setting 'providers'"),
    ("tasks:\n  analyse_page:\n    budget: 5\n", "use llm_monthly_limit_usd"),
    ("tasks:\n  analyse_everything: {}\n", "unknown tasks entry 'analyse_everything'"),
    ("tasks: 3\n", "tasks must be a mapping"),
    ("- a list\n", "expected a mapping"),
    ("redirects: first\n", "redirects must be a mapping"),
    ("redirects:\n  robots: false\n", "unknown redirects entry 'robots'"),
    ("redirects:\n  proxy: off\n", "redirects.proxy must be one of never, fallback, first"),
    ("scraper:\n  obey_robots: 'no'\n", "scraper.obey_robots must be true or false"),
    ("scraper:\n  routes: [direct]\n", "use scraper.proxy"),
    ("scraper:\n  site_methods: oxylabs\n", "scraper.site_methods must be a mapping"),
    ("scraper:\n  site_methods: {redit: oxylabs}\n", "unknown scraper.site_methods entry 'redit'"),
    ("scraper:\n  site_methods: {reddit: on}\n", "scraper.site_methods.reddit must be one of oxylabs, off"),
    ("scraper:\n  domain_routes: {hard.example: js}\n", "scraper.domain_routes must map each domain to one of direct"),
    *[(f"scraper:\n  refetch_days: {v}\n", "scraper.refetch_days must be a whole number of days from 1, or never")
      for v in (0, -7, 2.5, "monthly", "yes", "'30'", "30 days")],
    *[(f"scraper:\n  refetch_domains: {{news.example: {v}}}\n",
       "scraper.refetch_domains.news.example must be a whole number of days from 1, or never")
      for v in (0, 2.5, "weekly", "null")],
    ("scraper:\n  refetch_domains: 7\n", "scraper.refetch_domains must map each domain"),
    *[(f"scraper:\n  refetch_domains: {{{d}: 7}}\n", "is not a domain in small letters, without www.") for d in
      ("www.news.example", "News.example", "'https://news.example/'", "news")],
    ("domain_types: [dealer]\n", "domain_types must be a mapping"),
    ("domain_types:\n  dealer: commerce\n", "domain_types.dealer must be a mapping of group"),
    ("domain_types:\n  dealer: {groups: commerce}\n", "domain_types.dealer must be a mapping of group"),
    ("domain_types:\n  dealer: {role: reseller}\n", "domain_types.dealer needs a group"),
    ("domain_types:\n  dealer: {group: commerce, role: shop}\n", "domain_types.dealer.role must be one of official"),
    ("domain_types:\n  dealer: {group: ours}\n", "'ours' is no group"),
    ("domain_types:\n  dealer: {group: our_other_brands}\n", "'our_other_brands' is no group"),
    ("domain_types:\n  dealer: {group: our other brands}\n", "'our other brands' is no group"),
    ("domain_types:\n  Bike Shop: {group: commerce}\n", "a type is a lower-case word"),
    ("domain_types:\n  forum: {group: talk, role: social}\n", "the role of this type is its name"),
    ("domain_types:\n  unclassified: {group: rest}\n", "unclassified is the core's"),
    ("page_words:\n  product_words: [bikes]\n", "unknown page_words entry 'product_words'"),
    ("page_words:\n  product_paths: bikes\n", "page_words.product_paths must be a list"),
    ("page_words:\n  product_paths: ['bikes?']\n", "is not a word of an address"),
    ("page_words:\n  product_schemas: [vehicle]\n", "is not a schema.org type"),
    ("page_words:\n  listing_nouns: [on]\n", "True is not a word or two"),
    ("schedule: 7\n", "schedule must be a mapping"),
    *[(f"schedule:\n  every: {v}\n", "schedule.every must be a whole number of hours or days, at least 1 hour, with its "
                                      "unit: 6 hours, 7 days") for v in ("30 minutes", 0, 7, "0 days", "weekly", "null")],
    *[(f"schedule:\n  start: {v}\n", "schedule.start must be a date and time, UTC unless it says otherwise: 2027-01-04T")
      for v in ("2027-01-04", "monday", 5)],
    ("schedule:\n  collect_every_s: 604800\n", "schedule.collect_every_s is not a setting: use schedule.every, a number "
                                               "of hours or days (every: 7 days)"),
    ("scraper:\n  site_methods: {youtube: oxylab}\n", "scraper.site_methods.youtube must be one of oxylabs, off"),
    ("locations: [GB, DE]\n", "locations takes one country: the figures would add up several"),
    ("locations: US\n", "locations"),
    ("locations: [usa]\n", "locations"),
    ("locations: []\n", "locations"),
    ("engines: [chatgpt, gemni]\n", "unknown engine 'gemni' (known: "),
    ("engines: chatgpt\n", "engines"),
    ("engines: []\n", "engines"),
    ("scraper:\n  user_agent: x\n", "unknown scraper entry 'user_agent'"),
    ("scraper:\n  timeout_s: 0\n", "scraper.timeout_s must be a number above 0"),
    ("scraper:\n  max_bytes: 1.5\n", "scraper.max_bytes must be a whole number"),
    ("tick:\n  llm_drain_s: -1\n", "tick.llm_drain_s must be a number, 0 or more"),
    ("tasks:\n  analyse_page:\n    priority: 1\n", "unknown tasks.analyse_page entry 'priority'"),
    ("scraper:\n  workers: many\n", "scraper.workers"),
    ("schedule:\n  weekday: monday\n", "unknown schedule entry 'weekday'"),
    ("scraper:\n  since: last week\n", "scraper.since"),
    ("tasks:\n  analyse_page:\n    mode: slow\n", "tasks.analyse_page.mode"),
    ("tasks:\n  analyse_page:\n    max_attempts: 0\n", "tasks.analyse_page.max_attempts"),
    ("tasks:\n  analyse_answer:\n    batch_models: [unpriced]\n", "unpriced"),
])
def test_a_bad_setting_is_named_and_keeps_the_cores_value(tmp_path, text, message):
    target = settings()
    found = problems(tmp_path, text, target)
    assert len(found) == 1 and message in found[0], found
    assert target == settings()


def test_when_pages_are_fetched_again(tmp_path):
    target = settings()
    assert (target["SCRAPER"]["refetch_days"], target["SCRAPER"]["refetch_domains"]) == (None, {})   # never
    assert not problems(tmp_path, "scraper:\n  refetch_days: 30\n  refetch_domains: {news.example: 7, "
                                  "archive.example: never}\n", target)
    assert target["SCRAPER"]["refetch_days"] == 30
    assert target["SCRAPER"]["refetch_domains"] == {"news.example": 7, "archive.example": "never"}
    for never in ("", "never", "null"):
        assert not problems(tmp_path, f"scraper:\n  refetch_days: {never}\n", target)
        assert config.refetch_after(target["SCRAPER"]["refetch_days"]) is None


def test_fractions_of_a_second(tmp_path):
    target = settings()
    assert not problems(tmp_path, "scraper: {timeout_s: 7.5, oxylabs_timeout_s: 0.5}\n"
                                  "llm_sync: {rate_waits: [0.5, 2]}\ntick: {time_budget_s: 90.5}\n"
                                  "tasks:\n  analyse_page: {backoff_s: 0.5}\n", target)
    assert target["SCRAPER"]["timeout_s"] == 7.5 and target["LLM_SYNC"]["rate_waits"] == [0.5, 2]
    assert target["TASKS"]["analyse_page"]["backoff_s"] == 0.5


def test_every_problem_is_returned_and_the_good_settings_applied(tmp_path):
    target = settings()
    found = problems(tmp_path, "location: [GB]\nengines: [gemni, chatgtp]\nllm_monthly_limit_usd: 7\n"
                               "redirects: {robots: false, proxy: off}\n", target)
    assert len(found) == 5, found
    assert target == {**settings(), "LLM_MONTHLY_LIMIT_USD": 7}


@pytest.mark.parametrize("script", ["tick.py", "app.py", "scraper.py"])
def test_a_service_stops_at_its_start_naming_every_problem(tmp_path, script):
    write(tmp_path, "location: [GB]\nengines: [gemni]\n")
    run = subprocess.run([sys.executable, f"{SRC}/{script}"], capture_output=True, text=True, timeout=60,
                         env={**os.environ, "GEO_CONFIG_DIR": str(tmp_path), "GEO_DATA_DIR": str(tmp_path / "data"),
                              "DATABASE_URL": ""})
    assert run.returncode == 1
    error = run.stderr[run.stderr.rindex("SettingsError"):]
    assert "unknown setting 'location'" in error and "unknown engine 'gemni'" in error


@pytest.mark.parametrize("start", ["2027-01-04T17:45:00+00:00", "2027-01-04 17:45:00", "'2027-01-04 17:45'",
                                   "2027-01-04T18:45:00+01:00"])
def test_the_schedule_takes_an_interval_and_a_start(tmp_path, start):
    target = settings()
    assert not problems(tmp_path, "schedule:\n  every: 36 hours\n", target)
    assert target["SCHEDULE"] == {"every": "36 hours", "start": None}
    assert not problems(tmp_path, f"schedule:\n  start: {start}\n", target)
    assert config.moment(target["SCHEDULE"]["start"]).isoformat() == "2027-01-04T17:45:00+00:00"
    assert not problems(tmp_path, "schedule:\n  start: null\n", target)


def test_site_methods_merge_site_by_site(tmp_path):
    target = settings()
    assert target["SCRAPER"]["site_methods"] == {"youtube": "oxylabs", "reddit": "off"}
    config.apply_settings(write(tmp_path, "scraper:\n  site_methods: {reddit: oxylabs}\n"), target)
    assert target["SCRAPER"]["site_methods"] == {"youtube": "oxylabs", "reddit": "oxylabs"}
    config.apply_settings(write(tmp_path, "scraper:\n  site_methods: {youtube: off}\n"), target)
    assert target["SCRAPER"]["site_methods"]["youtube"] is False                       # YAML's reading of a bare off


def test_the_azure_limit_is_an_amount_or_none(tmp_path):
    assert config.LLM_MONTHLY_LIMIT_USD is None                  # the core sets none
    target = settings()
    config.apply_settings(write(tmp_path, "llm_monthly_limit_usd: 7.5\n"), target)
    assert target["LLM_MONTHLY_LIMIT_USD"] == 7.5
    config.apply_settings(write(tmp_path, "llm_monthly_limit_usd: null\n"), target)
    assert target["LLM_MONTHLY_LIMIT_USD"] is None


def test_the_default_perspective_is_a_name_or_null(tmp_path):
    target = settings()
    config.apply_settings(write(tmp_path, "perspective: River Cabins\n"), target)
    assert target["PERSPECTIVE"] == "River Cabins"
    config.apply_settings(write(tmp_path, "perspective: null\n"), target)
    assert target["PERSPECTIVE"] is None
    assert settings()["PERSPECTIVE"] is None                     # unset: our brands as one
    for text in ("perspective: [River Cabins]\n", "perspective: 3\n", "perspective: ''\n"):
        assert "perspective must be one of our brands" in problems(tmp_path, text)[0]


def test_an_empty_config_folder_gives_empty_tables(tmp_path, monkeypatch):
    empty = tmp_path / "config"
    empty.mkdir()
    for name, file in [("BRANDS_FILE", "brands.json"), ("PROMPTS_FILE", "prompts.csv"),
                       ("DOMAIN_TYPES_FILE", "domain_types.csv")]:
        monkeypatch.setattr(config, name, empty / file)
    monkeypatch.setattr(config, "ANALYSES_DIR", empty / "analyses")
    con = db.connect(tmp_path / "t.db")
    db.seed(con)
    assert analyse.sync_definitions(con, config.ANALYSES_DIR) == {}
    for table in ("brands", "prompts", "domain_labels", "analyses"):
        assert con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
    assert ct.setting(con, "scheduler") == {"enabled": False}
    assert ct.setting(con, "main_analysis") is None
    assert definitions.load_all(empty / "analyses") == {}
    con.close()
