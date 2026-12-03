# suture-fhir-load

Load FHIR transaction bundles, such as Synthea output, into any FHIR R4 server in the right
order: shared practitioner and organization bundles first (one at a time), then patient
bundles in parallel. Transient errors are retried, and failures report the server's
OperationOutcome diagnostics.

```bash
pip install suture-fhir-load
```

```python
from suture_fhir_load import load_bundles

report = load_bundles(bundle_paths, "http://localhost:8080/fhir", concurrency=4)
print(report.summary())  # 117/117 bundles, 170,000 resources in 290.1s (590 resources/s)
```

Part of [Suture](https://laroccaconsulting.github.io/suture/), open-source healthcare tools wired together. It works on its
own; none of Suture's other packages are needed.
