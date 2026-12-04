# Suture

**Open-source healthcare tools, wired together.**

Synthea, HAPI FHIR, SQL on FHIR, the Tuva Project, CQL engines: each is excellent on its
own. Suture tells the whole story of how they fit together, and ships the glue that
makes them work as one system:

```mermaid
flowchart LR
  SYN[Synthea] -->|transaction bundles| HAPI[(HAPI FHIR)]
  HAPI -->|Bulk $export NDJSON| SOF[SQL on FHIR views]
  SOF -->|flat tables| DUCK[(DuckDB)]
  DUCK -->|dbt connector| TUVA[Tuva Core + Quality Measures]
  TUVA --> SS[Superset]
```

## Start here

- **[Zero to dashboard](guides/zero-to-dashboard.md).** Run the whole pipeline on your laptop:
  synthetic patients in a FHIR server, flattened with SQL on FHIR, modeled by Tuva.
- **[Your first eCQM](guides/first-ecqm.md).** Run CMS quality measures written in CQL on the same
  patients, trace why a patient is in or out, and compare with Tuva's SQL version.
- **[FAQ](faq.md).** The problems you'll hit (profiles, value sets, engine quirks) and what to do.
- **[From Synthea FHIR to Tuva](concepts/synthea-to-tuva.md).** Every gap between
  synthetic FHIR and billing-grade claims, and how Suture bridges it.
- **[Landscape](landscape.md).** The tools, what they do and how they connect.
- **[Vision & plan](PLAN.md).** Where this is going, with the decisions behind it in
  [ADRs](decisions/README.md).

## The pieces Suture ships

The Python pieces install together with `pip install suturehealth`; see [The Python package](packages.md).

| Piece | What it does |
|---|---|
| `suturehealth.synthea` | Run a pinned Synthea release reproducibly from Python |
| `suturehealth.load` | Load bundles into any FHIR server in dependency order, with retries |
| `suturehealth.bulk` | FHIR Bulk Data `$export` client → NDJSON |
| `suturehealth.sof` | SQL on FHIR v2 engine → DuckDB/Parquet (passes the full conformance suite) |
| `suture` command | The CLI that runs it all, plus a Tuva terminology mirror |
| `dbt/` | A Tuva connector that maps flattened FHIR to Tuva's input layer |

!!! note "Synthetic data only"
    Suture never handles real patient data: not in this repository, CI or the hosted
    demo.
