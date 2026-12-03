"""`kindling portal` against a small DuckDB warehouse and fake eCQM results."""

from __future__ import annotations

import base64
import json
from datetime import date
from pathlib import Path
from typing import Any

import duckdb
import pytest
from kindling_health import cli, portal
from kindling_health.config import Settings

P1, P2, P3 = "p1", "p2", "p3"
CQL = "library M1 version '1'\nvalueset \"Office Visit\": 'http://cts.nlm.nih.gov/fhir/ValueSet/2.16.1'\n"

MANIFEST = """
measurement_period: {start: "2025-01-01", end: "2025-12-31"}
measures:
  M1:
    title: Measure One
    version: 1.0.000
    tuva: CQM130
    notes:
      - issue: 7
        text: Tuva drops patients who died later.
  M2:
    title: Measure Two
    version: 2.0.000
    tuva: null
"""


def make_warehouse(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(path))
    con.execute("create schema fhir; create schema core; create schema quality_measures")
    con.execute(
        "create table fhir.patient (id varchar, given_name varchar, family_name varchar, gender varchar, "
        "birth_date varchar, deceased_datetime varchar, race_display varchar, city varchar)"
    )
    con.execute(
        "insert into fhir.patient values "
        "('p1', 'Ana761', 'Díaz42', 'female', '1961-04-02', null, 'White', 'Boston'), "
        "('p2', 'Bo12', 'Chen3', 'male', '1990-12-31', '2026-08-15T10:00:00Z', 'Asian', 'Salem'), "
        "('p3', 'Cy', 'Ames', 'male', '2015-06-01', null, 'Black', 'Lynn')"
    )
    con.execute(
        "create table fhir.encounter (id varchar, patient_id varchar, period_start varchar, class_code varchar, "
        "type_display varchar, reason_display varchar, service_provider_name varchar)"
    )
    # p1 has more encounters than the cap, so the newest 50 are kept and the total is real.
    con.execute(
        "insert into fhir.encounter select 'e' || i, 'p1', cast('2020-01-01'::date + cast(i as integer) as varchar), 'AMB', 'Visit', null, 'Clinic' "
        "from range(60) t(i)"
    )
    con.execute(
        "insert into fhir.encounter values ('e-p2', 'p2', '2025-03-01', 'AMB', 'Visit', null, 'Clinic')"
    )
    con.execute(
        "create table fhir.condition (id varchar, patient_id varchar, onset_datetime varchar, code_code varchar, "
        "code_display varchar, clinical_status varchar, abatement_datetime varchar)"
    )
    con.execute(
        "insert into fhir.condition values ('c1', 'p1', '2019-01-01', '59621000', 'Hypertension', 'active', null)"
    )
    con.execute("create table core.patient (person_id varchar, race varchar)")
    con.execute("insert into core.patient values ('p1', 'white'), ('p2', 'asian'), ('p3', 'black')")
    con.execute(
        "create table core.medical_claim (claim_id varchar, claim_line_number int, person_id varchar, "
        "claim_start_date date, claim_type varchar, service_category_2 varchar, hcpcs_code varchar, "
        "paid_amount decimal(28, 2))"
    )
    con.execute(
        "insert into core.medical_claim values ('m1', 1, 'p1', '2025-01-01', 'professional', 'Office', '99213', 100.10), "
        "('m1', 2, 'p1', '2025-01-01', 'professional', 'Office', '81002', 20.05)"
    )
    con.execute(
        "create table core.pharmacy_claim (claim_id varchar, person_id varchar, dispensing_date date, "
        "ndc_description varchar, days_supply int, paid_amount decimal(28, 2))"
    )
    con.execute("insert into core.pharmacy_claim values ('rx1', 'p1', '2025-02-01', 'Lisinopril', 30, 5.00)")
    con.execute("create table core._stg_hidden (x int)")
    con.execute(
        "create table quality_measures.summary_counts (measure_id varchar, measure_name varchar, "
        "denominator_sum int, numerator_sum int, exclusion_sum int, performance_rate decimal(28, 3))"
    )
    con.execute(
        "insert into quality_measures.summary_counts values "
        "('CQM130', 'Documentation of Current Medications', 2, 1, 0, 50.000), "
        "('CQM438', 'Statin Therapy', 0, 0, 0, null)"
    )
    con.execute(
        "create table quality_measures.summary_long (person_id varchar, measure_id varchar, measure_name varchar, "
        "denominator_flag int, numerator_flag int, exclusion_flag int)"
    )
    con.execute(
        "insert into quality_measures.summary_long values "
        "('p1', 'CQM130', 'Documentation of Current Medications', 1, 0, 0), "
        "('p3', 'CQM130', 'Documentation of Current Medications', 1, 1, 0), "
        "('p1', 'CQM438', 'Statin Therapy', 1, 0, 0)"
    )
    con.close()


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    root = tmp_path / "repo"
    (root / "content").mkdir(parents=True)
    (root / "content" / "ecqm.yaml").write_text(MANIFEST)
    (root / "stack").mkdir()
    (root / "stack" / "matrix.yaml").write_text("- name: golden-path-test\n  synthea: 3.4.0\n- name: older\n")
    s = Settings(root=root, data_dir=tmp_path / "data")
    make_warehouse(s.warehouse)
    (s.data / "pipeline-report.json").write_text(
        json.dumps(
            {
                "settings": {
                    "patients": 2,
                    "seed": 42,
                    "state": "Massachusetts",
                    "fhir_url": "http://x/fhir",
                },
                "steps": [{"name": "load", "seconds": 1.5, "detail": {"bundles": 3}}],
            }
        )
    )
    return s


def add_ecqm(s: Settings) -> None:
    ecqm = s.data / "ecqm"
    (ecqm / "reports").mkdir(parents=True)
    (ecqm / "reports" / "M1.json").write_text(
        json.dumps(
            {
                "measure": "M1",
                "period": {"start": "2025-01-01", "end": "2025-12-31"},
                "counts": {"initial-population": 2, "denominator": 2, "numerator": 1},
                "score": 0.5,
                "patients": {
                    "initial-population": [P1, P2],
                    "denominator": [P1, P2],
                    "numerator": [P2],
                },
            }
        )
    )
    (ecqm / "traces" / "M1").mkdir(parents=True)
    (ecqm / "traces" / "M1" / f"{P1}.json").write_text(
        json.dumps(
            {
                "measure": "M1",
                "patient": P1,
                "definitions": [
                    {"name": "Numerator", "population": True, "values": ["false"], "refs": []},
                    {
                        "name": "Qualifying Encounters",
                        "population": False,
                        "values": ["Encounter/e1"],
                        "refs": ["Encounter/e1", "ValueSet/2.16.1"],
                    },
                ],
            }
        )
    )
    (ecqm / "measures").mkdir()
    bundle = {
        "entry": [
            {"resource": {"resourceType": "Measure", "library": ["http://x/Library/M1|1"]}},
            {
                "resource": {
                    "resourceType": "Library",
                    "url": "http://x/Library/M1",
                    "content": [{"contentType": "text/cql", "data": base64.b64encode(CQL.encode()).decode()}],
                }
            },
        ]
    }
    (ecqm / "measures" / "M1.json").write_text(json.dumps(bundle))
    # Expanded VSAC value sets live next to the results; they must never reach the portal.
    (ecqm / "valuesets").mkdir()
    (ecqm / "valuesets" / "2.16.1.json").write_text(
        json.dumps({"expansion": {"contains": [{"code": "SECRET"}]}})
    )


def read(out: Path, name: str) -> Any:
    return json.loads((out / name).read_text())


def test_build_with_ecqm_results(settings: Settings) -> None:
    add_ecqm(settings)
    result = portal.build(settings, log=lambda m: None)
    out = settings.data / "portal"
    assert result["patients"] == 3 and result["cql_measures"] == 1

    build = read(out, "build.json")
    assert build["settings"] == {"patients": 2, "seed": 42, "state": "Massachusetts"}
    assert build["stack"]["name"] == "golden-path-test"
    assert build["steps"] == [{"name": "load", "seconds": 1.5}]
    assert {"table": "fhir.encounter", "rows": 61} in build["sof"]
    assert [t["table"] for t in build["tuva"]] == [
        "core.medical_claim",
        "core.patient",
        "core.pharmacy_claim",
    ]
    assert build["generated"].endswith("Z")

    patients = {p["id"]: p for p in read(out, "patients.json")}
    p1, p2, p3 = patients[P1], patients[P2], patients[P3]
    assert p1["name"] == "Ana Díaz" and p2["name"] == "Bo Chen"
    assert p1["race"] == "white" and p1["city"] == "Boston"
    assert p1["encounters"] == 60 and p1["conditions"] == 1
    assert p1["paid"] == pytest.approx(125.15)
    assert p3["paid"] == 0
    assert p2["death_date"] == "2026-08-15" and p2["age"] == 35
    assert p1["cql"] == {"M1": "denominator"}
    assert p2["cql"] == {"M1": "numerator"}
    assert p3["cql"] == {"M1": None}

    page = read(out, f"patients/{P1}.json")
    assert page["patient"]["name"] == "Ana Díaz"
    enc = page["sof"]["fhir.encounter"]
    assert enc["total"] == 60 and len(enc["rows"]) == portal.ROW_CAP
    assert enc["columns"][0] == "id"
    assert enc["rows"][0][1] > enc["rows"][-1][1]  # most recent first
    assert page["tuva"]["core.medical_claim"]["rows"][0][-1] == pytest.approx(100.10)
    assert "core.lab_result" not in page["tuva"]  # tables missing from the warehouse are skipped
    [m1] = page["measures"]
    assert m1["populations"] == ["initial-population", "denominator"]
    assert m1["tuva"] == {
        "measure_id": "CQM130",
        "name": "Documentation of Current Medications",
        "denominator": 1,
        "numerator": 0,
        "exclusion": 0,
    }
    assert m1["trace"][1]["refs"] == ["Encounter/e1"]  # the ValueSet ref is dropped
    assert {t["measure_id"] for t in page["tuva_measures"]} == {"CQM130", "CQM438"}
    p2_m1 = read(out, f"patients/{P2}.json")["measures"][0]
    assert p2_m1["trace"] is None
    # Tuva never considered p2 for CQM130: all-zero flags, so the page can show the disagreement.
    assert p2_m1["tuva"] == {**m1["tuva"], "denominator": 0}

    measures = read(out, "measures.json")
    assert measures["period"] == {"start": "2025-01-01", "end": "2025-12-31"}
    [cql] = measures["cql"]
    assert cql["key"] == "M1" and cql["version"] == "1.0.000" and cql["score"] == 0.5
    assert cql["tuva"] == {
        "measure_id": "CQM130",
        "denominator": 2,
        "numerator": 1,
        "exclusions": 0,
        "rate": 0.5,
    }
    assert [t["measure_id"] for t in measures["tuva"]] == ["CQM130", "CQM438"]
    assert measures["tuva"][1]["rate"] is None

    m = read(out, "measures/M1.json")
    assert m["cql_source"] == CQL
    assert m["populations"]["numerator"] == [P2]
    assert m["comparison"] == {
        "denominator": {"cql_only": [P2], "tuva_only": [P3], "both": [P1]},
        "numerator": {"cql_only": [P2], "tuva_only": [P3], "both": []},
    }
    assert m["notes"] == [
        {"issue": 7, "text": "Tuva drops patients who died later.", "url": portal.ISSUES + "7"}
    ]
    assert not (out / "measures" / "M2.json").exists()  # no report, no page

    everything = "".join(p.read_text() for p in out.rglob("*.json"))
    assert "SECRET" not in everything and "expansion" not in everything


def test_views_json(settings: Settings) -> None:
    portal.build(settings, log=lambda m: None)
    views = read(settings.data / "portal", "views.json")
    cond = views["fhir.condition"]
    assert cond["resource"] == "Condition"
    assert {
        "name": "code_code",
        "path": "code.coding.first().code",
        "type": "code",
        "for_each": None,
    } in cond["columns"]
    assert cond["definition"]["resourceType"].endswith("ViewDefinition")


def test_view_columns_follow_for_each() -> None:
    cols = portal.view_columns(
        [
            {"column": [{"name": "id", "path": "getResourceKey()"}]},
            {
                "forEach": "component",
                "column": [{"name": "code", "path": "code.coding.first().code", "type": "code"}],
                "select": [{"forEachOrNull": "value", "column": [{"name": "v", "path": "value"}]}],
            },
            {
                "unionAll": [
                    {"column": [{"name": "a", "path": "x"}]},
                    {"column": [{"name": "a", "path": "y"}]},
                ]
            },
        ]
    )
    assert [(c["name"], c["path"], c["for_each"]) for c in cols] == [
        ("id", "getResourceKey()", None),
        ("code", "code.coding.first().code", "component"),
        ("v", "value", "component → value"),
        ("a", "x", None),
    ]


def test_build_without_ecqm_results(settings: Settings) -> None:
    portal.build(settings, log=lambda m: None)
    out = settings.data / "portal"
    assert read(out, "measures.json")["cql"] == []
    assert len(read(out, "measures.json")["tuva"]) == 2
    assert all(p["cql"] == {} for p in read(out, "patients.json"))
    assert read(out, f"patients/{P1}.json")["measures"] == []
    assert not (out / "measures").exists() or not any((out / "measures").iterdir())


def test_rebuild_removes_stale_files(settings: Settings) -> None:
    out = settings.data / "portal"
    (out / "patients").mkdir(parents=True)
    (out / "patients" / "gone.json").write_text("{}")
    portal.build(settings, log=lambda m: None)
    assert not (out / "patients" / "gone.json").exists()
    assert (out / "patients" / f"{P1}.json").exists()


def test_missing_warehouse(tmp_path: Path) -> None:
    with pytest.raises(SystemExit, match="kindling run"):
        portal.build(Settings(root=tmp_path, data_dir=tmp_path / "data"), log=lambda m: None)


def test_cli(settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(settings.root)
    out = tmp_path / "site-data"
    report = tmp_path / "report.json"
    report.write_text(json.dumps({"settings": {"patients": 7}, "steps": []}))
    assert (
        cli.main(["--data-dir", str(settings.data), "portal", "--out", str(out), "--report", str(report)])
        == 0
    )
    assert read(out, "build.json")["settings"] == {"patients": 7}


@pytest.mark.parametrize(
    ("pops", "expected"),
    [
        ([], None),
        (["initial-population"], "initial-population"),
        (["initial-population", "denominator", "denominator-exclusion"], "denominator-exclusion"),
        (["initial-population", "denominator", "numerator"], "numerator"),
    ],
)
def test_furthest(pops: list[str], expected: str | None) -> None:
    assert portal.furthest(pops) == expected


def test_helpers() -> None:
    assert portal.display_name("Ana761", "Díaz42") == "Ana Díaz"
    assert portal.display_name(None, None) == "(no name)"
    assert portal.age_on("2000-06-15", date(2025, 6, 14)) == 24
    assert portal.age_on("2000-06-15", date(2025, 6, 15)) == 25
    assert portal.age_on(None, date(2025, 1, 1)) is None
    assert portal.rate("23.810") == pytest.approx(0.2381)
    assert portal.rate(None) is None
