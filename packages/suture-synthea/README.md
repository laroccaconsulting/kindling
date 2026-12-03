# suture-synthea

Run [Synthea](https://github.com/synthetichealth/synthea) reproducibly from Python. It
downloads a pinned Synthea release (checksum-verified) to `~/.cache/suture` and runs it with
a fixed seed and reference date, so the same call always produces the same patients.

```bash
pip install suture-synthea   # needs Java 17+ on PATH
```

```python
from suture_synthea import generate

result = generate(population=100, seed=42, out_dir="data/synthea", reference_date="2026-01-01")
result.bundles  # provider bundles first, then one per patient
```

The `analytics` preset (the default) skips clinical notes, provenance, imaging metadata and
supply deliveries, which analytics pipelines don't use.

Part of [Suture](https://laroccaconsulting.github.io/suture/), open-source healthcare tools wired together. It works on its
own; none of Suture's other packages are needed.
