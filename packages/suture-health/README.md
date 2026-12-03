# suture-health

The `suture` command for [Suture](https://laroccaconsulting.github.io/suture/), open-source healthcare tools wired together:
synthetic patients from Synthea, loaded into a FHIR server, exported with Bulk Data, flattened
with SQL on FHIR into DuckDB, and modeled with [Tuva](https://thetuvaproject.com/) for
analytics and quality measures.

```text
suture up [--profile core|analytics|quality|full]
suture run [steps...] [--patients N] [--seed S] [--fhir-url URL]
suture generate | load | export | flatten | tuva-assets | transform
suture summary
suture down [--volumes]
```

The command drives a [Suture checkout](https://github.com/laroccaconsulting/suture): the Docker
Compose stack and the dbt project live in the repository, and `suture` finds them from the
current directory. Start with [Zero to dashboard](https://laroccaconsulting.github.io/suture/guides/zero-to-dashboard/).

It also includes `suture_health.tuva_assets.mirror()`, which mirrors Tuva's versioned
terminology and value sets so dbt can load seeds from local disk.

For the pieces on their own, see [suture-synthea](https://pypi.org/project/suture-synthea/),
[suture-fhir-load](https://pypi.org/project/suture-fhir-load/),
[suture-bulk](https://pypi.org/project/suture-bulk/) and
[suture-sof](https://pypi.org/project/suture-sof/).
