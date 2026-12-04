# The Python package

Suture's glue ships as one Python package, `suturehealth` (Python 3.11+, Apache-2.0): the
`suture` command and the libraries behind it. Each library works on its own, without the
rest of Suture.

```bash
pip install suturehealth            # the suture command and the libraries
pip install "suturehealth[dbt]"     # adds dbt for the Tuva transform
```

!!! note "Not on PyPI yet"
    Until the first release, install from a checkout: `uv sync` in the repository root,
    or `pip install ./packages/suturehealth`.

## suturehealth.synthea

Downloads a pinned Synthea release to `~/.cache/suture` and runs it with reproducible
settings. Needs Java 17+. The `analytics` preset (default) skips clinical notes,
provenance, imaging metadata and supply deliveries, which the analytics pipeline doesn't use.

```python
from suturehealth.synthea import generate

result = generate(population=100, seed=42, out_dir="data/synthea", reference_date="2026-01-01")
result.bundles  # provider bundles first, then one per patient
```

## suturehealth.load

Posts transaction bundles to any FHIR R4 server: shared provider bundles first
(sequentially), then patient bundles in parallel. Retries transient errors and reports
OperationOutcome diagnostics for failures.

```python
from suturehealth.load import load_bundles

report = load_bundles(result.bundles, "http://localhost:8080/fhir", concurrency=4)
print(report.summary())  # 117/117 bundles, 170,000 resources in 290.1s (590 resources/s)
```

## suturehealth.bulk

A client for the [Bulk Data Access IG](https://hl7.org/fhir/uv/bulkdata/) async pattern:
kick-off, poll with `Retry-After`, download, delete.

```python
from suturehealth.bulk import bulk_export

export = bulk_export("http://localhost:8080/fhir", "data/bulk", types=["Patient", "Condition"])
export.by_type()  # {"Patient": [Path("data/bulk/Patient.001.ndjson")], ...}
```

## suturehealth.sof

A SQL on FHIR v2 engine with DuckDB and Parquet output, also available as `suture sof`. See
[SQL on FHIR](concepts/sql-on-fhir.md).

## The suture command

```text
suture up [--profile core|analytics|quality|full]
suture run [steps...] [--patients N] [--seed S] [--fhir-url URL]
suture generate | load | export | flatten | tuva-assets | transform
suture summary
suture sof run | validate | eval
suture down [--volumes]
```

The package also includes `suturehealth.tuva_assets.mirror()`, which mirrors Tuva's
versioned terminology and value sets from the public bucket so dbt can load seeds from local
disk (`tuva_seed_duckdb_storage_root`).
