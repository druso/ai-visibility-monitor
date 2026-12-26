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
                                          "provider_prices:\n  oxylabs:\n    chatgpt: 0.002\n"
                                          "tasks:\n  analyse_answer:\n    batch_models: [my-batch]\n"
                                          "llm_prices:\n  my-batch: {input: 1, output: 2}\n"), target)
    assert target["LOCATIONS"] == ["GB", "DE"]
    assert target["PROVIDER_PRICES"] == {**config.PROVIDER_PRICES,
                                         "oxylabs": {**config.PROVIDER_PRICES["oxylabs"], "chatgpt": 0.002}}
    assert target["TASKS"]["analyse_answer"]["batch_models"] == ["my-batch"]
    assert target["TASKS"]["analyse_answer"]["max_attempts"] == config.TASKS["analyse_answer"]["max_attempts"]
    assert target["LLM_PRICES"]["my-batch"] == {"input": 1, "output": 2}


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
    *[(f"schedule:\n  collect_every_s: {v}\n", "schedule.collect_every_s must be whole days in seconds, 1 to 60 days")
      for v in (43_200, 129_600, 0, -86_400, 61 * 86_400, "weekly", "true")],   # half a day, a day and a half, ...
    ("scraper:\n  site_methods: {youtube: oxylab}\n", "scraper.site_methods.youtube must be one of oxylabs, off"),
])
def test_unknown_names_stop_the_start(tmp_path, text, message):
    with pytest.raises(config.SettingsError, match=message):
        config.apply_settings(write(tmp_path, text), settings())


@pytest.mark.parametrize("days", [1, 7, 60])
def test_the_collection_interval_is_whole_days(tmp_path, days):
    target = settings()
    config.apply_settings(write(tmp_path, f"schedule:\n  collect_every_s: {days * 86_400}\n"), target)
    assert target["SCHEDULE"]["collect_every_s"] == days * 86_400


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
