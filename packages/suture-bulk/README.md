# suture-bulk

A client for the FHIR [Bulk Data Access IG](https://hl7.org/fhir/uv/bulkdata/) `$export`
operation: kick off, poll (honoring `Retry-After`), download the NDJSON files, then delete
the job on the server.

```bash
pip install suture-bulk
```

```python
from suture_bulk import bulk_export

export = bulk_export("http://localhost:8080/fhir", "data/bulk", types=["Patient", "Condition"])
export.by_type()  # {"Patient": [Path("data/bulk/Patient.001.ndjson")], ...}
```

Part of [Suture](https://laroccaconsulting.github.io/suture/), open-source healthcare tools wired together. It works on its
own; none of Suture's other packages are needed.
