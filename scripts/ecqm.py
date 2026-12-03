"""Run CMS eCQMs (CQL, QI-Core) on the Kindling stack's HAPI FHIR server.

    uv run python scripts/ecqm.py fetch                 # pinned upstream content + QI-Core package
    uv run python scripts/ecqm.py valuesets             # expand value sets from VSAC (UMLS_API_KEY)
    uv run python scripts/ecqm.py load                  # Measures, Libraries and ValueSets into HAPI
    uv run python scripts/ecqm.py test                  # MADiE test cases: expected vs. actual
    uv run python scripts/ecqm.py prepare               # make Synthea data visible to QI-Core CQL
    uv run python scripts/ecqm.py evaluate              # $evaluate-measure over the population
    uv run python scripts/ecqm.py explain CMS165 <patient-id>
    uv run python scripts/ecqm.py trace                 # explain everyone in the Initial Population

Measures and their upstream sources are listed in content/ecqm.yaml. The walkthrough is
docs/guides/first-ecqm.md. Everything downloaded or produced goes under .kindling/ecqm/.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import tarfile
import time
import zipfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any

import httpx
import yaml

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "content" / "ecqm.yaml"
DATA = Path(os.environ.get("KINDLING_DATA_DIR", ROOT / ".kindling")) / "ecqm"
SOURCES = DATA / "sources"
MEASURES = DATA / "measures"
VALUESETS = DATA / "valuesets"
REPORTS = DATA / "reports"
TRACES = DATA / "traces"

US_CORE = "http://hl7.org/fhir/us/core/StructureDefinition/"
# Marks what `prepare` changed, so it can be found (and undone) later.
TAG_SYSTEM = "urn:kindling:ecqm-prepare"
POPULATIONS = [
    "initial-population",
    "denominator",
    "denominator-exclusion",
    "denominator-exception",
    "numerator",
    "numerator-exclusion",
]
SHORT = {
    "initial-population": "IP",
    "denominator": "DEN",
    "denominator-exclusion": "DENEX",
    "denominator-exception": "DENEXCEP",
    "numerator": "NUM",
    "numerator-exclusion": "NUMEX",
}


class EcqmError(RuntimeError):
    pass


# --- helpers -------------------------------------------------------------------------------


def manifest() -> dict[str, Any]:
    m: dict[str, Any] = yaml.safe_load(MANIFEST.read_text())
    return m


def selected(m: dict[str, Any], keys: list[str]) -> dict[str, dict[str, Any]]:
    unknown = [k for k in keys if k not in m["measures"]]
    if unknown:
        raise EcqmError(f"Unknown measure(s) {unknown}; choose from {sorted(m['measures'])}")
    return {k: v for k, v in m["measures"].items() if not keys or k in keys}


def load_dotenv() -> None:
    """Read KEY=value lines from the repo's .env (gitignored) without overriding the environment."""
    path = ROOT / ".env"
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        key, sep, value = line.partition("=")
        key = key.strip()
        if sep and key and not key.startswith("#"):
            os.environ.setdefault(key, value.strip().strip("\"'"))


def fhir_client(url: str) -> httpx.Client:
    return httpx.Client(
        base_url=url.rstrip("/") + "/",
        headers={"Accept": "application/fhir+json", "Content-Type": "application/fhir+json"},
        timeout=httpx.Timeout(60.0, read=3600.0),
    )


def transaction(c: httpx.Client, entries: list[dict[str, Any]]) -> None:
    if not entries:
        return
    r = c.post("", json={"resourceType": "Bundle", "type": "transaction", "entry": entries})
    if r.status_code >= 300:
        raise EcqmError(f"Transaction failed ({r.status_code}): {outcome(r)}")


def outcome(r: httpx.Response) -> str:
    try:
        body = r.json()
    except ValueError:
        return r.text[:500]
    issues = body.get("issue", []) if body.get("resourceType") == "OperationOutcome" else []
    return "; ".join(i.get("diagnostics", "") for i in issues) or r.text[:500]


def search_all(c: httpx.Client, path: str, params: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    r = c.get(path, params=params)
    while True:
        r.raise_for_status()
        bundle = r.json()
        out += [e["resource"] for e in bundle.get("entry", [])]
        nxt = next((link["url"] for link in bundle.get("link", []) if link["relation"] == "next"), None)
        if not nxt:
            return out
        r = c.get(nxt)


def measure_bundle(key: str) -> dict[str, Any]:
    path = MEASURES / f"{key}.json"
    if not path.exists():
        raise EcqmError(f"{path} is missing; run `ecqm.py fetch` first")
    bundle: dict[str, Any] = json.loads(path.read_text())
    return bundle


def resources(bundle: dict[str, Any], *types: str) -> list[dict[str, Any]]:
    return [e["resource"] for e in bundle["entry"] if not types or e["resource"]["resourceType"] in types]


def the_measure(bundle: dict[str, Any]) -> dict[str, Any]:
    return resources(bundle, "Measure")[0]


def main_library(bundle: dict[str, Any]) -> dict[str, Any]:
    url = the_measure(bundle)["library"][0].split("|")[0]
    return next(r for r in resources(bundle, "Library") if r["url"] == url)


def cql_text(library: dict[str, Any]) -> str:
    data = next(c["data"] for c in library["content"] if c["contentType"] == "text/cql")
    return base64.b64decode(data).decode()


def valueset_urls(bundle: dict[str, Any]) -> list[str]:
    """Every value set the measure needs, from its effective data requirements and its CQL."""
    urls: set[str] = set()
    for lib in [*the_measure(bundle).get("contained", []), *resources(bundle, "Library")]:
        for ra in lib.get("relatedArtifact", []):
            if "/ValueSet/" in ra.get("resource", ""):
                urls.add(ra["resource"])
        for dr in lib.get("dataRequirement", []):
            for cf in dr.get("codeFilter", []):
                if cf.get("valueSet"):
                    urls.add(cf["valueSet"])
        if lib.get("resourceType") == "Library" and any(
            c["contentType"] == "text/cql" for c in lib.get("content", [])
        ):
            urls.update(re.findall(r"^valueset \"[^\"]+\": '([^']+)'", cql_text(lib), re.M))
    return sorted({u.split("|")[0] for u in urls})


def oid(url: str) -> str:
    return url.rstrip("/").rsplit("/", 1)[-1]


def populations(report: dict[str, Any]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for group in report.get("group", []):
        for pop in group.get("population", []):
            code = pop["code"]["coding"][0]["code"]
            counts[code] = counts.get(code, 0) + pop.get("count", 0)
    return counts


def errors_in(report: dict[str, Any]) -> list[str]:
    return [
        i.get("diagnostics", "")
        for c in report.get("contained", [])
        if c.get("resourceType") == "OperationOutcome"
        for i in c.get("issue", [])
    ]


# --- fetch ---------------------------------------------------------------------------------


def git(*args: str, cwd: Path | None = None) -> str:
    proc = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise EcqmError(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
    return proc.stdout.strip()


def cmd_fetch(args: argparse.Namespace) -> None:
    m = manifest()
    chosen = selected(m, args.measures)
    for name, src in m["sources"].items():
        wanted = [v for v in chosen.values() if v["source"] == name]
        if not wanted:
            continue
        dest = SOURCES / name
        if not (dest / ".git").exists():
            print(f"Cloning {src['repo']} (sparse, blobless)…")
            dest.parent.mkdir(parents=True, exist_ok=True)
            git("clone", "--quiet", "--filter=blob:none", "--no-checkout", src["repo"], str(dest))
        paths = sorted(
            {"/" + v["bundle"] for v in wanted} | {"/" + v["tests"].rstrip("/") + "/" for v in wanted}
        )
        git("sparse-checkout", "set", "--no-cone", *paths, cwd=dest)
        rev = src["revision"]
        try:
            git("cat-file", "-e", f"{rev}^{{commit}}", cwd=dest)
        except EcqmError:
            git("fetch", "--quiet", "origin", rev, cwd=dest)
        git("-c", "advice.detachedHead=false", "checkout", "--quiet", "--detach", rev, cwd=dest)
        print(f"  {name} @ {rev[:12]} ({src['license']})")

    MEASURES.mkdir(parents=True, exist_ok=True)
    for key, spec in chosen.items():
        src = m["sources"][spec["source"]]
        path = SOURCES / spec["source"] / spec["bundle"]
        if spec.get("member"):
            with zipfile.ZipFile(path) as z:
                raw = z.read(spec["member"])
        else:
            raw = path.read_bytes()
        bundle = json.loads(raw)
        measure = the_measure(bundle)
        if measure.get("version") != spec["version"]:
            raise EcqmError(f"{key}: expected version {spec['version']}, bundle has {measure.get('version')}")
        (MEASURES / f"{key}.json").write_bytes(raw)
        provenance = {
            "measure": key,
            "url": measure["url"],
            "version": measure["version"],
            "source": src["repo"],
            "revision": src["revision"],
            "path": spec["bundle"] + (f"!{spec['member']}" if spec.get("member") else ""),
            "license": src["license"],
            "sha256": hashlib.sha256(raw).hexdigest(),
            "fetched": datetime.now(UTC).isoformat(timespec="seconds"),
        }
        (MEASURES / f"{key}.provenance.json").write_text(json.dumps(provenance, indent=2) + "\n")
        libs = resources(bundle, "Library")
        print(
            f"  {key} {measure['version']}: Measure + {len(libs)} libraries, {len(valueset_urls(bundle))} value sets"
        )

    qi = m["qicore"]
    pkg_dir = DATA / f"qicore-{qi['version']}"
    if not (pkg_dir / "package" / "package.json").exists():
        print(f"Downloading {qi['package']}#{qi['version']}…")
        r = httpx.get(qi["url"], follow_redirects=True, timeout=300)
        r.raise_for_status()
        tgz = DATA / f"qicore-{qi['version']}.tgz"
        tgz.write_bytes(r.content)
        pkg_dir.mkdir(parents=True, exist_ok=True)
        with tarfile.open(tgz) as t:
            t.extractall(pkg_dir, filter="data")
    print(f"  QI-Core {qi['version']} package in {pkg_dir.relative_to(ROOT)}")


# --- valuesets -----------------------------------------------------------------------------


def expand(c: httpx.Client, vsac: str, manifest_url: str, url: str) -> dict[str, Any]:
    """Expand one VSAC value set, paging through results (VSAC returns at most 1000 codes)."""
    contains: list[dict[str, Any]] = []
    while True:
        r = c.get(
            f"{vsac}/ValueSet/{oid(url)}/$expand",
            params={"manifest": manifest_url, "offset": len(contains), "count": 1000},
        )
        if r.status_code == 401:
            raise EcqmError("VSAC rejected the UMLS API key (401). Check UMLS_API_KEY in .env.")
        if r.status_code != 200:
            raise EcqmError(f"VSAC $expand {oid(url)} failed ({r.status_code}): {outcome(r)}")
        vs = r.json()
        page = vs["expansion"].get("contains", [])
        contains += page
        total = vs["expansion"].get("total", len(contains))
        if not page or len(contains) >= total:
            break
    vs["id"] = oid(url)
    vs["expansion"]["contains"] = contains
    vs["expansion"]["total"] = len(contains)
    vs["expansion"]["parameter"] = [
        p for p in vs["expansion"].get("parameter", []) if p["name"] not in ("offset", "count")
    ] + [{"name": "manifest", "valueUri": manifest_url}]
    expanded: dict[str, Any] = vs
    return expanded


def cmd_valuesets(args: argparse.Namespace) -> None:
    load_dotenv()
    key = os.environ.get("UMLS_API_KEY")
    if not key:
        raise EcqmError(
            "UMLS_API_KEY is not set. Get a free key at https://uts.nlm.nih.gov/uts/profile "
            "and put `UMLS_API_KEY=...` in .env at the repo root."
        )
    m = manifest()
    term = m["terminology"]
    urls = sorted({u for k in selected(m, args.measures) for u in valueset_urls(measure_bundle(k))})
    VALUESETS.mkdir(parents=True, exist_ok=True)
    fetched = cached = 0
    with httpx.Client(auth=("apikey", key), headers={"Accept": "application/fhir+json"}, timeout=120) as c:
        for url in urls:
            path = VALUESETS / f"{oid(url)}.json"
            if path.exists() and not args.refresh:
                cached += 1
                continue
            vs = expand(c, term["vsac"], term["manifest"], url)
            path.write_text(json.dumps(vs))
            fetched += 1
            print(f"  {vs['name'][:55]:55} {vs.get('version', ''):>10}  {vs['expansion']['total']:5} codes")
    print(
        f"{len(urls)} value sets ({fetched} expanded from VSAC, {cached} cached) in {VALUESETS.relative_to(ROOT)}"
    )


# --- load ----------------------------------------------------------------------------------


def cmd_load(args: argparse.Namespace) -> None:
    m = manifest()
    loaded: dict[str, str] = {}
    with fhir_client(args.fhir_url) as c:
        for key in selected(m, args.measures):
            bundle = measure_bundle(key)
            content = resources(bundle, "Measure", "Library")
            for r in content:
                ref = f"{r['resourceType']}/{r['id']}"
                if loaded.get(ref, r.get("version")) != r.get("version"):
                    raise EcqmError(
                        f"{key}: {ref} {r.get('version')} conflicts with {loaded[ref]} from another measure"
                    )
                loaded[ref] = r.get("version", "")
            missing = [u for u in valueset_urls(bundle) if not (VALUESETS / f"{oid(u)}.json").exists()]
            if missing:
                raise EcqmError(
                    f"{key}: {len(missing)} value sets not expanded; run `ecqm.py valuesets` first"
                )
            valuesets = [
                json.loads((VALUESETS / f"{oid(u)}.json").read_text()) for u in valueset_urls(bundle)
            ]
            transaction(
                c,
                [
                    {"resource": r, "request": {"method": "PUT", "url": f"{r['resourceType']}/{r['id']}"}}
                    for r in [*content, *valuesets]
                ],
            )
            libs = sum(r["resourceType"] == "Library" for r in content)
            print(
                f"  {key}: Measure/{the_measure(bundle)['id']}, {libs} libraries, {len(valuesets)} value sets"
            )


# --- test ----------------------------------------------------------------------------------


def test_cases(spec: dict[str, Any]) -> list[Path]:
    root = SOURCES / spec["source"] / spec["tests"]
    if not root.exists():
        raise EcqmError(f"{root} is missing; run `ecqm.py fetch` first")
    pattern = re.compile(rf"-v{re.escape(spec['version'])}-.+\.json$")
    return sorted(p for p in root.glob("*/*.json") if pattern.search(p.name))


def missing_references(c: httpx.Client, entries: dict[str, dict[str, Any]]) -> list[str]:
    """References (e.g. Practitioner/example) that neither the test cases nor the server have.
    HAPI enforces referential integrity on write, so these get empty placeholder resources."""
    refs = set(
        re.findall(
            r'"reference":\s*"([A-Z][A-Za-z]+/[A-Za-z0-9\-.]{1,64})"',
            json.dumps([e["resource"] for e in entries.values()]),
        )
    )
    missing = []
    for ref in sorted(refs - entries.keys()):
        if c.get(ref).status_code in (404, 410):
            missing.append(ref)
    return missing


def run_case(
    c: httpx.Client,
    measure_id: str,
    library_id: str,
    criteria: dict[str, str],
    case: tuple[str, str, dict[str, Any]],
) -> dict[str, Any]:
    name, pid, expected = case
    period = expected["period"]
    actual = evaluate_subject(c, measure_id, f"Patient/{pid}", period["start"], period["end"])
    exp, act, errors = populations(expected), populations(actual), errors_in(actual)
    result: dict[str, Any] = {"name": name, "expected": exp, "actual": act, "errors": errors, "library": None}
    if mismatched(exp, act) or errors:
        # Re-check the same CQL with MADiE's millisecond-precision Measurement Period.
        result["library"] = library_populations(c, library_id, pid, period, criteria)
    return result


def population_criteria(bundle: dict[str, Any]) -> dict[str, str]:
    """Population code → the CQL definition that computes it (e.g. numerator → "Numerator")."""
    return {
        p["code"]["coding"][0]["code"]: p["criteria"]["expression"]
        for g in the_measure(bundle).get("group", [])
        for p in g.get("population", [])
        if p.get("criteria", {}).get("expression")
    }


def mismatched(expected: dict[str, int], actual: dict[str, int]) -> bool:
    return any(actual.get(code, 0) != count for code, count in expected.items())


def library_populations(
    c: httpx.Client, library_id: str, pid: str, period: dict[str, str], criteria: dict[str, str]
) -> dict[str, int] | None:
    """Evaluate the population definitions with Library/$evaluate, passing the Measurement Period
    at millisecond precision the way MADiE does (Measure/$evaluate-measure cannot)."""
    start, end = period["start"][:10], period["end"][:10]
    body = {
        "resourceType": "Parameters",
        "parameter": [
            {"name": "subject", "valueString": f"Patient/{pid}"},
            *({"name": "expression", "valueString": expr} for expr in criteria.values()),
            {
                "name": "parameters",
                "resource": {
                    "resourceType": "Parameters",
                    "parameter": [
                        {
                            "name": "Measurement Period",
                            "valuePeriod": {"start": f"{start}T00:00:00.000Z", "end": f"{end}T23:59:59.999Z"},
                        }
                    ],
                },
            },
        ],
    }
    r = c.post(f"Library/{library_id}/$evaluate", json=body)
    if r.status_code != 200:
        return None
    values = {p["name"]: p.get("valueBoolean") for p in r.json().get("parameter", [])}
    return {code: int(bool(values.get(expr))) for code, expr in criteria.items()}


def evaluate_subject(c: httpx.Client, measure_id: str, subject: str, start: str, end: str) -> dict[str, Any]:
    r = c.get(
        f"Measure/{measure_id}/$evaluate-measure",
        params={"subject": subject, "periodStart": start, "periodEnd": end},
    )
    if r.status_code != 200:
        raise EcqmError(f"$evaluate-measure {subject} failed ({r.status_code}): {outcome(r)}")
    report: dict[str, Any] = r.json()
    return report


def cmd_test(args: argparse.Namespace) -> None:
    m = manifest()
    failures: list[str] = []
    with fhir_client(args.fhir_url) as c:
        for key, spec in selected(m, args.measures).items():
            measure_id = the_measure(measure_bundle(key))["id"]
            cases = []
            entries: dict[str, dict[str, Any]] = {}
            for path in test_cases(spec):
                bundle = json.loads(path.read_text())
                expected = next((r for r in resources(bundle) if r["resourceType"] == "MeasureReport"), None)
                patient = next((r for r in resources(bundle) if r["resourceType"] == "Patient"), None)
                if not expected or not patient:
                    continue
                name = path.stem.split(f"-v{spec['version']}-", 1)[-1]
                cases.append((name, patient["id"], expected))
                for r in resources(bundle):
                    if r["resourceType"] != "MeasureReport":
                        ref = f"{r['resourceType']}/{r['id']}"
                        entries[ref] = {"resource": r, "request": {"method": "PUT", "url": ref}}
            stubs = missing_references(c, entries)
            for ref in stubs:
                rtype, rid = ref.split("/", 1)
                entries[ref] = {
                    "resource": {"resourceType": rtype, "id": rid},
                    "request": {"method": "PUT", "url": ref},
                }
            note = f", plus {len(stubs)} placeholders for references the cases leave out" if stubs else ""
            print(f"{key}: loading {len(cases)} MADiE test cases ({len(entries)} resources{note})…")
            transaction(c, list(entries.values()))

            criteria = population_criteria(measure_bundle(key))
            library_id = main_library(measure_bundle(key))["id"]

            try:
                with ThreadPoolExecutor(max_workers=args.workers) as pool:
                    results = list(pool.map(partial(run_case, c, measure_id, library_id, criteria), cases))
            finally:
                if not args.keep:
                    transaction(c, [{"request": {"method": "DELETE", "url": ref}} for ref in entries])
            failed = [r for r in results if r["errors"] or mismatched(r["expected"], r["actual"])]
            precision = [
                r for r in failed if r["library"] is not None and not mismatched(r["expected"], r["library"])
            ]
            real = [r for r in failed if r not in precision]
            print(f"  {len(results) - len(failed)}/{len(results)} passed via $evaluate-measure", end="")
            print(
                f"; {len(precision)} more pass with a millisecond Measurement Period (see below)"
                if precision
                else ""
            )
            for r in real:
                diff = ", ".join(
                    f"{SHORT.get(code, code)} expected {count} got {r['actual'].get(code, 0)}"
                    for code, count in r["expected"].items()
                    if r["actual"].get(code, 0) != count
                )
                err = f" — {r['errors'][0].split('Message: ')[-1][:140]}" if r["errors"] else ""
                print(f"  FAIL {r['name']}: {diff or 'error'}{err}")
            if precision:
                print(
                    "  PRECISION: HAPI evaluates periodStart/periodEnd at second precision; these cases put data\n"
                    "  at the last millisecond of a window (e.g. 23:59:59.000) and only pass at millisecond\n"
                    "  precision: "
                    + ", ".join(r["name"] for r in precision[:6])
                    + (" …" if len(precision) > 6 else "")
                )
            if not args.keep:
                print(f"  removed the test resources ({len(entries)}); use --keep to inspect them")
            failures += [f"{key} {r['name']}" for r in real]
    if failures:
        # Precision-only cases (see above) are a known HAPI limitation, not failures.
        raise EcqmError(f"{len(failures)} test case(s) failed: {', '.join(failures[:10])}")


# --- prepare -------------------------------------------------------------------------------


def qicore_mapping(m: dict[str, Any]) -> dict[str, str]:
    """US Core profile URL → the QI-Core profile built directly on it (e.g. us-core-encounter →
    qicore-encounter). Derived from the QI-Core package so it follows the pinned version."""
    pkg = DATA / f"qicore-{m['qicore']['version']}" / "package"
    if not pkg.exists():
        raise EcqmError(f"{pkg} is missing; run `ecqm.py fetch` first")
    mapping: dict[str, str] = {}
    for path in pkg.glob("StructureDefinition-*.json"):
        sd = json.loads(path.read_text())
        base = sd.get("baseDefinition", "")
        if sd.get("derivation") != "constraint" or not base.startswith(US_CORE):
            continue
        # Several QI-Core profiles can share a base (qicore-procedure, qicore-procedurenotdone);
        # the positive one has the same name as its US Core base.
        if sd["url"].rsplit("/", 1)[1] == "qicore-" + base.rsplit("/", 1)[1].removeprefix("us-core-"):
            mapping[base] = sd["url"]
    return mapping


def tag(resource: dict[str, Any], code: str, display: str) -> None:
    tags = resource.setdefault("meta", {}).setdefault("tag", [])
    if not any(t.get("system") == TAG_SYSTEM and t.get("code") == code for t in tags):
        tags.append({"system": TAG_SYSTEM, "code": code, "display": display})


def count(c: httpx.Client, rtype: str, params: dict[str, Any] | None = None) -> int:
    r = c.get(rtype, params={**(params or {}), "_summary": "count"})
    r.raise_for_status()
    return int(r.json().get("total", 0))


def prepare_resource(
    r: dict[str, Any], mapping: dict[str, str], medications: dict[str, dict[str, Any]]
) -> tuple[bool, bool]:
    """Declare QI-Core profiles next to US Core ones, and inline medication codes. Returns
    (declared, inlined); the resource is modified in place."""
    declared = inlined = False
    profiles = r.setdefault("meta", {}).setdefault("profile", [])
    for p in list(profiles):
        q = mapping.get(p)
        if q and q not in profiles:
            profiles.append(q)
            declared = True
    if declared:
        tag(r, "qicore-declared", "QI-Core profile declared alongside US Core")
    ref = (r.get("medicationReference") or {}).get("reference", "")
    if r["resourceType"] == "MedicationRequest" and ref.startswith("Medication/"):
        med = medications.get(ref.split("/", 1)[1])
        if med and med.get("code"):
            del r["medicationReference"]
            r["medicationCodeableConcept"] = med["code"]
            tag(r, "medication-inlined", "medicationReference replaced by the Medication's code")
            inlined = True
    return declared, inlined


def cmd_prepare(args: argparse.Namespace) -> None:
    from kindling_bulk import bulk_export

    mapping = qicore_mapping(manifest())
    types = sorted({json.loads(p.read_text())["type"] for p in _profile_files(mapping)})
    # Medications are not declared QI-Core. Under QI-Core, [MedicationRequest: X] also looks for
    # prescriptions coded through medicationReference by retrieving [Medication: X] once per
    # MedicationRequest; with QI-Core Medications on the server that took 19 minutes for one
    # patient. Inlining the codes (below) makes the Medication side unnecessary.
    mapping.pop(US_CORE + "us-core-medication", None)
    # Read through Bulk Data $export rather than paged searches: HAPI's paging can stop early
    # on large result sets (we saw a search return 2,238 of 36,871 Observations).
    print(f"Exporting {len(types)} resource types with $export…", flush=True)
    export = bulk_export(args.fhir_url, DATA / "prepare-export", types=types)
    files = export.by_type()

    def read(rtype: str) -> list[dict[str, Any]]:
        return [json.loads(line) for path in files.get(rtype, []) for line in path.open() if line.strip()]

    medications = {r["id"]: r for r in read("Medication")}
    with fhir_client(args.fhir_url) as c:
        for rtype in types:
            found = read(rtype)
            batch: list[dict[str, Any]] = []
            declared = inlined = 0
            for r in found:
                d, i = prepare_resource(r, mapping, medications)
                declared += d
                inlined += i
                if d or i:
                    batch.append({"resource": r, "request": {"method": "PUT", "url": f"{rtype}/{r['id']}"}})
                if len(batch) >= args.batch:
                    transaction(c, batch)
                    batch = []
            transaction(c, batch)
            total = count(c, rtype)
            if not found and not total:
                continue
            note = f"  (! exported {len(found)} of {total})" if len(found) != total else ""
            extra = f", {inlined} medication codes inlined" if inlined else ""
            print(f"  {rtype:20} {len(found):6} checked, {declared:6} QI-Core profiles declared{extra}{note}")
    print("Done. Re-running is safe: resources already prepared are left alone.")


def _profile_files(mapping: dict[str, str]) -> list[Path]:
    names = {u.rsplit("/", 1)[1] for u in mapping.values()}
    pkg = next(DATA.glob("qicore-*/package"))
    return [
        p
        for p in pkg.glob("StructureDefinition-*.json")
        if p.stem.removeprefix("StructureDefinition-") in names
    ]


# --- evaluate ------------------------------------------------------------------------------


def tuva_counts(measure_id: str) -> dict[str, Any] | None:
    warehouse = ROOT / ".kindling" / "warehouse" / "kindling.duckdb"
    if not warehouse.exists():
        return None
    import duckdb

    with duckdb.connect(str(warehouse), read_only=True) as con:
        row = con.execute(
            "select denominator_sum, numerator_sum, exclusion_sum, performance_rate "
            "from quality_measures.summary_counts where measure_id = ?",
            [measure_id],
        ).fetchone()
    if not row:
        return None
    return {"denominator": row[0], "numerator": row[1], "exclusions": row[2], "rate": row[3]}


def patient_ids(c: httpx.Client, base_url: str) -> list[str]:
    ids = [r["id"] for r in search_all(c, "Patient", {"_count": 1000, "_elements": "id"})]
    if len(ids) < count(c, "Patient"):  # HAPI paging can stop early; fall back to $export
        from kindling_bulk import bulk_export

        export = bulk_export(base_url, DATA / "patients-export", types=["Patient"])
        ids = [
            json.loads(line)["id"]
            for p in export.by_type().get("Patient", [])
            for line in p.open()
            if line.strip()
        ]
    return sorted(ids)


def proportion(counts: dict[str, int]) -> float | None:
    den = (
        counts.get("denominator", 0)
        - counts.get("denominator-exclusion", 0)
        - counts.get("denominator-exception", 0)
    )
    num = counts.get("numerator", 0) - counts.get("numerator-exclusion", 0)
    return num / den if den > 0 else None


def evaluate_population(c: httpx.Client, measure_id: str, start: str, end: str) -> dict[str, Any]:
    """One $evaluate-measure call for everyone. HAPI holds every patient's results in memory:
    with the stack's 3 GB container it ran out of heap on 107 patients."""
    r = c.get(
        f"Measure/{measure_id}/$evaluate-measure",
        params={"periodStart": start, "periodEnd": end, "reportType": "subject-list"},
    )
    if r.status_code != 200:
        raise EcqmError(f"$evaluate-measure failed ({r.status_code}): {outcome(r)}")
    report: dict[str, Any] = r.json()
    return {
        "counts": populations(report),
        "patients": {},
        "errors": {"*": errors_in(report)},
        "report": report,
    }


def evaluate_each(c: httpx.Client, measure_id: str, pids: list[str], start: str, end: str) -> dict[str, Any]:
    """$evaluate-measure one patient at a time, adding up the populations here."""
    counts: Counter[str] = Counter()
    members: dict[str, list[str]] = {}
    errors: dict[str, list[str]] = {}
    t = time.time()
    for i, pid in enumerate(pids, 1):
        report = evaluate_subject(c, measure_id, f"Patient/{pid}", start, end)
        for code, n in populations(report).items():
            counts[code] += n
            if n:
                members.setdefault(code, []).append(pid)
        if errs := errors_in(report):
            errors[pid] = errs
        if i % 25 == 0 or i == len(pids):
            print(f"  {i}/{len(pids)} patients ({time.time() - t:.0f}s)", flush=True)
    return {"counts": dict(counts), "patients": members, "errors": errors}


def cmd_evaluate(args: argparse.Namespace) -> None:
    m = manifest()
    start = args.period_start or m["measurement_period"]["start"]
    end = args.period_end or m["measurement_period"]["end"]
    REPORTS.mkdir(parents=True, exist_ok=True)
    rows = []
    with fhir_client(args.fhir_url) as c:
        pids = [] if args.population else patient_ids(c, args.fhir_url)
        for key, spec in selected(m, args.measures).items():
            measure_id = the_measure(measure_bundle(key))["id"]
            who = "the population in one call" if args.population else f"{len(pids)} patients"
            print(f"{key}: evaluating {who}, {start} to {end}…", flush=True)
            t = time.time()
            if args.population:
                result = evaluate_population(c, measure_id, start, end)
            else:
                result = evaluate_each(c, measure_id, pids, start, end)
            secs = time.time() - t
            score = proportion(result["counts"])
            summary = {
                "measure": key,
                "measure_url": the_measure(measure_bundle(key))["url"],
                "period": {"start": start, "end": end},
                "evaluated": datetime.now(UTC).isoformat(timespec="seconds"),
                "seconds": round(secs, 1),
                "counts": result["counts"],
                "score": score,
                "patients": result["patients"],
                "errors": result["errors"],
            }
            if "report" in result:
                (REPORTS / f"{key}.measurereport.json").write_text(json.dumps(result["report"], indent=1))
            (REPORTS / f"{key}.json").write_text(json.dumps(summary, indent=1) + "\n")
            failed = {pid: e for pid, e in result["errors"].items() if e}
            for msg, n in Counter(e[0].split("Message: ")[-1] for e in failed.values()).most_common(3):
                print(f"  ! {n} patients: {msg[:150]}")
            rows.append((key, spec, result["counts"], score, secs, len(failed)))
    print()
    present = [p for p in POPULATIONS if any(p in row[2] for row in rows)]
    print(
        f"{'measure':8} "
        + " ".join(f"{SHORT[p]:>8}" for p in present)
        + f" {'score':>7} {'errors':>6} {'time':>6}"
    )
    for key, _spec, counts, score, secs, nerr in rows:
        cells = " ".join(f"{counts.get(p, 0):>8}" for p in present)
        shown = "-" if score is None else f"{score:.1%}"
        print(f"{key:8} {cells} {shown:>7} {nerr:>6} {secs:5.0f}s")
    for key, spec, *_ in rows:
        if spec.get("tuva") and (tv := tuva_counts(spec["tuva"])):
            print(
                f"\n{key} vs. Tuva {spec['tuva']} (SQL over the warehouse): denominator {tv['denominator']}, "
                f"numerator {tv['numerator']}, exclusions {tv['exclusions']}, rate {tv['rate']}"
            )
    print(f"\nResults (counts and which patients are in each population) in {REPORTS.relative_to(ROOT)}/")


# --- explain -------------------------------------------------------------------------------


def summarize(param: dict[str, Any]) -> str:
    if "resource" in param:
        r = param["resource"]
        return f"{r['resourceType']}/{r.get('id', '')}"
    for k, v in param.items():
        if k.startswith("value"):
            if isinstance(v, dict):
                if "value" in v:
                    return f"{v['value']} {v.get('unit', '')}".strip()
                if "start" in v or "end" in v:
                    return f"{v.get('start', '…')} to {v.get('end', '…')}"
                if "coding" in v:
                    return str(v["coding"][0].get("display") or v["coding"][0].get("code", ""))
            return str(v)
        if k == "_valueBoolean":
            ext = v.get("extension", [{}])[0]
            return "[] (empty list)" if ext.get("url", "").endswith("cqf-isEmptyList") else "null"
    return json.dumps(param)[:80]


def library_results(
    c: httpx.Client, library: dict[str, Any], patient: str, start: str, end: str
) -> dict[str, list[dict[str, Any]]]:
    """Every definition in `library` evaluated for one patient (Library/$evaluate), by name."""
    body = {
        "resourceType": "Parameters",
        "parameter": [
            {"name": "subject", "valueString": f"Patient/{patient}"},
            {
                "name": "parameters",
                "resource": {
                    "resourceType": "Parameters",
                    "parameter": [
                        {
                            "name": "Measurement Period",
                            "valuePeriod": {"start": f"{start}T00:00:00", "end": f"{end}T23:59:59"},
                        }
                    ],
                },
            },
        ],
    }
    r = c.post(f"Library/{library['id']}/$evaluate", json=body)
    if r.status_code != 200:
        raise EcqmError(f"Library/$evaluate failed ({r.status_code}): {outcome(r)}")
    results: dict[str, list[dict[str, Any]]] = {}
    for p in r.json().get("parameter", []):
        results.setdefault(p["name"], []).append(p)
    return results


def definition_order(library: dict[str, Any], names: Any) -> list[str]:
    """Population definitions first, in the order a measure applies them (Initial Population,
    Denominator, …), then the rest in the order the CQL defines them."""
    order = re.findall(r'^define (?:function )?"([^"]+)"', cql_text(library), re.M)
    return sorted(
        names,
        key=lambda n: (
            POP_NAMES.index(n) if n in POP_NAMES else len(POP_NAMES),
            order.index(n) if n in order else 999,
        ),
    )


def cmd_explain(args: argparse.Namespace) -> None:
    m = manifest()
    selected(m, [args.measure])
    library = main_library(measure_bundle(args.measure))
    start = args.period_start or m["measurement_period"]["start"]
    end = args.period_end or m["measurement_period"]["end"]
    with fhir_client(args.fhir_url) as c:
        results = library_results(c, library, args.patient, start, end)
    print(f"{args.measure} for Patient/{args.patient}, Measurement Period {start} to {end}\n")
    for name in definition_order(library, results):
        if name.startswith("SDE") and not args.all:
            continue
        values = [summarize(p) for p in results[name]]
        shown = (
            values[0]
            if len(values) == 1
            else f"{len(values)} items: " + ", ".join(values[:3]) + (" …" if len(values) > 3 else "")
        )
        mark = "▶" if name in POP_NAMES else " "
        print(f"{mark} {name[:60]:60} {shown}")


def trace(library: dict[str, Any], results: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    """`explain` as data: each definition's result, with the resources it refers to."""
    out = []
    for name in definition_order(library, results):
        if name.startswith("SDE"):
            continue
        params = results[name]
        refs = [
            f"{p['resource']['resourceType']}/{p['resource'].get('id', '')}"
            for p in params
            if "resource" in p
        ]
        out.append(
            {
                "name": name,
                "population": name in POP_NAMES,
                "values": [summarize(p) for p in params],
                "refs": refs,
            }
        )
    return out


def cmd_trace(args: argparse.Namespace) -> None:
    """Explain every patient in each measure's Initial Population, for the portal's patient pages.

    Traces hold each CQL definition's result and the ids of the patient's own resources it used:
    no value set content, so they're safe to publish (unlike the expanded value sets themselves).
    """
    m = manifest()
    for key in selected(m, args.measures):
        report_path = REPORTS / f"{key}.json"
        if not report_path.exists():
            raise EcqmError(f"{report_path} is missing; run `ecqm.py evaluate` first")
        report = json.loads(report_path.read_text())
        start, end = report["period"]["start"], report["period"]["end"]
        library = main_library(measure_bundle(key))
        pids = report["patients"].get("initial-population", [])
        out = TRACES / key
        out.mkdir(parents=True, exist_ok=True)
        print(f"{key}: tracing {len(pids)} patients in the Initial Population…", flush=True)
        t = time.time()
        failed = 0
        with fhir_client(args.fhir_url) as c:
            for i, pid in enumerate(pids, 1):
                try:
                    results = library_results(c, library, pid, start, end)
                except (EcqmError, httpx.HTTPError) as exc:
                    failed += 1
                    print(f"  ! Patient/{pid}: {str(exc)[:150]}")
                    continue
                doc = {
                    "measure": key,
                    "patient": pid,
                    "period": report["period"],
                    "library": library["url"],
                    "definitions": trace(library, results),
                }
                (out / f"{pid}.json").write_text(json.dumps(doc, indent=1) + "\n")
                if i % 25 == 0 or i == len(pids):
                    print(f"  {i}/{len(pids)} patients ({time.time() - t:.0f}s)", flush=True)
        if failed:
            raise EcqmError(f"{key}: {failed} of {len(pids)} traces failed")
    print(f"\nTraces in {TRACES.relative_to(ROOT)}/")


# The population definitions, in the order a measure applies them.
POP_NAMES = [
    "Initial Population",
    "Denominator",
    "Denominator Exclusions",
    "Denominator Exceptions",
    "Numerator",
    "Numerator Exclusions",
]


# --- cli -----------------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="ecqm.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--fhir-url",
        default=os.environ.get("KINDLING_FHIR_URL", "http://localhost:8080/fhir"),
        help="FHIR server base URL (default: %(default)s)",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    def with_measures(p: argparse.ArgumentParser) -> argparse.ArgumentParser:
        p.add_argument("measures", nargs="*", help="Measure keys from content/ecqm.yaml (default: all)")
        return p

    with_measures(
        sub.add_parser("fetch", help="Fetch pinned measure content, test cases and the QI-Core package")
    )
    vs = with_measures(sub.add_parser("valuesets", help="Expand the measures' value sets from VSAC"))
    vs.add_argument("--refresh", action="store_true", help="Re-expand value sets that are already cached")
    with_measures(sub.add_parser("load", help="Load Measures, Libraries and ValueSets into the FHIR server"))
    t = with_measures(sub.add_parser("test", help="Run MADiE test cases and compare with expected results"))
    t.add_argument("--workers", type=int, default=1, help="Parallel evaluations (default: %(default)s)")
    t.add_argument("--keep", action="store_true", help="Leave the test patients on the server")
    p = sub.add_parser("prepare", help="Declare QI-Core profiles and inline medication codes on server data")
    p.add_argument("--batch", type=int, default=250, help="Resources per transaction (default: %(default)s)")
    for name in ("evaluate", "explain"):
        sp = sub.add_parser(
            name,
            help={
                "evaluate": "Evaluate measures over the whole population",
                "explain": "Show every CQL definition's result for one patient",
            }[name],
        )
        if name == "evaluate":
            with_measures(sp)
            sp.add_argument(
                "--population",
                action="store_true",
                help="One $evaluate-measure call for the whole population (needs much more HAPI memory)",
            )
        else:
            sp.add_argument("measure", help="Measure key, e.g. CMS165")
            sp.add_argument("patient", help="Patient id on the FHIR server")
            sp.add_argument("--all", action="store_true", help="Include supplemental data elements")
        sp.add_argument("--period-start", help="Override the Measurement Period start (YYYY-MM-DD)")
        sp.add_argument("--period-end", help="Override the Measurement Period end (YYYY-MM-DD)")

    with_measures(
        sub.add_parser("trace", help="Explain every patient in the Initial Population (for the portal)")
    )

    args = parser.parse_args(argv)
    handlers = {
        "fetch": cmd_fetch,
        "valuesets": cmd_valuesets,
        "load": cmd_load,
        "test": cmd_test,
        "prepare": cmd_prepare,
        "evaluate": cmd_evaluate,
        "explain": cmd_explain,
        "trace": cmd_trace,
    }
    try:
        handlers[args.cmd](args)
    except (EcqmError, httpx.HTTPError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
