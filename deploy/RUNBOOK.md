# Go-live runbook: the hosted Suture demo on AWS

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
    B["Synthea → HAPI → $export → DuckDB → Tuva<br/>eCQM evaluate + trace → suture portal"]
  end
  B -- "publish (TODO): OIDC role" --> S3A[("S3: builds/&lt;sha&gt;/<br/>hapi.pgdump, suture.duckdb.zst")]
  B -- "publish (TODO)" --> S3P[("S3: portal site<br/>portal/ + data/")]
  CF["CloudFront<br/>suture.&lt;domain&gt;"] -- "default, /data/*" --> S3P
  CF -- "/fhir/* (GET only)" --> CADDY
  S3A -- "on boot" --> EC2
  subgraph EC2["EC2 t4g.medium spot, ASG of 1, 4 GB + 2 GB swap"]
    CADDY["Caddy: TLS, rate limits,<br/>read-only /fhir"] --> HAPI["HAPI FHIR<br/>clinical reasoning off"]
    CADDY --> SS["Superset (view-only public)<br/>superset.suture.&lt;domain&gt;"]
    HAPI --- PG[(Postgres)]
    SS --- DDB[("suture.duckdb, read-only")]
  end
```

The portal calls `/fhir/...` on its own origin, so CloudFront has to route `/fhir/*` to the
instance and everything else to the S3 portal bucket. Superset gets its own host name, which the
portal learns from `/data/config.json` (`{"superset_url": "https://superset.suture.<domain>"}`).

## What's ready

| Piece | Where | Notes |
|---|---|---|
| Build artifacts | `.github/workflows/pipeline.yml` | `artifacts/hapi.pgdump` (dumped **before** any VSAC content; the job refuses to dump if HAPI holds ValueSets), `suture.duckdb.zst`, `ecqm-reports/`, `portal/`, `pipeline-report.json`. Uploaded as a GitHub artifact, kept 14 days. Packaging fails if a ValueSet `"expansion"` shows up. |
| Demo-size build | `pipeline.yml`, `workflow_dispatch` | `patients` input, default 1000. Pushes and PRs run 50 patients. |
| Portal (static) | `portal/` | Plain HTML/CSS/ES modules, no build step. Works without build data and without eCQM results. |
| Portal data | `suture portal` → `.suture/portal/` | Data contract in `portal/README.md`. No VSAC content. |
| Read-only FHIR proxy | `stack/Caddyfile` | Non-GET/HEAD/OPTIONS on `/fhir/*` gets 405. `/data/config.json` answers `{}` when absent. |
| Smoke test | `portal/tests/test_smoke.py` | `PORTAL_URL=https://… PORTAL_EXPECT=ecqm uv run pytest portal/tests`, which also works against production. |
| Superset, safe to show anonymously | `superset/` | View-only Public role (`public_role.py`); DuckDB `enable_external_access=false` + `lock_configuration`; random secret key per install, and the old published default is refused; admin password from `SUTURE_SUPERSET_ADMIN_PASSWORD`. Probed 2026-12-03: anonymous users can't write, use SQL Lab or Explore, read database settings, export CSV or read files through chart-data SQL. |
| Local port binding | `stack/compose.yaml` | Ports publish on `127.0.0.1` unless `SUTURE_BIND` is set. |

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
- [ ] Route 53 records: `suture.<domain>` → CloudFront, `superset.suture.<domain>` → instance.
- [ ] EC2 launch template (t4g.medium, arm64; fall back to t3a.medium if an image lacks arm64),
      Auto Scaling group of size 1, spot, gp3 20 GB, 2 GB swap. Security group 80/443 only; no SSH
      (use SSM Session Manager). Instance role can read the artifacts bucket and the secrets below.
- [ ] Secrets in SSM Parameter Store: `SUTURE_SUPERSET_SECRET` (random, stable across
      relaunches, so sessions survive spot replacement), `SUTURE_SUPERSET_ADMIN_PASSWORD`.
- [ ] GitHub OIDC provider + a role that can only write the two buckets and invalidate CloudFront.
- Done when `tofu plan` is clean, and costs fit the ADR 0004 estimate (≈ $14–16/month).

### 3. Publish workflow (TODO)
- [ ] After `pipeline.yml` succeeds on `main` (or a manual demo build): upload artifacts to
      `s3://<artifacts>/builds/<sha>/` with a `SHA256SUMS` file (`deploy/boot.sh` checks it), then
      write the commit sha to `latest`.
- [ ] Sync `portal/` and `.suture/portal/` (as `data/`) to the portal bucket, write
      `data/config.json` with `superset_url`, invalidate `/data/*`.
- [ ] Never upload `.suture/ecqm/valuesets/` or anything else holding VSAC content; keep the
      `"expansion"` guard from `pipeline.yml`.
- [x] Tell the instance there's a new build: it polls `latest` every 10 minutes (`deploy/boot.sh`),
      so the workflow needs no access to the instance.
- Done when a push to main updates the site without anyone logging in anywhere.

### 4. Production stack on the instance (`deploy/compose.prod.yaml` + `deploy/Caddyfile`)
- [x] Caddy with real TLS for `superset.suture.<domain>` and `origin.suture.<domain>` (CloudFront's
      origin for `/fhir/*`), plus per-visitor rate limits (`deploy/caddy/Dockerfile` adds the
      `caddy-ratelimit` plugin; AWS WAF would cost ~$6/month). Only Caddy publishes ports (80/443).
      The origin host answers 403 unless the request carries CloudFront's `X-Suture-Origin` secret,
      refuses writes (405) and FHIR operations (`$everything`, `$export`, …: 403), and limits each
      visitor by `CloudFront-Viewer-Address`. Superset's `/login` is limited to 10 a minute.
      Tested locally against the running stack (2026-12-03).
- [x] HAPI: clinical reasoning, bulk export, deletes and expunge off; `-Xmx1200m` in an 1800 MB
      container; `server_address` set to the public site so Bundle links don't name the origin host.
- [x] Superset: `SUTURE_SUPERSET_PUBLIC=1`, secret and admin password from SSM (compose refuses to
      start without them), `SUTURE_BEHIND_TLS_PROXY=1` for https links and secure cookies. Images for
      Superset and Caddy are built on the instance (every base image has arm64; checked 2026-12-03).
- [ ] Memory budget for 4 GB: limits are HAPI 1800m, Postgres 512m, Superset 1200m, Caddy 128m, plus
      2 GB swap. Measure with the 1,000-patient restore before go-live (needs item 6).

### 5. Boot script (`deploy/boot.sh`, run from user data)
- [x] Install Docker, Compose and buildx (pinned by version and SHA-256), add 2 GB swap, attach the
      Elastic IP, write the env file from `/etc/suture/config.env` and SSM.
- [x] Read `latest` from S3, check out the repository at that commit, download `hapi.pgdump`,
      `suture.duckdb.zst` and `SHA256SUMS`, and verify them.
- [x] Start Postgres, `pg_restore` the dump (tested locally: 24 s for the 100-patient database),
      refuse to go on if it holds any ValueSet, unpack the warehouse, start the stack.
- [x] Health check: `GET /fhir/metadata` 200, Superset `/health` 200, ValueSet count 0 (otherwise
      Caddy is stopped so nothing is public).
- [x] Caddy's certificates are kept in the artifacts bucket (`caddy/`), so spot replacements don't
      hit Let's Encrypt's limit of 5 identical certificates a week.
- [x] A systemd timer runs `boot.sh refresh` every 10 minutes and restores a new build when `latest`
      moves, so the publish workflow needs no access to the instance. `boot.sh restore <sha>`
      restores any build by hand.
- [ ] Done when terminating the instance leads to a working replacement with no manual steps
      (needs AWS).

### 6. The 1,000-patient build (TODO: measure first)
- [ ] Run `pipeline.yml` by hand with `patients=1000` and time the eCQM steps. Locally, 100
      patients took about 60 minutes for `evaluate` with HAPI near its 4 GB limit (the guide says
      6 minutes; issue #6 tracks the CQL engine's memory use). CI gives HAPI 6 GB.
- [ ] If it's too slow: run eCQMs on fewer measures for the demo, or raise the job timeout (now 180 min).
- [ ] Artifacts expire after 14 days on GitHub; S3 is the long-term copy.

### 7. Go-live verification (`deploy/verify.sh suture.<domain>`)
The script covers every check below except the budget email, and `deploy/verify.sh local` runs the
parts that apply to the local stack (passing 2026-12-03, portal on 8001). Tick these off when it
passes against the hosted demo.
- [ ] Portal smoke test (`PORTAL_EXPECT=ecqm`) passes.
- [ ] `POST`/`DELETE` on `/fhir/*` → 405; `$everything`/`$export` → 403; the origin host answers
      403 without CloudFront's secret; ports 8080, 8088, 5432 and 2019 are closed on the instance.
- [ ] `GET /fhir/ValueSet?_summary=count` → `total: 0`; Bundle links name the public site.
- [ ] Anonymous Superset probes (`superset/tests/test_anonymous.py`, also runnable on their own with
      `SUPERSET_URL=…`): dashboards and chart data load; chart, dashboard and SQL Lab writes → 401
      even with a CSRF token from `/login/`; Explore, SQL Lab and the welcome page redirect to
      login; database, dataset and query APIs → 401; CSV export refused;
      `current_setting('enable_external_access')` is false; chart-data custom SQL can't call
      `read_text`/`read_csv` or use subqueries that read a table (table-free ones like `(SELECT 1)`
      are allowed and harmless). Chart definitions stay readable (`can_read Chart`), which
      dashboards need.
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

- **Portal complete** (`portal/README.md` "Status"): five pages, `suture portal` data build
  with unit tests, `ecqm.py trace` run for real (63 traces), Playwright smoke test in CI.
  Pipeline run `47142442984` on `fa7dc46` passed every step, including trace, portal and smoke test.
- **The patient page teaches SQL on FHIR**: each `fhir.*` table shows its ViewDefinition
  (column ← FHIRPath, `forEach`) from `views.json`.
- **Superset hardening** done in commits `83102cb`, `4eccb3b`, `b16d0e3`, `2655ad0`.

Small follow-ups found along the way, not done:
- `scripts/ecqm.py` `tuva_counts()` reads `ROOT/.suture/warehouse/...` instead of honoring
  `SUTURE_DATA_DIR` like the rest of the script (harmless in CI, where both are the same).
- The pipeline doesn't start Superset, so the smoke test checks the dashboards page but not
  the embedded dashboard. The anonymous-Superset probes now exist (`superset/tests/`); running
  them in `pipeline.yml` with Superset started would protect the local stack too.
- CMS68's numerator is 0 in both CQL and Tuva because Synthea never records the numerator
  procedure (issue #9); it could be added as a second note in `content/ecqm.yaml`.
- `docs/decisions/0004-low-cost-aws-hosting.md`'s diagram still shows live
  `$evaluate-measure`; ADR 0007 supersedes that part. Update the diagram when this runbook
  becomes real.
