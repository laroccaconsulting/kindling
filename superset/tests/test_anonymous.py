"""What an anonymous visitor can and can't do in Suture's Superset, against a running instance.

    SUPERSET_URL=http://localhost:8088 uv run pytest superset/tests
    SUPERSET_URL=https://superset.suture.<domain> uv run pytest superset/tests   # the hosted demo

Anonymous visitors get the view-only Public role (superset/public_role.py) and the warehouse
connection has DuckDB's external access off (superset/import_assets.py). These probes check both
from the outside: dashboards and their chart data load, and nothing else does. Write attempts send
a valid CSRF token, so a refusal means missing permission, not a missing token. A probe that
unexpectedly succeeds may leave a chart or dashboard named "anonymous probe" behind: delete it, and
fix the role. Skipped unless SUPERSET_URL is set.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterator
from typing import Any

import httpx
import pytest

BASE = os.environ.get("SUPERSET_URL", "").rstrip("/")
pytestmark = pytest.mark.skipif(not BASE, reason="SUPERSET_URL is not set")
REFUSED = (401, 403)


@pytest.fixture(scope="module")
def client() -> Iterator[httpx.Client]:
    with httpx.Client(base_url=BASE, timeout=60, follow_redirects=False) as c:
        yield c


@pytest.fixture(scope="module")
def csrf(client: httpx.Client) -> str:
    """The CSRF token from the login form, with its session cookie kept in the client."""
    r = client.get("/login/")
    assert r.status_code == 200
    m = re.search(r'name="csrf_token"[^>]*value="([^"]+)"', r.text)
    assert m, "no CSRF token in /login/"
    return m[1]


@pytest.fixture(scope="module")
def dashboard_id(client: httpx.Client) -> int:
    r = client.get("/api/v1/dashboard/")
    assert r.status_code == 200, "anonymous visitors should be able to list dashboards"
    ids = [d["id"] for d in r.json()["result"]]
    assert ids, "no dashboards visible anonymously; are Suture's assets imported?"
    return int(ids[0])


@pytest.fixture(scope="module")
def dataset_id(client: httpx.Client, dashboard_id: int) -> int:
    r = client.get(f"/api/v1/dashboard/{dashboard_id}/datasets")
    assert r.status_code == 200
    return int(r.json()["result"][0]["id"])


def chart_data(
    client: httpx.Client, csrf: str, dataset_id: int, sql: str, result_format: str = "json"
) -> httpx.Response:
    """Ask the chart-data API for one custom SQL metric, as a chart on a dashboard would."""
    body: dict[str, Any] = {
        "datasource": {"id": dataset_id, "type": "table"},
        "force": True,
        "queries": [
            {
                "columns": [],
                "metrics": [{"expressionType": "SQL", "sqlExpression": sql, "label": "probe"}],
                "row_limit": 1,
            }
        ],
        "result_format": result_format,
        "result_type": "full",
    }
    return client.post("/api/v1/chart/data", json=body, headers={"X-CSRFToken": csrf})


def probe_value(r: httpx.Response) -> Any:
    assert r.status_code == 200, r.text[:300]
    return r.json()["result"][0]["data"][0]["probe"]


# --- What should work ---------------------------------------------------------------------------


def test_dashboards_and_their_chart_data_load(client: httpx.Client, csrf: str, dataset_id: int) -> None:
    assert probe_value(chart_data(client, csrf, dataset_id, "COUNT(*)")) >= 0


# --- What shouldn't -----------------------------------------------------------------------------


@pytest.mark.parametrize("path", ["/explore/", "/sqllab/", "/superset/welcome/"])
def test_editing_pages_send_you_to_log_in(client: httpx.Client, path: str) -> None:
    r = client.get(path)
    assert r.status_code in (302, 303), f"{path}: {r.status_code}"
    assert "/login" in r.headers["location"]


# Chart definitions stay readable (can_read Chart): dashboards need them.
@pytest.mark.parametrize("path", ["/api/v1/database/", "/api/v1/dataset/", "/api/v1/query/"])
def test_metadata_apis_are_closed(client: httpx.Client, path: str) -> None:
    assert client.get(path).status_code in REFUSED


def test_writes_are_refused(client: httpx.Client, csrf: str, dashboard_id: int, dataset_id: int) -> None:
    h = {"X-CSRFToken": csrf}
    chart = {
        "slice_name": "anonymous probe",
        "viz_type": "table",
        "datasource_id": dataset_id,
        "datasource_type": "table",
    }
    attempts = {
        "create chart": client.post("/api/v1/chart/", json=chart, headers=h),
        "create dashboard": client.post(
            "/api/v1/dashboard/", json={"dashboard_title": "anonymous probe"}, headers=h
        ),
        "edit dashboard": client.put(
            f"/api/v1/dashboard/{dashboard_id}", json={"dashboard_title": "anonymous probe"}, headers=h
        ),
        "delete dashboard": client.delete(f"/api/v1/dashboard/{dashboard_id}", headers=h),
        "run SQL Lab": client.post(
            "/api/v1/sqllab/execute/", json={"database_id": 1, "sql": "SELECT 1"}, headers=h
        ),
    }
    allowed = {k: r.status_code for k, r in attempts.items() if r.status_code not in REFUSED}
    assert not allowed, f"anonymous writes not refused: {allowed}"


def test_csv_export_is_refused(client: httpx.Client, csrf: str, dataset_id: int) -> None:
    assert chart_data(client, csrf, dataset_id, "COUNT(*)", "csv").status_code in REFUSED


def test_duckdb_external_access_is_off(client: httpx.Client, csrf: str, dataset_id: int) -> None:
    value = probe_value(chart_data(client, csrf, dataset_id, "current_setting('enable_external_access')"))
    assert value in (False, "false"), value


@pytest.mark.parametrize(
    "sql",
    [
        "MAX(read_text('/etc/passwd')[1].content)",
        "MAX(length(read_csv('/etc/passwd')))",
        # Superset refuses subqueries that read a table (ALLOW_ADHOC_SUBQUERY is off), so a
        # visitor can't reach tables or settings beyond the chart's own dataset.
        "MAX((SELECT COUNT(*) FROM fhir.patient))",
        "MAX((SELECT COUNT(*) FROM duckdb_settings()))",
    ],
)
def test_chart_sql_cannot_read_files_or_other_tables(
    client: httpx.Client, csrf: str, dataset_id: int, sql: str
) -> None:
    r = chart_data(client, csrf, dataset_id, sql)
    assert r.status_code != 200 or "root:" not in r.text, f"{sql} returned data"
    assert r.status_code != 200, f"{sql} was accepted: {r.text[:200]}"
