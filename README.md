# Kindling

**Open-source healthcare interoperability and analytics tools, set up to work together.**

There's no shortage of good open-source healthcare software: Synthea generates realistic
synthetic patients, HAPI FHIR and Blaze are solid FHIR servers, Medplum and OpenEMR are
working EHRs, the Tuva Project turns raw claims and clinical data into analytics-ready
marts with dbt, and cqframework provides a reference Clinical Quality Language (CQL)
engine for running eCQMs and clinical decision support.

Each project documents itself well. What's missing is **the whole story**: how these
pieces fit together, which versions work with which, what glue code is needed between
them, and a running system where you can see all of them working at once.

Kindling provides that, with four things:

1. **Guides.** Narrative, end-to-end documentation that follows data from generation to
   storage, exchange, analytics, quality measurement and decision support. The guides
   explain *why* each piece exists as well as how to run it.
2. **A reference stack.** Docker Compose profiles (and later Helm charts) that stand up a
   pinned, tested combination of tools with one command, loaded with synthetic data.
3. **Glue libraries.** Small, focused Python packages on PyPI (`kindling-*`) that handle
   the tedious parts: loading Synthea into any FHIR server, bulk export to Parquet/DuckDB,
   feeding FHIR into Tuva, and running CQL against different backends through one API.
4. **A hosted reference implementation.** A public, synthetic-data-only deployment where
   anyone can click through the EHR, query the FHIR API, run a quality measure and look
   at the resulting dashboards without installing anything.

> **Status:** Phase 1 ("zero to dashboard") works end to end. See
> [`docs/PLAN.md`](docs/PLAN.md) for the roadmap and
> [`docs/landscape.md`](docs/landscape.md) for the tool catalog.

## Quickstart

```bash
uv sync --group dbt
uv run kindling up --profile core        # HAPI FHIR + Postgres
uv run kindling run --patients 100       # Synthea → HAPI → $export → SQL on FHIR → DuckDB → Tuva
uv run kindling up --profile analytics   # Superset on http://localhost:8088 (view freely; admin/admin to edit)
```

Full walkthrough: [`docs/guides/zero-to-dashboard.md`](docs/guides/zero-to-dashboard.md).
Then run CMS eCQMs written in CQL on the same patients:
[`docs/guides/first-ecqm.md`](docs/guides/first-ecqm.md). Problems you're likely to hit, and
what to do about them: [`docs/faq.md`](docs/faq.md).

## Repository layout

| Path | What's there |
|---|---|
| `packages/` | `kindling-*` Python packages (uv workspace): synthea, fhir-load, bulk, sof, health (CLI) |
| `dbt/` | Tuva connector: flattened FHIR → Tuva input layer → Tuva Core + Quality Measures |
| `stack/` | Docker Compose profiles and the certified version matrix |
| `content/` | Manifests of the CQL measure content Kindling runs (pointers to upstream, not copies) |
| `scripts/` | `ecqm.py` (fetch, expand, load, test and evaluate eCQMs) and maintenance scripts |
| `portal/` | The portal: one site around every component, served on http://localhost:8000 ([ADR 0007](docs/decisions/0007-portal.md)) |
| `superset/` | Slim Superset image and dashboards as code |
| `docs/` | MkDocs site: walkthroughs, concepts, landscape, plan and ADRs |
| `.github/workflows/` | CI, the end-to-end pipeline (every push to main and every PR), and docs publishing |

## Principles

- **Tell the whole story.** Every guide ends with something running, and every component
  is explained in terms of the one before and after it.
- **Glue, don't fork.** Use upstream projects as released and fix problems upstream.
  Kindling owns only the seams between projects.
- **Pinned and proven.** Each supported combination of versions is tested end-to-end in
  CI. If it's on the compatibility matrix, it works.
- **One golden path, many alternatives.** An opinionated default stack, with documented
  swaps (a different FHIR server, CQL engine or warehouse) that pass the same tests.
- **Synthetic data only.** No PHI, ever, in this repository or the hosted demo.
- **License clarity.** Say plainly what is free to use, what needs a (free) license such
  as UMLS/VSAC, and what can't be redistributed, such as CPT codes.

## License

Apache-2.0, © LaRocca Consulting and contributors. Upstream components keep their own
licenses; see the landscape doc. Key decisions are recorded in [`docs/decisions/`](docs/decisions/README.md).
