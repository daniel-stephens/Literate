"""The deployment kit's files keep the rules of SPEC §3.10 (issue #516, H11-1).

These read the compose files and the Caddyfile as text: nothing here starts Docker.
"""

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
STACKS = {"staging": "compose.staging.yaml", "prod": "compose.prod.yaml"}


def _compose(path: str) -> dict[str, Any]:
    loaded = yaml.safe_load((ROOT / path).read_text())
    assert isinstance(loaded, dict)
    return loaded


@pytest.mark.parametrize("env", STACKS)
def test_a_stack_publishes_no_host_port(env: str) -> None:
    services = _compose(STACKS[env])["services"]
    assert set(services) == {"db", "redis", "migrate", "web", "worker"}
    assert [name for name, service in services.items() if "ports" in service] == []


def test_only_caddy_listens_and_only_on_80_and_443() -> None:
    services = _compose("deploy/caddy/compose.yaml")["services"]
    assert list(services) == ["caddy"]
    assert services["caddy"]["ports"] == ["80:80", "443:443", "443:443/udp"]


def test_staging_and_production_share_nothing_but_the_proxy_network() -> None:
    staging, prod = _compose(STACKS["staging"]), _compose(STACKS["prod"])
    assert staging["name"] == "literate-staging"
    assert prod["name"] == "literate-prod"
    for stack in (staging, prod):
        # volumes without a fixed name belong to the compose project, so each stack has its own
        assert stack["volumes"] == {"db-data": None, "redis-data": None, "files": None}
        assert stack["networks"] == {"proxy": {"external": True, "name": "literate-proxy"}}
        for name in ("db", "redis", "migrate", "worker"):
            assert "networks" not in stack["services"][name], name  # only web meets the proxy
    aliases = [
        stack["services"]["web"]["networks"]["proxy"]["aliases"] for stack in (staging, prod)
    ]
    assert aliases == [["literate-staging-web"], ["literate-prod-web"]]
    assert staging["x-app"]["environment"]["LITERATE_ENV"] == "staging"
    assert prod["x-app"]["environment"]["LITERATE_ENV"] == "production"


@pytest.mark.parametrize("env", STACKS)
def test_the_env_file_reaches_web_and_worker_and_no_secret_has_a_default(env: str) -> None:
    text = (ROOT / STACKS[env]).read_text()
    stack = _compose(STACKS[env])
    assert stack["x-app"]["env_file"] == [f"${{LITERATE_ENV_FILE:-.env.{env}}}"]
    for name in ("web", "worker", "migrate"):
        assert stack["services"][name]["env_file"] == stack["x-app"]["env_file"], name
    # the database password must be given: no fallback value is written in the file
    assert (
        re.findall(r"\$\{POSTGRES_PASSWORD[^}]*\}", text)
        == [f"${{POSTGRES_PASSWORD:?set POSTGRES_PASSWORD in .env.{env}}}"] * 2
    )
    assert "DJANGO_SECRET_KEY" not in text


@pytest.mark.parametrize("path", [*STACKS.values(), "deploy/caddy/compose.yaml"])
def test_every_service_rotates_its_stdout_log(path: str) -> None:
    for name, service in _compose(path)["services"].items():
        assert service["logging"] == {
            "driver": "json-file",
            "options": {"max-size": "10m", "max-file": "5"},
        }, name


def test_staging_is_capped_and_production_is_not() -> None:
    staging = _compose(STACKS["staging"])["services"]
    for name, service in staging.items():
        limits = service["deploy"]["resources"]["limits"]
        assert set(limits) == {"cpus", "memory"}, name
    assert all("deploy" not in service for service in _compose(STACKS["prod"])["services"].values())


@pytest.mark.parametrize("env", STACKS)
def test_the_stack_runs_what_the_dev_stack_runs(env: str) -> None:
    dev = _compose("compose.dev.yaml")["services"]
    services = _compose(STACKS[env])["services"]
    assert services["db"]["image"] == dev["db"]["image"]
    assert services["redis"]["image"] == dev["redis"]["image"]
    assert " ".join(services["migrate"]["command"]) == dev["migrate"]["command"]
    assert services["worker"]["command"] == dev["worker"]["command"]
    assert services["web"]["stop_grace_period"] == "20s"  # more than uvicorn's own 10 s
    assert "--timeout-graceful-shutdown 10" in services["web"]["command"]
    assert "uvicorn literate_server.asgi:application --host 0.0.0.0 --port 8000" in " ".join(
        services["web"]["command"].split()
    )


def test_caddy_routes_both_hosts_and_streams_events() -> None:
    caddyfile = (ROOT / "deploy/caddy/Caddyfile").read_text()
    assert re.search(
        r"^app\.\{\$LITERATE_DOMAIN\} \{\n\timport literate_app literate-prod-web:8000\n\}",
        caddyfile,
        re.MULTILINE,
    )
    assert re.search(
        r"^staging\.\{\$LITERATE_DOMAIN\} \{\n\timport literate_app literate-staging-web:8000\n\}",
        caddyfile,
        re.MULTILINE,
    )
    events = caddyfile[caddyfile.index("handle /api/projects/*/events") :]
    assert "flush_interval -1" in events[: events.index("handle {")]
    assert "auto_https off" not in caddyfile
