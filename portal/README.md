# Kindling portal

One site around the whole stack ([ADR 0007](../docs/decisions/0007-portal.md)). It's plain
HTML, CSS and ES modules with no build step, served by Caddy (`stack/Caddyfile`) on
http://localhost:8000. The same files will be served from S3 + CloudFront in production.

```bash
uv run kindling up --profile analytics     # HAPI, Superset and the portal
uv run kindling run --patients 100         # the data
uv run kindling portal                     # build the portal's data files
open http://localhost:8000
```

Port 8000 taken? `KINDLING_PORTAL_PORT=8001 uv run kindling up --profile analytics`.

For the CQL parts, run the eCQM steps first ([Your first eCQM](../docs/guides/first-ecqm.md)):
`ecqm.py evaluate` and then `ecqm.py trace`, then `kindling portal` again.

| URL | Served from |
|---|---|
| `/`, `/*.html`, `/assets/` | `portal/` |
| `/data/` | `.kindling/portal/`, written by `kindling portal` |
| `/fhir/` | HAPI FHIR, read-only (writes get 405; load data on :8080) |
| Superset | http://localhost:8088 locally, embedded in an iframe; `superset_url` in `/data/config.json` overrides it |

## Status

| Piece | State |
|---|---|
| Shell: top bar, banner, pipeline strip, FHIR resource side panel (`assets/app.js`, `assets/kindling.css`) | Done |
| Overview (`index.html`): the six stages, with live FHIR counts | Done |
| Caddy service in `stack/compose.yaml`, read-only `/fhir` | Done |
| `scripts/ecqm.py trace`: every Initial Population patient's CQL results, as JSON | Done. First run against real VSAC content 2026-12-03 (100 patients: 8 + 5 + 50 traces) |
| `kindling portal` data build (`packages/kindling-health/src/kindling_health/portal.py`) | Done, with unit tests |
| Patients, Patient, Measures, Measure and Dashboards pages | Done |
| Pipeline: run `trace` and `kindling portal`, include `.kindling/portal` in the artifacts | Done |
| Playwright smoke test of every page in CI (`portal/tests`) | Done |

## Testing

`portal/tests/test_smoke.py` loads every page in Chromium at phone width, in light and dark mode,
and fails on console errors, uncaught exceptions or failed requests from the portal itself (not
from Superset inside the dashboard's iframe), a missing heading, or sideways scrolling. The
pipeline workflow runs it after `kindling portal`.

```bash
uv sync --group portal && uv run playwright install chromium
PORTAL_URL=http://localhost:8000 uv run pytest portal/tests
```

`PORTAL_EXPECT` says what the build should hold: `ecqm` (CQL results too), `data` (the default)
or `none` (checks that pages degrade cleanly without build data).

## Page conventions

Each page is an HTML file with one inline `<script type="module">` that imports from
`./assets/app.js`:

```js
import { shell, data, fhir, fhirCount, table, esc, fmt, pct, param } from "./assets/app.js";
const build = await shell({ page: "patients.html", stage: "fhir" });
```

- `shell({ page, stage, stageHref })` draws the banner, the top bar, the pipeline strip
  (`stage` is highlighted; `stageHref(id)` sets where each stage links), the footer and the
  FHIR side panel. It returns `build.json`, or `null` if the data hasn't been built.
- Any `<a data-fhir="Condition/123">` opens that resource, fetched live, in the side panel.
- `data(path)` reads `/data/<path>`; `fhir(path)` reads `/fhir/<path>`.
- Every page has to work without build data, with a short notice saying to run
  `kindling portal`, and without eCQM results (no UMLS key), hiding the CQL parts.
- Colors only come from the CSS tokens in `kindling.css`, which have light and dark values.
  The layout must work at phone width.

## Data contract (`kindling portal` → `.kindling/portal/`)

`kindling portal` is a new subcommand in `packages/kindling-health` (a `portal.py` module,
called from `cli.py`). It reads:
- the warehouse (`.kindling/warehouse/kindling.duckdb`, read-only);
- the pipeline report, if `--report` was given to `kindling run`;
- `content/ecqm.yaml`, `.kindling/ecqm/reports/<measure>.json` and
  `.kindling/ecqm/traces/<measure>/<patient>.json`, if present.

It writes the files below. Tuva's `person_id` is the FHIR `Patient.id`
(`dbt/models/input_layer/patient.sql`), so ids join directly across layers.

**`build.json`**
```json
{
  "generated": "2026-12-03T15:00:00Z",
  "settings": {"patients": 100, "seed": 42, "state": "Massachusetts", "reference_date": "2026-01-01"},
  "stack": {"name": "golden-path-2026.09", "...": "the first entry of stack/matrix.yaml"},
  "steps": [{"name": "load", "seconds": 812.4}],
  "sof":  [{"table": "fhir.patient", "rows": 116}],
  "tuva": [{"table": "core.patient", "rows": 116}]
}
```

**`config.json`** (optional): `{"superset_url": "https://superset.example.org"}`. Not written
locally.

**`views.json`**: how each SQL-on-FHIR table is made, from the ViewDefinitions `flatten` runs
(`kindling-sof`'s bundled US Core set), for the patient page's "How this table is made".
```json
{"fhir.condition": {"resource": "Condition", "title": "Conditions", "description": "…",
  "columns": [{"name": "code_code", "path": "code.coding.first().code", "type": "code", "for_each": null}],
  "definition": {"resourceType": "https://sql-on-fhir.org/ig/StructureDefinition/ViewDefinition", "…": "…"}}}
```
`for_each` is the `forEach` path (or chain) a column is evaluated inside, if any. The
`fhir.*` tables in `patients/<id>.json` keep their ViewDefinition column names.

**`patients.json`**: one row per patient, for the list page.
```json
[{"id": "5ef4…", "name": "Ana Díaz", "sex": "female", "birth_date": "1961-04-02", "death_date": null,
  "age": 64, "race": "white", "city": "Boston", "encounters": 87, "conditions": 23, "paid": 41250.13,
  "cql": {"CMS165": "numerator", "CMS122": null, "CMS68": "denominator"}}]
```
`paid` is the patient's medical plus pharmacy claims paid in Tuva (`null` without Tuva).
`cql` has one key per measure with eCQM results (`{}` without any).
`cql[measure]` is the furthest population the patient reached: `numerator`,
`denominator-exclusion`, `denominator-exception`, `denominator`, `initial-population`, or
`null` if they're not in the measure.

**`patients/<id>.json`**: one patient at every layer.
```json
{
  "patient": {"id": "…", "name": "…", "sex": "…", "birth_date": "…", "death_date": null, "age": 64},
  "sof":  {"fhir.condition": {"columns": ["id", "code", "display", "onset"], "rows": [["…"]], "total": 23}},
  "tuva": {"core.condition": {"columns": ["…"], "rows": [["…"]], "total": 23},
           "core.medical_claim": {"columns": ["…"], "rows": [["…"]], "total": 140}},
  "measures": [{
    "key": "CMS165", "title": "Controlling High Blood Pressure",
    "populations": ["initial-population", "denominator"],
    "trace": [{"name": "Numerator", "population": true, "values": ["false"], "refs": []}],
    "tuva": null
  }],
  "tuva_measures": [{"measure_id": "CQM130", "name": "…", "denominator": 1, "numerator": 0, "exclusion": 0}]
}
```
Each table is capped (about 50 rows, most recent first) with `total` giving the real count.
Columns are picked per table for readability, not copied wholesale. `trace` comes from
`ecqm.py trace` unchanged. `measures[].tuva` holds the paired Tuva measure's flags for this
patient, where the manifest pairs one: all zeros if Tuva didn't consider the patient for it.

**`measures.json`**
```json
{
  "period": {"start": "2025-01-01", "end": "2025-12-31"},
  "cql": [{"key": "CMS68", "title": "…", "version": "0.3.000", "counts": {"initial-population": 98},
           "score": 0.0, "tuva": {"measure_id": "CQM130", "denominator": 63, "numerator": 0, "exclusions": 0, "rate": 0.0}}],
  "tuva": [{"measure_id": "CQM130", "name": "…", "denominator": 63, "numerator": 0, "exclusions": 0, "rate": 0.0}]
}
```

**`measures/<key>.json`**: `measures.json`'s entry plus:
- `cql_source`: the main library's CQL text. The upstream content is CC0, and the CQL only
  names value sets by OID; it doesn't contain their codes.
- `populations`: `{code: [patient ids]}` from the eCQM report.
- `comparison` (paired measures only, otherwise `null`): patients in the CQL denominator
  only, the Tuva denominator only, and both; the same for numerators:
  `{"denominator": {"cql_only": [ids], "tuva_only": [ids], "both": [ids]}, "numerator": {…}}`.
- `notes`: known issues from the `notes:` list of each measure in `content/ecqm.yaml`, as
  `{"issue": 3, "text": "…", "url": "https://github.com/laroccaconsulting/kindling/issues/3"}`.

Rates are fractions everywhere: Tuva's `performance_rate` (a percentage) is divided by 100 so it
compares directly with the CQL `score`. `measures/<key>.json` exists only for measures with
eCQM results.

## Pages to build

1. **`patients.html`**: a searchable, sortable table from `patients.json` (name, sex, age,
   city, encounters, conditions, paid, and one column per CQL measure showing a pill for the
   population reached). Rows link to `patient.html?id=`. Without build data, fall back to
   `fhir("Patient?_count=50&_elements=name,gender,birthDate")`.
2. **`patient.html?id=`**: sections in pipeline order, with the strip's `stageHref` pointing at
   them (`#fhir`, `#sof`, `#tuva`, `#cql`, `#superset`):
   - FHIR: the Patient resource and live counts of their resources by type
     (`fhirCount(type, "patient=" + id)`), each linking to the raw search.
   - SQL on FHIR and Tuva: the tables from `patients/<id>.json`.
   - CQL: one card per measure: the populations reached, the trace (population definitions
     first, refs as `data-fhir` links), and Tuva's flags beside it where paired, marked
     agree or disagree.
   - Superset: a link to the dashboard.
3. **`measures.html`**: CQL measures with counts and score, paired Tuva results beside them,
   then the rest of Tuva's measures.
4. **`measure.html?id=`**: populations with bars, the CQL source (collapsed), the CQL vs. Tuva
   comparison with patient lists linking to patient pages, and notes.
5. **`dashboards.html`**: the Superset dashboard `kindling-overview` in an iframe
   (`/superset/dashboard/kindling-overview/?standalone=2`), with a link to open it directly.
   Superset already sets `TALISMAN_ENABLED = False`, so it can be framed. Anonymous viewing
   is on by default (`KINDLING_SUPERSET_PUBLIC=1`, a view-only role from `superset/public_role.py`).
