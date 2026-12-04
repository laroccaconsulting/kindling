# suturehealth

[Suture](https://laroccaconsulting.github.io/suture/) wires open-source healthcare tools
together: synthetic patients from Synthea, loaded into a FHIR server, exported with Bulk Data,
flattened with SQL on FHIR into DuckDB, and modeled with [Tuva](https://thetuvaproject.com/)
for analytics and quality measures. This package is the `suture` command and the Python
libraries behind it.

```bash
pip install suturehealth            # the suture command and the libraries
pip install "suturehealth[dbt]"     # adds dbt for the Tuva transform
uvx --from suturehealth suture --help
```

## The `suture` command

```text
suture up [--profile core|analytics|quality|full]
suture run [steps...] [--patients N] [--seed S] [--fhir-url URL]
suture generate | load | export | flatten | tuva-assets | transform
suture summary
suture sof run | validate | eval
suture down [--volumes]
```

`up`, `run` and `down` drive a [Suture checkout](https://github.com/laroccaconsulting/suture):
the Docker Compose stack and the dbt project live in the repository, and `suture` finds them
from the current directory. Start with
[Zero to dashboard](https://laroccaconsulting.github.io/suture/guides/zero-to-dashboard/).

## The libraries

Each works on its own, without the stack.

**`suturehealth.synthea`** runs a pinned, checksum-verified Synthea release (needs Java 17+)
with a fixed seed and reference date, so the same call always produces the same patients.

```python
from suturehealth.synthea import generate

result = generate(population=100, seed=42, out_dir="data/synthea", reference_date="2026-01-01")
result.bundles  # provider bundles first, then one per patient
```

**`suturehealth.load`** loads transaction bundles into any FHIR R4 server in the right order:
shared provider bundles first, then patient bundles in parallel, with retries and
OperationOutcome diagnostics.

```python
from suturehealth.load import load_bundles

report = load_bundles(result.bundles, "http://localhost:8080/fhir", concurrency=4)
print(report.summary())
```

**`suturehealth.bulk`** is a [Bulk Data Access](https://hl7.org/fhir/uv/bulkdata/) `$export`
client: kick off, poll (honoring `Retry-After`), download the NDJSON, delete the job.

```python
from suturehealth.bulk import bulk_export

export = bulk_export("http://localhost:8080/fhir", "data/bulk", types=["Patient", "Condition"])
```

**`suturehealth.sof`** is a [SQL on FHIR v2](https://sql-on-fhir.org/) engine that runs
ViewDefinitions over NDJSON into DuckDB or Parquet. It ships a set of US Core views and passes
the SQL on FHIR conformance suite.

```bash
suture sof run data/bulk --views us_core --duckdb warehouse.duckdb
suture sof run data/bulk --views my_views/ --parquet out/
suture sof validate my_views/
```

More: [Packages](https://laroccaconsulting.github.io/suture/packages/) and
[SQL on FHIR](https://laroccaconsulting.github.io/suture/concepts/sql-on-fhir/).
