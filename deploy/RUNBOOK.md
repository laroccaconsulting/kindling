# Go-live runbook: the hosted Kindling demo on AWS

**Status: draft, nothing deployed.** This is the plan and checklist for putting the reference
implementation online, written 2026-12-03 for whoever picks it up next. Sections marked
**TODO** don't exist yet. Sections marked **Ready** are in the repository and tested.

> **Rule for agents: stop and ask the maintainer before touching anything AWS-related.** That
> means creating, changing or destroying resources, running `tofu apply`, adding AWS credentials or
> secrets, or changing workflows that deploy. Writing code and docs in this directory is fine.

Background: [ADR 0004](../docs/decisions/0004-low-cost-aws-hosting.md) (architecture, the
$10–20/month budget) and [ADR 0007](../docs/decisions/0007-portal.md) (the portal; measures
precomputed in CI, which supersedes 0004's live `$evaluate-measure`). [PLAN.md §4.5](../docs/PLAN.md)
expects this directory to hold the OpenTofu code and runbooks.

## Target architecture

```mermaid
flowchart LR
  subgraph GHA["GitHub Actions: pipeline.yml"]
    B["Synthea → HAPI → $export → DuckDB → Tuva<br/>eCQM evaluate + trace → kindling portal"]
  end
  B -- "publish (TODO): OIDC role" --> S3A[("S3: builds/&lt;sha&gt;/<br/>hapi.pgdump, kindling.duckdb.zst")]
  B -- "publish (TODO)" --> S3P[("S3: portal site<br/>portal/ + data/")]
  CF["CloudFront<br/>kindling.&lt;domain&gt;"] -- "default, /data/*" --> S3P
  CF -- "/fhir/* (GET only)" --> CADDY
  S3A -- "on boot" --> EC2
  subgraph EC2["EC2 t4g.medium spot, ASG of 1, 4 GB + 2 GB swap"]
    CADDY["Caddy: TLS, rate limits,<br/>read-only /fhir"] --> HAPI["HAPI FHIR<br/>clinical reasoning off"]
    CADDY --> SS["Superset (view-only public)<br/>superset.kindling.&lt;domain&gt;"]
    HAPI --- PG[(Postgres)]
    SS --- DDB[("kindling.duckdb, read-only")]
  end
```

The portal calls `/fhir/...` on its own origin, so CloudFront has to route `/fhir/*` to the
instance and everything else to the S3 portal bucket. Superset gets its own host name, which the
portal learns from `/data/config.json` (`{"superset_url": "https://superset.kindling.<domain>"}`).

## What's ready

| Piece | Where | Notes |
|---|---|---|
| Build artifacts | `.github/workflows/pipeline.yml` | `artifacts/hapi.pgdump` (dumped **before** any VSAC content; the job refuses to dump if HAPI holds ValueSets), `kindling.duckdb.zst`, `ecqm-reports/`, `portal/`, `pipeline-report.json`. Uploaded as a GitHub artifact, kept 14 days. Packaging fails if a ValueSet `"expansion"` shows up. |
| Demo-size build | `pipeline.yml`, `workflow_dispatch` | `patients` input, default 1000. Pushes and PRs run 50 patients. |
| Portal (static) | `portal/` | Plain HTML/CSS/ES modules, no build step. Works without build data and without eCQM results. |
| Portal data | `kindling portal` → `.kindling/portal/` | Data contract in `portal/README.md`. No VSAC content. |
| Read-only FHIR proxy | `stack/Caddyfile` | Non-GET/HEAD/OPTIONS on `/fhir/*` gets 405. `/data/config.json` answers `{}` when absent. |
| Smoke test | `portal/tests/test_smoke.py` | `PORTAL_URL=https://… PORTAL_EXPECT=ecqm uv run pytest portal/tests`, which also works against production. |
| Superset, safe to show anonymously | `superset/` | View-only Public role (`public_role.py`); DuckDB `enable_external_access=false` + `lock_configuration`; random secret key per install, and the old published default is refused; admin password from `KINDLING_SUPERSET_ADMIN_PASSWORD`. Probed 2026-12-03: anonymous users can't write, use SQL Lab or Explore, read database settings, export CSV or read files through chart-data SQL. |
| Local port binding | `stack/compose.yaml` | Ports publish on `127.0.0.1` unless `KINDLING_BIND` is set. |

## Work to do, in order

Each item lists what "done" means. Items 1 and anything that runs against AWS need the
maintainer.

### 1. Decisions and access (maintainer)
- [ ] AWS account, region (ADR 0004 assumes us-east-1), and how agents may authenticate.
- [ ] Domain: a subdomain of an existing LaRocca Consulting domain (PLAN.md lists this as open).
- [ ] Where the 1,000-patient build runs, and how often (see item 6).

### 2. Infrastructure as code (`deploy/tofu/`, TODO)
OpenTofu, with state in S3. Nothing gets created by hand in the console (ADR 0004).
- [ ] State bucket + lock (bootstrap stack, applied once).
- [ ] AWS Budgets: $15 warning, $20 critical, emailed to the maintainer.
- [ ] S3 `artifacts` bucket (private; `builds/<sha>/`, plus a `latest` pointer object) and `portal`
      bucket (private, CloudFront Origin Access Control only).
- [ ] CloudFront distribution: default and `/data/*` → portal bucket (`/data/*` with short TTL or
      invalidated per publish); `/fhir/*` → instance origin, GET/HEAD/OPTIONS only, no caching
      of errors; ACM certificate in us-east-1.
- [ ] Route 53 records: `kindling.<domain>` → CloudFront, `superset.kindling.<domain>` → instance.
- [ ] EC2 launch template (t4g.medium, arm64; fall back to t3a.medium if an image lacks arm64),
      Auto Scaling group of size 1, spot, gp3 20 GB, 2 GB swap. Security group 80/443 only; no SSH
      (use SSM Session Manager). Instance role can read the artifacts bucket and the secrets below.
- [ ] Secrets in SSM Parameter Store: `KINDLING_SUPERSET_SECRET` (random, stable across
      relaunches, so sessions survive spot replacement), `KINDLING_SUPERSET_ADMIN_PASSWORD`.
- [ ] GitHub OIDC provider + a role that can only write the two buckets and invalidate CloudFront.
- Done when `tofu plan` is clean, and costs fit the ADR 0004 estimate (≈ $14–16/month).

### 3. Publish workflow (TODO)
- [ ] After `pipeline.yml` succeeds on `main` (or a manual demo build): upload artifacts to
      `s3://<artifacts>/builds/<sha>/`, then update `latest`.
- [ ] Sync `portal/` and `.kindling/portal/` (as `data/`) to the portal bucket, write
      `data/config.json` with `superset_url`, invalidate `/data/*`.
- [ ] Never upload `.kindling/ecqm/valuesets/` or anything else holding VSAC content; keep the
      `"expansion"` guard from `pipeline.yml`.
- [ ] Tell the instance there's a new build (SSM Run Command running the boot script's refresh
      step), or let it poll `latest`.
- Done when a push to main updates the site without anyone logging in anywhere.

### 4. Production stack on the instance (TODO: `deploy/compose.prod.yaml` + `deploy/Caddyfile`)
- [ ] Caddy with real TLS for `superset.kindling.<domain>` and the CloudFront origin, plus rate limits.
      Only Caddy publishes ports (80/443); HAPI, Postgres and Superset stay on the Docker network.
      (`KINDLING_BIND` only matters for the local compose file.)
- [ ] HAPI: `HAPI_FHIR_CR_ENABLED=false` (ADR 0007: no CQL on the public server), smaller heap,
      read-only through Caddy.
- [ ] Superset: `KINDLING_SUPERSET_PUBLIC=1`, secret and admin password from SSM. The image is
      built from `superset/Dockerfile`, so it needs an arm64 build (build in CI and push to ECR/GHCR,
      or build on the instance).
- [ ] Memory budget for 4 GB: HAPI + Postgres + Superset (1.5 GB limit locally) + Caddy. Measure
      with the 1,000-patient restore before go-live.

### 5. Boot script (TODO: `deploy/boot.sh`, run from user data)
- [ ] Install Docker + Compose, add 2 GB swap.
- [ ] Read `latest` from S3, download `hapi.pgdump` and `kindling.duckdb.zst`.
- [ ] Start Postgres, `pg_restore` the dump (much faster than reloading bundles), unpack the
      warehouse, start the stack.
- [ ] Health check: `GET /fhir/metadata` 200, Superset `/health` 200, ValueSet count 0.
- Done when terminating the instance leads to a working replacement with no manual steps.

### 6. The 1,000-patient build (TODO: measure first)
- [ ] Run `pipeline.yml` by hand with `patients=1000` and time the eCQM steps. Locally, 100
      patients took about 60 minutes for `evaluate` with HAPI near its 4 GB limit (the guide says
      6 minutes; issue #6 tracks the CQL engine's memory use). CI gives HAPI 6 GB.
- [ ] If it's too slow: run eCQMs on fewer measures for the demo, or raise the job timeout (now 180 min).
- [ ] Artifacts expire after 14 days on GitHub; S3 is the long-term copy.

### 7. Go-live verification (TODO: script it as `deploy/verify.sh`)
- [ ] `PORTAL_URL=https://kindling.<domain> PORTAL_EXPECT=ecqm uv run pytest portal/tests` passes.
- [ ] `POST https://kindling.<domain>/fhir/Patient` → 405; direct writes to HAPI aren't reachable.
- [ ] `GET /fhir/ValueSet?_summary=count` → `total: 0`.
- [ ] Anonymous Superset probes, as run locally on 2026-12-03: creating or editing charts or
      dashboards and SQL Lab → 401, even with a CSRF token from `/login/`; Explore and SQL Lab
      pages → redirect to login; `/api/v1/database/` → 401; chart-data custom SQL can't call
      `read_text`/`read_csv` or subqueries, and `current_setting('enable_external_access')` is false.
      Automating these as a test would also protect the local stack (not done yet).
- [ ] Budget alerts are set up and a test notification arrives.

## Procedures (once the pieces above exist)

**First deploy:** bootstrap the state stack → `tofu apply` → run `pipeline.yml` with
`patients=1000` → publish → wait for the instance's health check → go-live verification (item 7).

**Publish a new build:** happens on push to main (50 patients) or a manual demo build. To pin the
public site to the demo build, publish only from `workflow_dispatch` runs (decide in item 1).

**Roll back:** point `latest` at a previous `builds/<sha>/`, re-sync the portal data from that
build, refresh the instance.

**Spot interruption:** nothing to do. The Auto Scaling group relaunches the instance and the boot
script restores the latest build. The portal (CloudFront + S3) stays up and shows "–" for live
FHIR counts until the instance is back.

**Over budget:** first a scheduled overnight stop of the instance (the static tier stays up),
not a bigger instance (ADR 0004).

**VSAC content found somewhere public:** remove it immediately (S3 object, CloudFront
invalidation, GitHub artifact), then find out which guard missed it. Expanded value sets are
licensed.

**Tear down:** `tofu destroy` (maintainer only), then the state stack.

## Handoff notes (2026-12-03)

State of the repository when this was written:

- **Portal complete** (`portal/README.md` "Status"): five pages, `kindling portal` data build
  with unit tests, `ecqm.py trace` run for real (63 traces), Playwright smoke test in CI.
  Pipeline run `47142442984` on `fa7dc46` passed every step, including trace, portal and smoke test.
- **The patient page teaches SQL on FHIR**: each `fhir.*` table shows its ViewDefinition
  (column ← FHIRPath, `forEach`) from `views.json`.
- **Superset hardening** done in commits `83102cb`, `4eccb3b`, `b16d0e3`, `2655ad0`.

Small follow-ups found along the way, not done:
- `scripts/ecqm.py` `tuva_counts()` reads `ROOT/.kindling/warehouse/...` instead of honoring
  `KINDLING_DATA_DIR` like the rest of the script (harmless in CI, where both are the same).
- The pipeline doesn't start Superset, so the smoke test checks the dashboards page but not
  the embedded dashboard. The anonymous-Superset probes above would make a good test.
- CMS68's numerator is 0 in both CQL and Tuva because Synthea never records the numerator
  procedure (issue #9); it could be added as a second note in `content/ecqm.yaml`.
- `docs/decisions/0004-low-cost-aws-hosting.md`'s diagram still shows live
  `$evaluate-measure`; ADR 0007 supersedes that part. Update the diagram when this runbook
  becomes real.
