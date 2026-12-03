# suture-sof

A [SQL on FHIR v2](https://sql-on-fhir.org/) engine for Python: run ViewDefinitions over FHIR
NDJSON (for example a Bulk Data export) and get flat tables in DuckDB or Parquet. It ships with
a set of US Core views and is tested against the SQL on FHIR conformance suite.

```bash
pip install suture-sof
```

```bash
# Every bundled US Core view, into DuckDB tables in the "fhir" schema
suture-sof run data/bulk --views us_core --duckdb warehouse.duckdb

# Your own ViewDefinitions, one Parquet file per view
suture-sof run data/bulk --views my_views/ --parquet out/

suture-sof validate my_views/
suture-sof eval my_views/patient.json data/bulk   # print rows as JSON lines
```

How it works and what the views look like: [SQL on FHIR](https://laroccaconsulting.github.io/suture/concepts/sql-on-fhir/).

Part of [Suture](https://laroccaconsulting.github.io/suture/), open-source healthcare tools wired together. It works on its
own; none of Suture's other packages are needed.
