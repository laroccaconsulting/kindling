"""``suture portal``: build the portal's data files (``portal/README.md``, "Data contract").

Reads the warehouse (read-only), the pipeline report and the eCQM results, and writes JSON under
``.suture/portal/``, which the portal serves as ``/data/``. Only FHIR resources are fetched live.

eCQM inputs are the reports and traces from ``scripts/ecqm.py`` (counts, patient ids, CQL results
and the ids of a patient's own resources) and the measures' CQL, which is CC0 and names value sets
by OID only. Expanded value sets (``.suture/ecqm/valuesets``) hold licensed VSAC content and are
never read here.
"""

from __future__ import annotations

import base64
import json
import shutil
from collections.abc import Callable, Iterable
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import duckdb
import yaml

from .config import Settings

Log = Callable[[str], None]

ISSUES = "https://github.com/laroccaconsulting/suture/issues/"
ROW_CAP = 50

# The furthest population a patient reached, best first (patients.json `cql`).
REACHED = ["numerator", "denominator-exclusion", "denominator-exception", "denominator", "initial-population"]
# Population codes in the order a measure applies them (a patient page lists them this way).
POPULATIONS = [
    "initial-population",
    "denominator",
    "denominator-exclusion",
    "denominator-exception",
    "numerator",
    "numerator-exclusion",
]
# Never copied from a trace: these are measure content or terminology, not the patient's own data.
NOT_PATIENT_DATA = {"ValueSet", "CodeSystem", "ConceptMap", "Library", "Measure"}

# Per-patient tables: (table, patient column, order by, {column name: SQL expression}).
# Columns are picked for readability; the first is the row's id.
Table = tuple[str, str, str, dict[str, str]]


def _cols(*names: str) -> dict[str, str]:
    return {n: n for n in names}


SOF_TABLES: list[Table] = [
    # SQL-on-FHIR columns keep their ViewDefinition names, so the page can show where each comes from.
    (
        "fhir.encounter",
        "patient_id",
        "period_start",
        _cols("id", "period_start", "class_code", "type_display", "reason_display", "service_provider_name"),
    ),
    (
        "fhir.condition",
        "patient_id",
        "onset_datetime",
        _cols("id", "onset_datetime", "code_code", "code_display", "clinical_status", "abatement_datetime"),
    ),
    (
        "fhir.observation",
        "patient_id",
        "effective_datetime",
        _cols(
            "id",
            "effective_datetime",
            "category",
            "code_display",
            "value_quantity",
            "value_unit",
            "value_code_display",
        ),
    ),
    (
        "fhir.medication_request",
        "patient_id",
        "authored_on",
        _cols("id", "authored_on", "medication_display", "status"),
    ),
    (
        "fhir.procedure",
        "patient_id",
        "performed_start",
        _cols("id", "performed_start", "code_code", "code_display"),
    ),
    (
        "fhir.immunization",
        "patient_id",
        "occurrence_datetime",
        _cols("id", "occurrence_datetime", "vaccine_display"),
    ),
    (
        "fhir.explanation_of_benefit",
        "patient_id",
        "billable_start",
        _cols("id", "billable_start", "claim_type", "payer_name", "total_submitted", "payment_amount"),
    ),
]
TUVA_TABLES: list[Table] = [
    (
        "core.encounter",
        "person_id",
        "encounter_start_date",
        {
            "encounter_id": "encounter_id",
            "start": "encounter_start_date",
            "type": "encounter_type",
            "group": "encounter_group",
            "diagnosis": "primary_diagnosis_description",
            "paid": "paid_amount",
        },
    ),
    (
        "core.condition",
        "person_id",
        "recorded_date",
        {
            "condition_id": "condition_id",
            "recorded": "recorded_date",
            "code": "normalized_code",
            "description": "normalized_description",
            "type": "condition_type",
        },
    ),
    (
        "core.procedure",
        "person_id",
        "procedure_date",
        {
            "procedure_id": "procedure_id",
            "date": "procedure_date",
            "code": "normalized_code",
            "description": "normalized_description",
        },
    ),
    (
        "core.lab_result",
        "person_id",
        "result_datetime",
        {
            "lab_result_id": "lab_result_id",
            "date": "cast(result_datetime as date)",
            "test": "coalesce(normalized_component_description, source_component_description)",
            "result": "result",
            "units": "coalesce(normalized_units, source_units)",
        },
    ),
    (
        "core.medical_claim",
        "person_id",
        "claim_start_date",
        {
            "claim_id": "claim_id",
            "line": "claim_line_number",
            "start": "claim_start_date",
            "type": "claim_type",
            "service": "service_category_2",
            "hcpcs": "hcpcs_code",
            "paid": "paid_amount",
        },
    ),
    (
        "core.pharmacy_claim",
        "person_id",
        "dispensing_date",
        {
            "claim_id": "claim_id",
            "dispensed": "dispensing_date",
            "drug": "ndc_description",
            "days_supply": "days_supply",
            "paid": "paid_amount",
        },
    ),
]


def view_columns(select: list[dict[str, Any]], for_each: str | None = None) -> list[dict[str, Any]]:
    """A ViewDefinition's columns, flattened: each column's FHIRPath, and the `forEach` (if any)
    it's evaluated inside, which is what makes one resource become several rows."""
    out: list[dict[str, Any]] = []
    for sel in select:
        ctx = sel.get("forEach") or sel.get("forEachOrNull")
        here = " → ".join(p for p in (for_each, ctx) if p) or None
        for col in sel.get("column", []):
            out.append({"name": col["name"], "path": col["path"], "type": col.get("type"), "for_each": here})
        out += view_columns(sel.get("select", []), here)
        # unionAll branches produce the same columns; show the first branch's paths.
        out += view_columns(sel.get("unionAll", [])[:1], here)
    return out


def views_doc(definitions: Iterable[dict[str, Any]], schema: str = "fhir") -> dict[str, Any]:
    """views.json: how each SQL-on-FHIR table is made, keyed by table name."""
    return {
        f"{schema}.{d['name']}": {
            "resource": d.get("resource"),
            "title": d.get("title"),
            "description": d.get("description"),
            "columns": view_columns(d.get("select", [])),
            "definition": d,
        }
        for d in definitions
    }


def _print(msg: str) -> None:
    print(msg, flush=True)


def jsonable(v: Any) -> Any:
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, datetime | date):
        return v.isoformat()
    return v


def write_json(path: Path, doc: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, ensure_ascii=False, separators=(",", ":"), default=jsonable) + "\n")


def display_name(given: str | None, family: str | None) -> str:
    """Synthea appends digits to names (``Ana761 Díaz42``) to keep them unique; drop them."""
    parts = ["".join(ch for ch in p if not ch.isdigit()) for p in (given, family) if p]
    return " ".join(p for p in parts if p) or "(no name)"


def age_on(birth: str | None, until: date) -> int | None:
    if not birth:
        return None
    b = date.fromisoformat(birth[:10])
    return until.year - b.year - ((until.month, until.day) < (b.month, b.day))


def furthest(populations: Iterable[str]) -> str | None:
    reached = set(populations)
    return next((p for p in REACHED if p in reached), None)


def rate(tuva_rate: Any) -> float | None:
    """Tuva reports a percentage (``23.810``); the portal uses fractions, like the CQL score."""
    return None if tuva_rate is None else round(float(tuva_rate) / 100, 5)


class Warehouse:
    def __init__(self, path: Path) -> None:
        self.con = duckdb.connect(str(path), read_only=True)
        self.tables = {
            f"{s}.{t}"
            for s, t in self.con.execute("select schema_name, table_name from duckdb_tables()").fetchall()
        }

    def close(self) -> None:
        self.con.close()

    def has(self, table: str) -> bool:
        return table in self.tables

    def rows(self, sql: str, params: list[Any] | None = None) -> list[dict[str, Any]]:
        cur = self.con.execute(sql, params or [])
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, (jsonable(v) for v in r), strict=True)) for r in cur.fetchall()]

    def count(self, table: str) -> int:
        row = self.con.execute(f"select count(*) from {table}").fetchone()
        return int(row[0]) if row else 0

    def counts(self, schema: str) -> list[dict[str, Any]]:
        return [
            {"table": f"{schema}.{t}", "rows": self.count(f'{schema}."{t}"')}
            for t in sorted(t.split(".", 1)[1] for t in self.tables if t.startswith(f"{schema}."))
            if not t.startswith("_")
        ]

    def per_patient(self, table: Table) -> dict[str, dict[str, Any]]:
        """Each patient's most recent rows (capped) from one table, with the real total."""
        name, key, order, cols = table
        select = ", ".join(f'{expr} as "{alias}"' for alias, expr in cols.items())
        sql = (
            f"select {key} as _pid, count(*) over (partition by {key}) as _total, {select} from {name} "
            f"qualify row_number() over (partition by {key} order by {order} desc nulls last) <= {ROW_CAP} "
            f"order by _pid, {order} desc nulls last"
        )
        out: dict[str, dict[str, Any]] = {}
        for r in self.con.execute(sql).fetchall():
            t = out.setdefault(r[0], {"columns": list(cols), "rows": [], "total": r[1]})
            t["rows"].append([jsonable(v) for v in r[2:]])
        return out


# --- eCQM inputs ---------------------------------------------------------------------------


def cql_source(bundle_path: Path) -> str | None:
    """The measure's main library CQL, from the MADiE export `ecqm.py fetch` saved."""
    if not bundle_path.exists():
        return None
    bundle = json.loads(bundle_path.read_text())
    res = [e["resource"] for e in bundle.get("entry", [])]
    measure = next((r for r in res if r["resourceType"] == "Measure"), None)
    if not measure or not measure.get("library"):
        return None
    url = measure["library"][0].split("|")[0]
    lib = next((r for r in res if r["resourceType"] == "Library" and r.get("url") == url), None)
    data = next(
        (c["data"] for c in (lib or {}).get("content", []) if c.get("contentType") == "text/cql"), None
    )
    return base64.b64decode(data).decode() if data else None


def load_trace(path: Path) -> list[dict[str, Any]] | None:
    if not path.exists():
        return None
    defs: list[dict[str, Any]] = json.loads(path.read_text()).get("definitions", [])
    for d in defs:
        d["refs"] = [r for r in d.get("refs", []) if r.split("/", 1)[0] not in NOT_PATIENT_DATA]
    return defs


# --- build ---------------------------------------------------------------------------------


def build(
    s: Settings, out: Path | None = None, report: Path | None = None, log: Log = _print
) -> dict[str, int]:
    """Write the portal's data files. Returns how many of each were written."""
    if not s.warehouse.exists():
        raise SystemExit(f"No warehouse at {s.warehouse}; run `suture run` first")
    out = out or s.data / "portal"
    out.mkdir(parents=True, exist_ok=True)
    # Replace the per-patient and per-measure files wholesale so nothing stale is served. The
    # directory itself stays: Compose bind-mounts it into the portal container.
    for sub in ("patients", "measures"):
        shutil.rmtree(out / sub, ignore_errors=True)

    ecqm_dir = s.data / "ecqm"
    manifest_path = s.root / "content" / "ecqm.yaml"
    manifest: dict[str, Any] = yaml.safe_load(manifest_path.read_text()) if manifest_path.exists() else {}
    specs: dict[str, dict[str, Any]] = manifest.get("measures") or {}
    reports = {
        key: json.loads(p.read_text())
        for key in specs
        if (p := ecqm_dir / "reports" / f"{key}.json").exists()
    }
    log(f"Building portal data in {out} ({len(reports)} eCQM reports)…")

    wh = Warehouse(s.warehouse)
    try:
        counts = _build_json(s, wh, report, out)
        _views(out)
        measures = _measures(wh, specs, reports, manifest)
        n_patients = _patients(wh, specs, reports, measures, ecqm_dir, out)
        write_json(out / "measures.json", measures)
        for m in measures["cql"]:
            write_json(
                out / "measures" / f"{m['key']}.json",
                _measure_page(wh, m, specs[m["key"]], reports[m["key"]], ecqm_dir),
            )
    finally:
        wh.close()
    log(
        f"  {n_patients} patients, {len(measures['cql'])} CQL measures, {len(measures['tuva'])} Tuva measures"
    )
    return {"patients": n_patients, "cql_measures": len(measures["cql"]), **counts}


def _build_json(s: Settings, wh: Warehouse, report: Path | None, out: Path) -> dict[str, int]:
    report = report or s.data / "pipeline-report.json"
    rep: dict[str, Any] = json.loads(report.read_text()) if report.exists() else {}
    matrix_path = s.root / "stack" / "matrix.yaml"
    matrix = yaml.safe_load(matrix_path.read_text()) if matrix_path.exists() else None
    settings = {k: v for k, v in (rep.get("settings") or {}).items() if k != "fhir_url"}
    doc: dict[str, Any] = {
        "generated": datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "settings": settings,
        "stack": matrix[0] if matrix else None,
        "steps": [{"name": st["name"], "seconds": st["seconds"]} for st in rep.get("steps", [])],
        "sof": wh.counts("fhir"),
        "tuva": wh.counts("core"),
    }
    write_json(out / "build.json", doc)
    return {"sof_tables": len(doc["sof"]), "tuva_tables": len(doc["tuva"])}


def _views(out: Path) -> None:
    """The ViewDefinitions `suture run flatten` used (the bundled US Core set in suturehealth.sof)."""
    from suturehealth.sof import runner

    write_json(out / "views.json", views_doc(v.definition for v in runner.bundled_views("us_core")))


def _tuva_counts(wh: Warehouse) -> dict[str, dict[str, Any]]:
    if not wh.has("quality_measures.summary_counts"):
        return {}
    rows = wh.rows(
        "select measure_id, measure_name as name, denominator_sum as denominator, numerator_sum as numerator, "
        "exclusion_sum as exclusions, performance_rate as rate from quality_measures.summary_counts "
        "order by measure_id"
    )
    return {r["measure_id"]: {**r, "rate": rate(r["rate"])} for r in rows}


def _measures(
    wh: Warehouse,
    specs: dict[str, dict[str, Any]],
    reports: dict[str, dict[str, Any]],
    manifest: dict[str, Any],
) -> dict[str, Any]:
    tuva = _tuva_counts(wh)
    cql = []
    for key, rep in reports.items():
        spec = specs[key]
        paired = tuva.get(spec.get("tuva") or "")
        cql.append(
            {
                "key": key,
                "title": spec.get("title"),
                "version": spec.get("version"),
                "counts": rep.get("counts", {}),
                "score": rep.get("score"),
                "tuva": {k: v for k, v in paired.items() if k != "name"} if paired else None,
            }
        )
    first = next(iter(reports.values()), {})
    return {
        "period": first.get("period") or manifest.get("measurement_period"),
        "cql": cql,
        "tuva": list(tuva.values()),
    }


def _tuva_flags(wh: Warehouse) -> dict[str, dict[str, dict[str, Any]]]:
    """person_id → measure_id → that patient's Tuva quality-measure flags."""
    if not wh.has("quality_measures.summary_long"):
        return {}
    rows = wh.rows(
        "select person_id, measure_id, any_value(measure_name) as name, max(denominator_flag) as denominator, "
        "max(numerator_flag) as numerator, max(exclusion_flag) as exclusion "
        "from quality_measures.summary_long group by person_id, measure_id order by measure_id"
    )
    flags: dict[str, dict[str, dict[str, Any]]] = {}
    for r in rows:
        flags.setdefault(r["person_id"], {})[r["measure_id"]] = {
            k: r[k] for k in ("measure_id", "name", "denominator", "numerator", "exclusion")
        }
    return flags


def _patients(
    wh: Warehouse,
    specs: dict[str, dict[str, Any]],
    reports: dict[str, dict[str, Any]],
    measures: dict[str, Any],
    ecqm_dir: Path,
    out: Path,
) -> int:
    has_core = wh.has("core.patient")
    paid = (
        "(select coalesce(sum(paid_amount), 0) from core.medical_claim m where m.person_id = p.id) + "
        "(select coalesce(sum(paid_amount), 0) from core.pharmacy_claim c where c.person_id = p.id)"
        if wh.has("core.medical_claim") and wh.has("core.pharmacy_claim")
        else "null"
    )
    people = wh.rows(
        f"""select p.id, p.given_name, p.family_name, p.gender as sex, p.birth_date,
                   left(p.deceased_datetime, 10) as death_date,
                   {"cp.race" if has_core else "p.race_display"} as race, p.city,
                   (select count(*) from fhir.encounter e where e.patient_id = p.id) as encounters,
                   (select count(*) from fhir.condition c where c.patient_id = p.id) as conditions,
                   round({paid}, 2) as paid
            from fhir.patient p {"left join core.patient cp on cp.person_id = p.id" if has_core else ""}
            order by p.family_name, p.given_name"""
    )
    sof = {t[0]: wh.per_patient(t) for t in SOF_TABLES if wh.has(t[0])}
    tuva = {t[0]: wh.per_patient(t) for t in TUVA_TABLES if wh.has(t[0])}
    flags = _tuva_flags(wh)
    tuva_names = {t["measure_id"]: t["name"] for t in measures["tuva"]}
    members = {
        key: {code: set(pids) for code, pids in (rep.get("patients") or {}).items()}
        for key, rep in reports.items()
    }
    today = datetime.now(UTC).date()

    listing = []
    for p in people:
        pid = p["id"]
        death = p["death_date"]
        patient = {
            "id": pid,
            "name": display_name(p["given_name"], p["family_name"]),
            "sex": p["sex"],
            "birth_date": p["birth_date"],
            "death_date": death,
            "age": age_on(p["birth_date"], date.fromisoformat(death) if death else today),
        }
        reached = {key: [code for code, pids in pops.items() if pid in pids] for key, pops in members.items()}
        listing.append(
            {
                **patient,
                "race": p["race"],
                "city": p["city"],
                "encounters": p["encounters"],
                "conditions": p["conditions"],
                "paid": p["paid"],
                "cql": {key: furthest(codes) for key, codes in reached.items()},
            }
        )
        mine = flags.get(pid, {})
        cql = []
        for m in measures["cql"]:
            key = m["key"]
            paired = specs[key].get("tuva")
            cql.append(
                {
                    "key": key,
                    "title": m["title"],
                    "populations": [c for c in POPULATIONS if c in reached[key]],
                    "trace": load_trace(ecqm_dir / "traces" / key / f"{pid}.json"),
                    "tuva": _paired_flags(mine, paired, tuva_names),
                }
            )
        write_json(
            out / "patients" / f"{pid}.json",
            {
                "patient": patient,
                "sof": {name: rows[pid] for name, rows in sof.items() if pid in rows},
                "tuva": {name: rows[pid] for name, rows in tuva.items() if pid in rows},
                "measures": cql,
                "tuva_measures": list(mine.values()),
            },
        )
    write_json(out / "patients.json", listing)
    return len(listing)


def _paired_flags(
    mine: dict[str, dict[str, Any]], paired: str | None, names: dict[str, str]
) -> dict[str, Any] | None:
    """A patient's flags in the Tuva measure paired with a CQL one. Tuva only has rows for the
    patients it considered, so anyone else gets all-zero flags (if Tuva ran that measure at all)."""
    if not paired or paired not in names:
        return None
    return mine.get(paired) or {
        "measure_id": paired,
        "name": names[paired],
        "denominator": 0,
        "numerator": 0,
        "exclusion": 0,
    }


def _measure_page(
    wh: Warehouse, entry: dict[str, Any], spec: dict[str, Any], report: dict[str, Any], ecqm_dir: Path
) -> dict[str, Any]:
    pops: dict[str, list[str]] = report.get("patients") or {}
    doc = {
        **entry,
        "cql_source": cql_source(ecqm_dir / "measures" / f"{entry['key']}.json"),
        "populations": pops,
        "comparison": None,
        "notes": [
            {**n, "url": f"{ISSUES}{n['issue']}"} if n.get("issue") else n for n in spec.get("notes") or []
        ],
    }
    paired = spec.get("tuva")
    if paired and wh.has("quality_measures.summary_long"):
        tuva = wh.rows(
            "select person_id, max(denominator_flag) as den, max(numerator_flag) as num "
            "from quality_measures.summary_long where measure_id = ? group by person_id",
            [paired],
        )
        comparison = {}
        for code, col in (("denominator", "den"), ("numerator", "num")):
            cql_ids = set(pops.get(code, []))
            tuva_ids = {r["person_id"] for r in tuva if r[col]}
            comparison[code] = {
                "cql_only": sorted(cql_ids - tuva_ids),
                "tuva_only": sorted(tuva_ids - cql_ids),
                "both": sorted(cql_ids & tuva_ids),
            }
        doc["comparison"] = comparison
    return doc
