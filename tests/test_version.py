"""The core's version (config.core_version()): where it comes from, what the image is built with, and where it shows:
the tick's heartbeat, the Pipeline page, the MCP server. Run with: .venv/bin/pytest"""
import json
import re
import subprocess
from pathlib import Path

import pytest
from tool_calls import call

import config
import mcp_server
import tick
from operations import status as ops
from storage import config_tables, db

ROOT = Path(__file__).parent.parent


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.delenv("GEO_CORE_VERSION", raising=False)
    config.core_version.cache_clear()
    yield
    config.core_version.cache_clear()


def run_as(monkeypatch, version):
    monkeypatch.setenv("GEO_CORE_VERSION", version)
    config.core_version.cache_clear()


def repository(folder, tag):
    folder.mkdir(parents=True, exist_ok=True)
    for args in (["init", "-q"], ["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q",
                                  "--allow-empty", "-m", "one"], ["tag", tag]):
        subprocess.run(["git", "-C", str(folder), *args], check=True, capture_output=True)
    return folder


def test_the_image_says_its_version(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "ROOT", repository(tmp_path / "core", "v0.1.0"))
    run_as(monkeypatch, "v1.2.3")
    assert config.core_version() == "v1.2.3"


def test_a_checkout_is_described_by_its_own_repository(monkeypatch, tmp_path):
    core = repository(tmp_path / "core", "v0.1.0")
    monkeypatch.setattr(config, "ROOT", core)
    monkeypatch.setenv("GEO_CORE_VERSION", "")                        # an image built without a version
    monkeypatch.setenv("GIT_DIR", str(repository(tmp_path / "instance", "v9.9.9") / ".git"))      # as in a git hook
    assert config.core_version() == "v0.1.0"
    monkeypatch.setattr(config, "ROOT", tmp_path)                     # read once per process
    assert config.core_version() == "v0.1.0"


def test_without_either_it_is_unreleased(monkeypatch, tmp_path):
    instance = repository(tmp_path / "instance", "v9.9.9")
    monkeypatch.setattr(config, "ROOT", instance / "core")            # a copy of the code inside another repository
    (instance / "core").mkdir()
    assert config.core_version() == "unreleased"


@pytest.mark.parametrize("error", [FileNotFoundError("git"), subprocess.TimeoutExpired("git", 5)])
def test_a_missing_or_stuck_git_raises_nothing(monkeypatch, tmp_path, error):
    monkeypatch.setattr(config, "ROOT", repository(tmp_path / "core", "v0.1.0"))

    def refuse(*args, **kwargs):
        raise error
    monkeypatch.setattr(config.subprocess, "run", refuse)
    assert config.core_version() == "unreleased"


def test_the_image_is_built_with_the_released_tag():
    docker = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    release = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    arg = re.search(r"build-args: (\w+)=\$\{\{ github\.ref_name \}\}", release).group(1)
    assert re.search(rf'^COPY src/ src/$.*^ARG {arg}=""\nENV GEO_CORE_VERSION=\${arg}$', docker, re.M | re.S)


# ---- Where it shows --------------------------------------------------------------------------------------------------

@pytest.fixture
def con(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATABASE_URL", None)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "geo.db")
    monkeypatch.setenv("RAILWAY_GIT_COMMIT_SHA", "abcdef0123456")
    c = db.connect()
    db.seed(c)
    yield c
    c.close()


def pipeline():
    """What the Pipeline page says of the version: (its captions, its warnings)."""
    from streamlit.testing.v1 import AppTest

    def page():
        from dashboard.views import pipeline
        pipeline.render()
    at = AppTest.from_function(page, default_timeout=30).run()
    assert not at.exception
    return tuple([x.value for x in kind if x.value.startswith("Core version")] for kind in (at.caption, at.warning))


def tick_check(con):
    return next(c["detail"] for c in ops.checks(con) if c["check"].startswith("Tick service is running"))


def test_the_pipeline_page_shows_both_services(con, monkeypatch):
    run_as(monkeypatch, "v1.2.3")
    assert pipeline() == (["Core version: v1.2.3 (the settings app's; no tick yet)."], [])
    tick.heartbeat(con, True)
    beat = config_tables.heartbeat(con)
    assert (beat["core_version"], beat["commit"]) == ("v1.2.3", "abcdef0123456")
    assert "core v1.2.3, instance commit abcdef0" in tick_check(con)
    assert pipeline() == (["Core version: v1.2.3."], [])

    run_as(monkeypatch, "v1.3.0")                                     # the settings app alone was deployed
    assert "core v1.2.3" in tick_check(con)
    assert pipeline() == ([], ["Core version: v1.3.0 on the settings app, v1.2.3 on the tick service: the two services "
                               "run different versions."])


def test_an_older_heartbeat_reads_unknown(con, monkeypatch):
    run_as(monkeypatch, "v1.2.3")
    tick.heartbeat(con, True)
    beat = config_tables.heartbeat(con)
    del beat["core_version"]
    con.execute("UPDATE scheduler_state SET version = ? WHERE task = 'tick_heartbeat'", (json.dumps(beat),))
    con.commit()
    assert "core unknown, instance commit abcdef0" in tick_check(con)
    assert pipeline() == (["Core version: v1.2.3 on the settings app, unknown on the tick service."], [])


def test_the_mcp_server_says_it(con, monkeypatch, capsys):
    run_as(monkeypatch, "v1.2.3")
    assert call(con, "get_overview")["core_version"] == "v1.2.3"
    monkeypatch.setenv("mcp_database_url", "")
    mcp_server.check(http=True)
    assert "; core v1.2.3, instance commit abcdef0" in capsys.readouterr().err
    monkeypatch.delenv("RAILWAY_GIT_COMMIT_SHA")
    assert mcp_server.code() == "core v1.2.3"
