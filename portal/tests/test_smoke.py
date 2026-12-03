"""Browser smoke test of every portal page, against a running stack.

    uv sync --group portal && uv run playwright install chromium
    PORTAL_URL=http://localhost:8000 uv run pytest portal/tests

Each page has to load with no errors from the portal itself (console errors, uncaught exceptions,
failed same-origin requests), show its heading, and fit a phone screen without horizontal
scrolling, in light and dark mode. Messages from other origins (Superset in the dashboard's
iframe) are not the portal's and are ignored.

PORTAL_EXPECT says what the build should contain: "ecqm" (the default in CI with a UMLS key)
requires the CQL measures, "data" requires `kindling portal` output, and "none" only checks that
pages degrade cleanly.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from collections.abc import Iterator
from typing import Any

import pytest
from playwright.sync_api import Browser, Page, sync_playwright

BASE = os.environ.get("PORTAL_URL", "http://localhost:8000").rstrip("/")
EXPECT = os.environ.get("PORTAL_EXPECT", "data")


def get(path: str) -> Any:
    try:
        with urllib.request.urlopen(f"{BASE}/{path}", timeout=30) as r:
            return json.load(r)
    except (urllib.error.URLError, ValueError):
        return None


def pages() -> list[str]:
    patients = get("data/patients.json") or []
    measures = (get("data/measures.json") or {}).get("cql", [])
    # The patient reached furthest in the most measures has the richest page.
    pid = (
        max(patients, key=lambda p: sum(v is not None for v in p["cql"].values()))["id"] if patients else None
    )
    if pid is None:
        entry = ((get("fhir/Patient?_count=1&_elements=id") or {}).get("entry") or [{}])[0]
        pid = entry.get("resource", {}).get("id", "unknown")
    found = [
        "index.html",
        "patients.html",
        f"patient.html?id={pid}",
        "measures.html",
        *(f"measure.html?id={m['key']}" for m in measures),
        "dashboards.html",
    ]
    if not measures:
        found.insert(-1, "measure.html?id=CMS165")  # no results: the page must say so cleanly
    return found


@pytest.fixture(scope="session")
def browser() -> Iterator[Browser]:
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        yield b
        b.close()


def test_build_data_matches_expectation() -> None:
    build = get("data/build.json")
    if EXPECT == "none":
        return
    assert build, f"{BASE}/data/build.json is missing; run `kindling portal`"
    assert get("data/patients.json"), "patients.json is empty"
    if EXPECT == "ecqm":
        assert (get("data/measures.json") or {}).get("cql"), "no CQL measures in measures.json"


def test_vsac_content_is_not_served() -> None:
    for path in ("data/../ecqm/valuesets/", "data/ecqm/valuesets/"):
        try:
            with urllib.request.urlopen(f"{BASE}/{path}", timeout=30) as r:
                assert r.status != 200 or "expansion" not in r.read().decode(errors="ignore")
        except urllib.error.HTTPError:
            pass


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("path", pages())
def test_page(browser: Browser, path: str, scheme: str) -> None:
    ctx = browser.new_context(viewport={"width": 390, "height": 844}, color_scheme=scheme)
    page: Page = ctx.new_page()
    errors: list[str] = []
    no_cql = not (get("data/measures.json") or {}).get("cql")

    def expected_404(url: str) -> bool:
        """Missing build data, or a measure with no CQL results, 404 by design; the page says so."""
        return (EXPECT == "none" and "/data/" in url) or (no_cql and "/data/measures/" in url)

    def on_console(m: Any) -> None:
        url = m.location.get("url") or BASE
        if m.type != "error" or not url.startswith(BASE):
            return
        if m.text.startswith("Failed to load resource") and expected_404(url):
            return
        errors.append(f"console: {m.text} ({url})")

    page.on("console", on_console)
    page.on("pageerror", lambda e: errors.append(f"uncaught: {e}"))
    page.on("requestfailed", lambda r: r.url.startswith(BASE) and errors.append(f"failed: {r.url}"))
    page.on(
        "response",
        lambda r: (
            r.url.startswith(BASE)
            and r.status >= 400
            and not (r.status == 404 and expected_404(r.url))
            and errors.append(f"HTTP {r.status}: {r.url}")
        ),
    )
    page.goto(f"{BASE}/{path}", wait_until="networkidle")
    try:
        assert page.locator("h1").first.inner_text().strip(), "no heading"
        assert page.locator(".topbar").count() == 1 and page.locator(".strip").count() == 1, "no shell"
        assert "Loading…" not in page.locator("main").inner_text(), "still loading"
        if EXPECT == "none" and not path.startswith(("index", "dashboards")):
            assert "kindling portal" in page.locator("main").inner_text(), (
                "no notice about missing build data"
            )
        overflow = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
        assert overflow <= 0, f"scrolls sideways by {overflow}px at phone width"
        if scheme == "dark":
            bg = page.evaluate("getComputedStyle(document.body).backgroundColor")
            assert bg == "rgb(22, 20, 18)", f"dark mode not applied (body background {bg})"
        assert not errors, "\n".join(errors)
    finally:
        ctx.close()
