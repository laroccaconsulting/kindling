# 0007: One portal around the stack, with measures precomputed

**Status:** Accepted (2026-12-03). Supersedes the live single-patient `$evaluate-measure`
in [ADR 0004](0004-low-cost-aws-hosting.md); the rest of 0004 stands.

## Context
Each component of the stack has its own UI on its own port: HAPI FHIR on 8080, Superset on
8088, and the docs on GitHub Pages. Nothing on screen connects them, so the main thing Kindling
is meant to show, the same patients flowing through every layer, has to be pieced together by
the reader.

Two findings from the eCQM work ([Your first eCQM](../guides/first-ecqm.md)) also change
the hosting plan:

- **Memory.** HAPI's CQL engine needed about 3 GB of heap for one Synthea patient with a long
  history. The demo box has 4 GB for everything.
- **Licensing.** Evaluating eCQMs needs the measures' value sets expanded from VSAC on the
  server. VSAC content is licensed and must not be served publicly, so a public HAPI can't
  hold it.

## Decision
**A portal**: one static site that wraps every component in the same shell, served locally by
the Compose stack and in production from S3 + CloudFront.

- **Shell.** Every page has the same top bar (Overview · Patients · Measures · Dashboards ·
  FHIR API · Docs), a "synthetic data only" banner, and a **pipeline strip** showing the six
  stages: Synthea → HAPI FHIR → SQL on FHIR → Tuva → CQL → Superset. On the overview the
  strip links to each stage's section; on a patient page it becomes that patient's table of
  contents.
- **The patient as the thread.** A patient page shows one patient at every layer, in pipeline
  order: their FHIR resources (live from the server), the same data as SQL-on-FHIR rows, their
  Tuva rows, and each measure's outcome, with **why**: each CQL definition's result, with links
  to the resources that decided it. Dashboards and measure pages link to patient pages.
- **Measure pages** show the CQL source, population counts, and CQL vs. Tuva side by side where
  Tuva implements the same measure, with the patients the two disagree on and the known causes.
- **No framework, no build step.** Plain HTML, CSS and ES modules in `portal/`. The same files
  are served by Caddy locally and from S3.
- **Same origin.** Caddy serves the pages, the build data under `/data/`, and a **read-only**
  proxy to HAPI under `/fhir/`. Locally Superset stays on its own port and is embedded in an
  iframe. In production it gets its own host name, set in `/data/config.json`.
- **Data is built, not queried live.** `kindling portal` reads the warehouse, the pipeline
  report and the eCQM results and writes JSON files. Only FHIR resources are fetched live.

**Measures are precomputed in CI, never evaluated on the public server.**
`scripts/ecqm.py evaluate` writes each measure's populations, and `scripts/ecqm.py trace`
writes each Initial Population patient's definition-by-definition result. Both contain only
counts, patient ids, CQL results and the ids of the patient's own resources: no value set
content. The public HAPI is restored from a dump taken before any VSAC content is loaded
(the pipeline enforces this), and runs with clinical reasoning off.

## Consequences
- The demo box can run HAPI with a smaller heap, which keeps the
  [ADR 0004](0004-low-cost-aws-hosting.md) budget (one 4 GB spot instance) realistic.
- Visitors can't run their own CQL against the public server. The eCQM walkthrough covers
  that locally, with the visitor's own UMLS key.
- Each new measure has to be covered by `kindling portal`'s data build, not just by `ecqm.py`.
- The portal's `/fhir` is read-only locally too. Loading data still goes to HAPI directly on
  port 8080.
- The demo build (1,000 patients) is a separate, manually started workflow. Every push to main
  runs a 50-patient pipeline, and a scheduled workflow gets disabled after 60 days without
  commits.
