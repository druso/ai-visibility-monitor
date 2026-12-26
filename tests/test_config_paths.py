"""Where a run's configuration, data and secrets come from: config.locate() and config.secret()
(docs/configuration.md, "Several instances on one checkout")."""

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

import config

ROOT = Path("/code/core")


def test_no_config_dir_uses_the_core_folders():
    config_dir, instance, data, db, env_files = config.locate({}, ROOT)
    assert (config_dir, instance, data, db) == (ROOT / "config", None, ROOT / "data", ROOT / "data" / "geo.db")
    assert env_files == [ROOT / ".env"]


def test_the_core_config_folder_is_no_instance():
    _, instance, data, _, env_files = config.locate({"GEO_CONFIG_DIR": str(ROOT / "config")}, ROOT)
    assert instance is None and data == ROOT / "data" and env_files == [ROOT / ".env"]


def test_docker_image_is_no_instance():
    _, instance, data, _, env_files = config.locate({"GEO_CONFIG_DIR": "/app/config"}, Path("/app"))
    assert instance is None and data == Path("/app/data") and env_files == [Path("/app/.env")]


def test_an_instance_folder_has_its_own_data_and_env(tmp_path):
    inst = tmp_path / "inst"
    config_dir, instance, data, db, env_files = config.locate({"GEO_CONFIG_DIR": str(inst / "config")}, ROOT)
    assert (config_dir, instance, data, db) == (inst / "config", inst, inst / "data", inst / "data" / "geo.db")
    assert env_files == [inst / ".env", ROOT / ".env"]


def test_data_overrides_still_win(tmp_path):
    env = {"GEO_CONFIG_DIR": str(tmp_path / "inst" / "config"), "GEO_DATA_DIR": str(tmp_path / "scratch")}
    _, _, data, db, _ = config.locate(env, ROOT)
    assert data == tmp_path / "scratch" and db == tmp_path / "scratch" / "geo.db"
    _, _, _, db, _ = config.locate({**env, "GEO_DB": str(tmp_path / "x.db")}, ROOT)
    assert db == tmp_path / "x.db"


@pytest.fixture
def env_files(tmp_path, monkeypatch):
    """An instance .env and a core .env; write(instance=..., core=...) fills them."""
    instance, core = tmp_path / "inst.env", tmp_path / "core.env"
    monkeypatch.setattr(config, "ENV_FILES", [instance, core])
    for name in ["oxylab_key", "OXYLAB_KEY", "DATABASE_URL", "database_url", "mcp_tokens", "MCP_TOKENS",
                 "app_password", "APP_PASSWORD", "admin_password", "ADMIN_PASSWORD"]:
        monkeypatch.delenv(name, raising=False)

    def write(instance_text=None, core_text=None):
        for path, text in [(instance, instance_text), (core, core_text)]:
            if text is not None:
                path.write_text(text)
    return write


def test_the_tests_have_no_secret():
    """tests/conftest.py: whatever the shell and the checkout's .env hold."""
    assert config.ENV_FILES == [] and config.DATABASE_URL is None
    names = re.findall(r"^(\w+)=", (Path(__file__).parents[1] / ".env.example").read_text(encoding="utf-8"), re.M)
    assert {"AZURE_API_KEY", "oxylab_key", "brightdata_key"} <= set(names)
    assert not [name for name in names if config.secret(name)]


def test_environment_wins(env_files, monkeypatch):
    env_files("oxylab_key=inst\n", "oxylab_key=core\n")
    monkeypatch.setenv("oxylab_key", "env")
    assert config.source("oxylab_key") == ("env", "environment")


def test_instance_wins_over_core(env_files):
    env_files("oxylab_key=inst\n", "oxylab_key=core\n")
    assert config.source("oxylab_key") == ("inst", "instance .env")


def test_empty_or_missing_in_the_instance_falls_back(env_files, monkeypatch):
    env_files(core_text="oxylab_key=core\n")
    assert config.source("oxylab_key") == ("core", "core .env")    # no instance file
    env_files("oxylab_key=\n")
    assert config.source("oxylab_key") == ("core", "core .env")    # empty there


def test_off_in_the_instance_switches_a_shared_key_off(env_files):
    env_files("oxylab_key=off\n", "oxylab_key=core\n")
    assert config.source("oxylab_key") == (None, "off (instance .env)")
    assert config.secret("oxylab_key") is None
    env_files("oxylab_key= OFF \n")
    assert config.source("oxylab_key") == (None, "off (instance .env)")      # any case, trimmed


def test_off_in_the_environment_wins(env_files, monkeypatch):
    env_files("oxylab_key=inst\n", "oxylab_key=core\n")
    monkeypatch.setenv("oxylab_key", "Off")
    assert config.source("oxylab_key") == (None, "off (environment)")


def test_off_in_the_core_env(env_files):
    env_files(core_text="oxylab_key=off\n")
    assert config.source("oxylab_key") == (None, "off (core .env)")


def test_upper_case_alias(env_files):
    env_files(core_text="OXYLAB_KEY=core\n")
    assert config.secret("oxylab_key") == "core"


def test_instance_only_never_from_the_core(env_files):
    env_files("", "DATABASE_URL=postgresql://core/db\nmcp_tokens=a:b\n")
    assert config.secret("DATABASE_URL") is None
    assert config.secret("mcp_tokens") is None
    env_files("mcp_tokens=c:d\n")
    assert config.source("mcp_tokens") == ("c:d", "instance .env")


def test_passwords_never_from_the_core_with_an_instance(env_files):
    env_files("", "app_password=core\nadmin_password=core\n")
    assert config.secret("app_password") is None and config.secret("admin_password") is None
    env_files("app_password=inst\n")
    assert config.source("app_password") == ("inst", "instance .env")


def test_instance_only_from_the_core_without_an_instance(tmp_path, monkeypatch):
    core = tmp_path / "core.env"
    core.write_text("mcp_tokens=a:b\n")
    monkeypatch.setattr(config, "ENV_FILES", [core])
    monkeypatch.delenv("mcp_tokens", raising=False)
    assert config.source("mcp_tokens") == ("a:b", "core .env")


def test_where_prints_no_value(tmp_path):
    inst = tmp_path / "inst"
    (inst / "config").mkdir(parents=True)
    (inst / ".env").write_text("oxylab_key=SENTINEL-VALUE-123\nmcp_tokens=SENTINEL-TOKEN-456\nbrightdata_key=off\n")
    env = {**os.environ, "GEO_CONFIG_DIR": str(inst / "config"), "DATABASE_URL": ""}
    env.pop("GEO_DATA_DIR", None)
    out = subprocess.run([sys.executable, str(Path(config.__file__)), "--where"], env=env, capture_output=True,
                         text=True, check=True).stdout
    assert "SENTINEL" not in out
    assert f"instance folder       {inst}" in out and f"data folder           {inst / 'data'}" in out
    assert any(line.split() == ["oxylab_key", "instance", ".env"] for line in out.splitlines())
    assert any(line.split() == ["mcp_tokens", "instance", ".env"] for line in out.splitlines())
    assert any(line.split() == ["brightdata_key", "off", "(instance", ".env)"] for line in out.splitlines())
