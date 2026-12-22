"""The Django server serves the built web UI beside /api (SPEC §3.10, H10-6a)."""

from __future__ import annotations

from pathlib import Path

import pytest
from django.conf import LazySettings as SettingsWrapper
from django.test import Client

from literate_server.config import DEFAULT_WEB_DIR
from literate_server.web import IMMUTABLE, NOT_BUILT, REVALIDATE

pytestmark = pytest.mark.postgres  # Django is set up only with a database (tests/conftest.py)

INDEX = "<!doctype html><title>Literate</title>"
SCRIPT = "console.log('ui')"


@pytest.fixture
def build(tmp_path: Path, settings: SettingsWrapper) -> Path:
    """A built web UI: index.html, a hashed asset and a file at the root."""
    root = tmp_path / "dist"
    (root / "assets").mkdir(parents=True)
    (root / "index.html").write_text(INDEX, encoding="utf-8")
    (root / "assets" / "index-AbC123.js").write_text(SCRIPT, encoding="utf-8")
    (root / "favicon.svg").write_text("<svg/>", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("not part of the build", encoding="utf-8")
    settings.LITERATE_WEB_DIR = root
    return root


def test_the_web_dir_defaults_to_the_checkouts_build() -> None:
    assert Path(__file__).resolve().parents[2] / "web" / "dist" == DEFAULT_WEB_DIR


@pytest.mark.parametrize("path", ["/", "/projects/demo", "/health"])
def test_a_page_of_the_ui_answers_index_html_revalidated(
    client: Client, build: Path, path: str
) -> None:
    response = client.get(path)
    assert response.status_code == 200
    assert response.content.decode() == INDEX
    assert response["Content-Type"] == "text/html; charset=utf-8"
    assert response["Cache-Control"] == REVALIDATE


def test_a_hashed_asset_is_cached_for_a_year(client: Client, build: Path) -> None:
    response = client.get("/assets/index-AbC123.js")
    assert response.status_code == 200
    assert response.content.decode() == SCRIPT
    assert response["Content-Type"] == "text/javascript; charset=utf-8"
    assert response["Cache-Control"] == IMMUTABLE


def test_another_file_of_the_build_is_revalidated(client: Client, build: Path) -> None:
    response = client.get("/favicon.svg")
    assert response.status_code == 200
    assert response["Content-Type"] == "image/svg+xml"
    assert response["Cache-Control"] == REVALIDATE


def test_an_unchanged_file_answers_304(client: Client, build: Path) -> None:
    etag = client.get("/").headers["ETag"]
    again = client.get("/", headers={"If-None-Match": etag})
    assert again.status_code == 304
    assert again.content == b""


@pytest.mark.parametrize(
    "path",
    ["/assets/gone-123.js", "/assets/page", "/robots.txt", "/../secret.txt", "/%2e%2e/secret.txt"],
)
def test_a_missing_file_or_one_outside_the_build_is_404(
    client: Client, build: Path, path: str
) -> None:
    response = client.get(path)
    assert response.status_code == 404
    assert b"not part of the build" not in response.content


def test_an_unknown_api_path_is_still_a_json_404(client: Client, build: Path) -> None:
    response = client.get("/api/nothing-here")
    assert response.status_code == 404
    assert response.json() == {"detail": "Not Found"}


def test_only_get_and_head_reach_the_ui(client: Client, build: Path) -> None:
    assert client.head("/").status_code == 200
    response = client.post("/")
    assert response.status_code == 405
    assert response["Allow"] == "GET, HEAD"


def test_without_a_build_a_page_says_how_to_build_it(
    client: Client, tmp_path: Path, settings: SettingsWrapper
) -> None:
    settings.LITERATE_WEB_DIR = tmp_path / "no-build"
    response = client.get("/")
    assert response.status_code == 404
    assert response.content.decode() == NOT_BUILT
