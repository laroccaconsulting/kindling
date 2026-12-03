# Your first eCQM

This walkthrough runs real CMS electronic clinical quality measures (eCQMs), written in CQL,
against the patients from [Zero to dashboard](zero-to-dashboard.md), on the HAPI FHIR server
in the Kindling stack. By the end you will have:

1. **Fetched** three published measures from their upstream repository, pinned to a commit.
2. **Expanded** their value sets from VSAC with your own UMLS key.
3. **Loaded** the measures into HAPI and **checked the engine** against the measure authors'
   own test cases.
4. **Prepared** the Synthea data so QI-Core CQL can see it.
5. **Evaluated** the measures over the population, and **traced** patients through the logic.
6. **Compared** one measure with Tuva's SQL implementation of the same measure.

Along the way you will hit the problems everyone hits the first time: profiles, value sets,
measurement periods, engine quirks and at least one bug in a published measure. Each one is
explained where it shows up, with the evidence, so you can recognise it in your own work.

## The measures

| Key | Measure | Why it's here |
|---|---|---|
| CMS165 | Controlling High Blood Pressure | The classic first eCQM: a diagnosis, visits and vital signs. |
| CMS122 | Diabetes: Glycemic Status Assessment Greater Than 9% | An *inverse* measure (lower is better) built on lab results. |
| CMS68 | Documentation of Current Medications | Tuva implements it too (as MIPS 130), so we can compare CQL with SQL. |

All three come from [`cqframework/ecqm-content-qicore-2025`](https://github.com/cqframework/ecqm-content-qicore-2025)
(CC0). It publishes the measures CMS authored in MADiE (the Measure Authoring Development
Integrated Environment) for the 2026 reporting period, written against **QI-Core 6.0.0**, the
FHIR profiles for quality measurement, which build on US Core 6.1.0.

`content/ecqm.yaml` records where everything comes from: repository, commit, path, license, FHIR
and QI-Core versions, the VSAC release, and the Tuva equivalent where there is one. Kindling keeps
pointers, not copies.

## Prerequisites

- The stack and data from [Zero to dashboard](zero-to-dashboard.md): HAPI running
  (`uv run kindling up --profile core`) with the 100-patient Synthea population loaded. Build the
  warehouse too if you want the Tuva comparison in step 8.
- `git`.
- A free **UMLS account** for value sets. Sign up at <https://uts.nlm.nih.gov/uts/signup-login>
  and copy the API key from your [UTS profile](https://uts.nlm.nih.gov/uts/profile). Put it in a
  `.env` file at the root of the checkout (it is gitignored), without echoing it to the terminal:

  ```bash
  # zsh (macOS default). In bash: read -rsp "UMLS API key: " k
  read -rs "k?UMLS API key: " && printf 'UMLS_API_KEY=%s\n' "$k" > .env && chmod 600 .env && unset k
  ```

  Or create `.env` in your editor with the single line `UMLS_API_KEY=<your key>`. Never commit
  the key or paste it into logs you share.

The end-to-end pipeline workflow runs every step below on each push to `main` and each pull
request, using the project's UMLS key stored as a repository secret (`UMLS_API_KEY`); the job
summary shows the test-case and population results.

Every command below is `uv run python scripts/ecqm.py <command>`. Commands take measure keys
(`CMS165 CMS68`) and default to all three. Downloads and results go to `.kindling/ecqm/`.

## 1. Fetch the content

```bash
uv run python scripts/ecqm.py fetch
```

```text
Cloning https://github.com/cqframework/ecqm-content-qicore-2025 (sparse, blobless)…
  ecqm-content-qicore-2025 @ d4e0edd01b7d (CC0-1.0)
  CMS165 0.5.000: Measure + 10 libraries, 33 value sets
  CMS122 0.5.000: Measure + 9 libraries, 26 value sets
  CMS68 0.3.000: Measure + 4 libraries, 5 value sets
Downloading hl7.fhir.us.qicore#6.0.0…
  QI-Core 6.0.0 package in .kindling/ecqm/qicore-6.0.0
```

This is a sparse git checkout of just the files the manifest names, at the pinned commit (a few
seconds, ~40 MB). Next to each measure it writes `<measure>.provenance.json` with the source,
commit, path, license and SHA-256 of the file it used.

**Use the MADiE export.** That repository has two copies of each measure:

- `bundles/mat/<measure>-R2-MeasureExport/…-FHIR.json` is the export from MADiE: the Measure
  plus every library it includes, at the exact versions it was authored against, with the CQL
  precompiled to ELM. This is the one to use.
- `bundles/measure/<measure>/` is an older packaging whose CMS165 is version 0.3.000, while the
  shared libraries in `input/resources/library` have moved on (it asks for `Status` 1.13.000; the
  repository has 1.15.000). Mixing the two fails with
  `Could not load source for library Status, version 1.13.000`.

The repository's "value sets" bundles are empty. VSAC content is licensed, so nobody redistributes
the codes. That's the next step.

## 2. Expand the value sets

```bash
uv run python scripts/ecqm.py valuesets
```

A measure names its value sets by VSAC URL, `http://cts.nlm.nih.gov/fhir/ValueSet/<OID>`. The
script collects them from each measure's effective data requirements and from the CQL
`valueset` declarations (37 for these three measures), then calls VSAC's `$expand` with your key.
Two details matter:

- **Pin the release.** `manifest=http://cts.nlm.nih.gov/fhir/Library/ecqm-fhir-update-2025`
  asks for the code lists as of the eCQM release these measures were built for. Without it you
  get today's codes, which can differ from what the measure was tested with.
- **Page through the results.** VSAC returns at most 1,000 codes per response. *Advanced Illness*
  has 2,030 codes and *Pregnancy* 1,987, so a single call silently gives you half of each. The
  script pages with `offset`.

Expansions are cached in `.kindling/ecqm/valuesets/` and stay on your machine: VSAC's terms don't
allow redistributing them.

## 3. Load the measures into HAPI

```bash
uv run python scripts/ecqm.py load
```

This PUTs each Measure, its Libraries and its expanded ValueSets, one transaction per measure.
HAPI's clinical reasoning module (`HAPI_FHIR_CR_ENABLED`, on in the Kindling stack) then answers
`Measure/<id>/$evaluate-measure`, `Library/<id>/$evaluate` and `$cql`.

## 4. Check the engine against the measures' own test cases

```bash
uv run python scripts/ecqm.py test
```

Measure authors publish test patients, each with the expected result for every population.
Running them first tells you whether the engine and the content agree before your data is
involved. The script loads every test case, evaluates each test patient, compares the result
with the expected MeasureReport, and deletes the test patients afterwards (`--keep` leaves them
for inspection). It exits non-zero if a case fails for any reason other than the
Measurement Period precision limitation described below, so CI catches regressions. About a
minute:

```text
CMS165: loading 68 MADiE test cases (291 resources, plus 2 placeholders for references the cases leave out)…
  14/68 passed via $evaluate-measure; 54 more pass with a millisecond Measurement Period (see below)
  PRECISION: HAPI evaluates periodStart/periodEnd at second precision; these cases put data
  at the last millisecond of a window (e.g. 23:59:59.000) and only pass at millisecond
  precision: IPPass-InitialOfficeVisit, DENEXPass-ChronicKidneyDiseaseStage5DuringMP, …
CMS122: loading 56 MADiE test cases (221 resources, plus 1 placeholders for references the cases leave out)…
  56/56 passed via $evaluate-measure
CMS68: loading 19 MADiE test cases (59 resources)…
  19/19 passed via $evaluate-measure
```

So the CQL engine agrees with the measure authors on every case. The one difference is how HAPI
passes the **Measurement Period** to it. MADiE evaluates with
`[2026-01-01T00:00:00.000, 2026-12-31T23:59:59.999]`. HAPI's `$evaluate-measure` turns
`periodStart`/`periodEnd` into a *second*-precision interval, refuses timestamps with
milliseconds, and fails with a `ClassCastException` if you pass the period as a CQL parameter
instead. 54 of the 68 CMS165 cases put the hypertension diagnosis at `2026-06-30T23:59:59.000`,
the last millisecond of the "first six months" window. CQL compares date-times only to the
precision both sides have, so `23:59:59.000` against a boundary known to the second is
*uncertain* (null), and a null filter drops the row. For each failing case, the script
re-evaluates the population definitions through `Library/$evaluate`, which does accept a
millisecond period, and reports the cases that pass that way separately. Synthea timestamps are
whole seconds, so this doesn't change the Synthea results in step 6.

On the previous HAPI image (`v8.12.0-1`, CQL engine 5.0.0) two real engine bugs failed 16 more
cases; the [FAQ](../faq.md#cql-on-hapi) has the details, and the version history of every issue
in this guide. If your numbers differ from these, check which HAPI image you're running.

The test cases reference resources they don't include (`Practitioner/example`), and HAPI
enforces referential integrity on write, so the script creates empty placeholders and removes
them afterwards.

## 5. Prepare the Synthea data

Run the measures on the Synthea data as loaded and every count is zero. The CQL is fine; it
just can't see the data.

### Why: profiles decide what a CQL retrieve returns

A QI-Core measure retrieves data by **profile**, not just resource type. `[Encounter: "Office Visit"]`
means "QI-Core Encounters coded as office visits", and the QI-Core model maps that retrieve to
the profile `http://hl7.org/fhir/us/qicore/StructureDefinition/qicore-encounter`. What the engine
does with that profile is HAPI's `hapi.fhir.cr.cql.data.profile_mode` setting. From the engine's
source (`cqf-fhir-cql` 4.9.0, `RetrieveSettings.PROFILE_MODE`):

| `profile_mode` | Behaviour |
|---|---|
| `ENFORCED` | Validate each resource against the profile. *Not implemented.* |
| `DECLARED` | **HAPI's default.** Keep a resource only if its `meta.profile` lists that exact profile URL. On HAPI the engine also adds `_profile=<url>` to the search. The engine's own comment calls this "generally considered a bad practice". |
| `OPTIONAL` | Like `DECLARED`, but a resource that declares no profile at all is kept. |
| `TRUST` | Leave profile checking to the repository. |
| `OFF` | Ignore profiles: match on resource type, patient and codes only. |

Synthea declares **US Core** profiles (`us-core-encounter`, `us-core-condition-encounter-diagnosis`, …).
Under `DECLARED` none of them match a QI-Core retrieve, so Patient, Encounter and Condition all
come back empty. Only blood pressure readings get through, because CMS165 retrieves them with
the US Core profile `[USCoreBloodPressureProfile]`, which Synthea declares. `OPTIONAL` doesn't
help either: Synthea's resources *do* declare a profile, just not the one being asked for.

**`OFF` looks like the fix, but isn't.** Some retrieves are defined *only* by their profile. With
profile matching off, `[USCoreBloodPressureProfile]` has nothing left to filter on and returns
every Observation the patient has: 587 for one Synthea patient with 13 blood pressure readings.
The blood pressure logic then runs over lab results and survey answers, returns null, and takes
30 seconds per patient doing it. `OFF` also erases distinctions measures depend on:
`[ConditionProblemsHealthConcerns]` and `[ConditionEncounterDiagnosis]` differ only by
`Condition.category`, and with `OFF` both return every Condition. The Kindling stack keeps
`DECLARED` (`HAPI_FHIR_CR_CQL_DATA_PROFILE_MODE` in `stack/compose.yaml`).

So the data has to declare what it is.

### What `prepare` does

```bash
uv run python scripts/ecqm.py prepare
```

```text
Exporting 22 resource types with $export…
  Condition              3154 checked,   3154 QI-Core profiles declared
  Encounter              5416 checked,   5416 QI-Core profiles declared
  Medication             1391 checked,      0 QI-Core profiles declared
  MedicationRequest      3465 checked,   3465 QI-Core profiles declared, 1391 medication codes inlined
  Observation           36871 checked,  25983 QI-Core profiles declared
  Patient                 107 checked,    107 QI-Core profiles declared
  Procedure             12031 checked,  12031 QI-Core profiles declared
  …
Done. Re-running is safe: resources already prepared are left alone.
```

About two minutes. It makes two changes, each tagged `urn:kindling:ecqm-prepare` in `meta.tag`
so you can find them later:

1. **Declare the QI-Core profile next to the US Core one.** Each QI-Core 6.0.0 profile is built
   directly on a US Core profile (`qicore-encounter` on `us-core-encounter`, and so on). The script
   reads that mapping from the QI-Core package, so it follows the pinned version, and adds the
   QI-Core URL to `meta.profile`. Where two QI-Core profiles share a base (`qicore-procedure` and
   `qicore-procedurenotdone`) it picks the positive one, since the "not done" profiles document
   that something didn't happen. Vital signs need nothing: QI-Core uses US Core's vital-sign
   profiles directly, which is most of the ~10,900 Observations left alone (the rest declare no
   profile at all).
2. **Inline medication codes.** When a MedicationRequest points to a Medication resource
   (`medicationReference`), the script copies `Medication.code` into `medicationCodeableConcept`.
   With codes filtered in the database (step 6), a search on `code` only sees
   `medicationCodeableConcept`, so referenced prescriptions would be missed; and HAPI's previous
   engine couldn't read codes through the reference at all (`Unable to extract codes from fhirType
   Reference`). Tuva is unaffected: its input layer already reads
   `coalesce(medication_code, medication.code)`.

Medications themselves are **not** declared QI-Core, deliberately. Under QI-Core,
`[MedicationRequest: X]` also looks for prescriptions coded through `medicationReference`: the
compiled ELM unions in `[MedicationRequest] M with [Medication: X] Med such that …`, and HAPI
evaluates that inner `[Medication: X]` retrieve once per MedicationRequest. With QI-Core-declared
Medications on the server, one patient with 738 prescriptions took **19 minutes** to evaluate on
HAPI `v8.12.0-1` (20 seconds without). Once every reference is inlined, that half of the union has
nothing to find.

Be clear about what step 1 claims. Declaring a profile asserts that the resource conforms to it,
and nothing here checks that. QI-Core adds few constraints on top of US Core, which is why this
is reasonable for synthetic data. With real data, validate a sample against the QI-Core package
(HAPI's `$validate` or the HL7 validator) before you declare anything.

The script reads through Bulk Data `$export` rather than paged searches, because HAPI's paging
can end early on large result sets: one search returned 2,238 of 36,871 Observations and then no
`next` link, and per-patient searches stopped at 3,000.

## 6. Evaluate the measures

```bash
uv run python scripts/ecqm.py evaluate
```

```text
CMS165: evaluating 107 patients, 2025-01-01 to 2025-12-31…
  107/107 patients (213s)
  …
measure        IP      DEN    DENEX DENEXCEP      NUM   score errors   time
CMS165          8        8        0        0        5   62.5%      0   213s
CMS122          5        5        0        0        0    0.0%      0   115s
CMS68          98       98        0        0        0    0.0%      0    12s

CMS68 vs. Tuva CQM130 (SQL over the warehouse): denominator 63, numerator 0, exclusions 0, rate 0.000
```

Real results, about six minutes for all three:

- **CMS165:** 8 adults with essential hypertension and a qualifying 2025 visit; 5 of them had
  their last blood pressure under 140/90. Small numbers, because 100 Synthea patients include
  only 11 adults with hypertension.
- **CMS122:** 5 adults with diabetes and a visit; none had poor control (HbA1c > 9% or no test).
  It's an inverse measure, so 0% is the best possible score.
- **CMS68:** 98 qualifying *encounters* (it's an episode-of-care measure, so the population is
  visits, not patients) across 50 patients. The numerator is 0, explained in step 8.

A few things to know about how this runs:

- **Measurement Period.** The measures' default period is calendar 2026, the reporting year they
  were written for. Synthea simulates up to the day you generate the data, so 2026 is only partly
  there, and the script evaluates 2025, the last complete year (`measurement_period` in
  `content/ecqm.yaml`; override with `--period-start`/`--period-end`).
- **One patient at a time.** A single `$evaluate-measure` for the whole population (available as
  `--population`) ran out of Java heap: HAPI keeps every patient's results in memory. The script
  calls `$evaluate-measure` per patient and adds up the populations itself, so memory doesn't grow
  with the population. Even so, one Synthea patient with 5,064 Observations needs about 3 GB on
  its own (HAPI's CQL engine 5.4.0 tracks every resource it touches), which is why the stack
  gives HAPI 4 GB (`KINDLING_HAPI_MEM`).
- **Code filtering in the database.** The stack sets
  `HAPI_FHIR_CR_CQL_DATA_TERMINOLOGY_PARAMETER_MODE=USE_INLINE_CODES`: value set codes go into the
  database search instead of being checked in memory (HAPI's default, `FILTER_IN_MEMORY`). About
  1.5× faster here. Its catch, missing prescriptions coded through `medicationReference`, no
  longer applies once `prepare` has inlined them. The MADiE test results are identical in both
  modes.

Results go to `.kindling/ecqm/reports/<measure>.json`: the counts, the score, and which patients
are in each population.

## 7. Trace a patient through the logic

`explain` evaluates every definition in the measure's main library for one patient. It's how you
answer "why is this patient in, or out of, the measure?". Take a CMS165 patient from the
denominator who isn't in the numerator. The report lists who is where:

```bash
python3 -c "import json; r = json.load(open('.kindling/ecqm/reports/CMS165.json')); print(r['patients'])"
```

```bash
uv run python scripts/ecqm.py explain CMS165 5ef4fa31-61aa-4776-95d5-d30564e80739
```

```text
CMS165 for Patient/5ef4fa31-61aa-4776-95d5-d30564e80739, Measurement Period 2025-01-01 to 2025-12-31

▶ Initial Population                                           True
▶ Denominator                                                  True
▶ Denominator Exclusions                                       False
▶ Numerator                                                    False
  Essential Hypertension Diagnosis                             Condition/8e6f9f89-b177-4814-8677-403185965c65
  Has Systolic Blood Pressure Less Than 140                    True
  Has Diastolic Blood Pressure Less Than 90                    False
  Lowest Systolic Reading on Most Recent Blood Pressure Day    109 mm[Hg]
  Lowest Diastolic Reading on Most Recent Blood Pressure Day   94 mm[Hg]
  Most Recent Blood Pressure Day                               2026-08-04
  Blood Pressure Days                                          13 items: 2017-06-13, 2018-06-19, 2019-06-25 …
  …
```

The diastolic reading of 94 keeps this patient out of the numerator. But look at the date: the
"most recent blood pressure day" is **2026-08-04**, after the 2025 Measurement Period, and
"Blood Pressure Days" goes back to 2017. That's a defect in the published measure. CMS165 0.5.000
builds its qualifying readings as a union of two branches:

```cql
define "Qualifying Diastolic Blood Pressure Reading":
  ( ( ( [USCoreBloodPressureProfile] ).isObservationBP ( ) ) BloodPressure
      without ( ( [Encounter: "Encounter Inpatient"]
          union [Encounter: "Emergency Department Evaluation and Management Visit"]
      ).isEncounterPerformed ( ) ) DisqualifyingEncounter
        such that BloodPressure.effective.latest ( ) during day of DisqualifyingEncounter.period
  )
    union ( ( ( [USCoreBloodPressureProfile] ).isObservationBP ( ) ) BloodPressure
        where ( not ( ( BloodPressure.encounter.getEncounter ( ) ).class.code in { 'EMER', 'IMP', ... } ) )
          and BloodPressure.effective.latest ( ) during day of "Measurement Period"
    )
```

Only the second branch is limited to the Measurement Period. The first branch admits every
reading, ever, that wasn't taken during an inpatient or ED stay. (The systolic definition has the
same shape.) The measure's own test cases can't catch this, because all their data falls inside
the period. Synthea's data runs past it.

Adding `where BloodPressure.effective.latest() during day of "Measurement Period"` to the first
branch and re-running the 8 denominator patients through `$cql` moves every "most recent" day
back into 2025. Six of the eight had been using a 2026 reading. The numerator happens to stay
5 of 8 here, but the reading that decides each patient is different, and with more patients the
counts would diverge. This is the kind of thing running real-looking data through a measure is
for, and it's worth reporting upstream ([#3](https://github.com/laroccaconsulting/kindling/issues/3)).

`$cql` is the other debugging tool. It evaluates ad hoc CQL against the server, which is how each
problem in this guide was narrowed down to a single retrieve, code or date comparison:

```bash
curl -s -X POST http://localhost:8080/fhir/\$cql -H 'Content-Type: application/fhir+json' -d '{
  "resourceType": "Parameters", "parameter": [
    {"name": "subject", "valueString": "Patient/5ef4fa31-61aa-4776-95d5-d30564e80739"},
    {"name": "content", "valueString": "library Probe version '\''1'\''\nusing QICore version '\''6.0.0'\''\ninclude FHIRHelpers version '\''4.4.000'\'' called FHIRHelpers\ncontext Patient\ndefine \"Encounters\": Count([Encounter])\ndefine \"BP readings\": Count([USCoreBloodPressureProfile])"}
  ]}'
```

Give each probe library a new version: HAPI caches compiled libraries by name and version.

## 8. One measure, two ways: CMS68 and Tuva

Tuva implements the same quality concept as MIPS 130 (`CQM130`), in SQL over claims and clinical
data. Both report a numerator of 0, but the denominators differ: CQL counts **98 encounters
across 50 patients**, Tuva counts **63 patients**. 37 patients are in both, 13 only in CQL, and 26
only in Tuva. Each difference has a reason:

| | CMS68 (CQL eCQM 0.3.000) | Tuva CQM130 (MIPS 130, SQL) |
|---|---|---|
| Unit | Encounters (episode of care) | Patients |
| Age | No age criterion | 18 and over |
| Deceased patients | Counted (it's the visits that count) | Dropped if they have any death date, even one after the period |
| Qualifying visit | Encounter type in the *Encounter to Document Medications* value set (184 codes), status `finished`, during the period | Any encounter Tuva groups as office-based or outpatient (or home health, telehealth), *or* a procedure or claim line with a code from that value set |

- **Only in CQL (13):** twelve children aged 3 to 17 with an "Encounter for check up"
  (`185349003`, which is in the value set): the eCQM counts them, MIPS 130 starts at 18. And one
  62-year-old with seven 2025 visits who died in August 2026: Tuva's denominator has
  `where p.death_date is null`, so it drops anyone with a death date, even after the period.
- **Only in Tuva (26):** adults whose 2025 visits were coded "Encounter for symptom" or "General
  examination of patient", which aren't in the eCQM's value set. Tuva's encounter grouper counts
  them as office-based visits anyway.
- **Numerator 0 in both:** the numerator is a procedure, "Documentation of current medications"
  (SNOMED `428191000124101` in CQL, HCPCS `G8427` on claims in Tuva), and Synthea never records
  it. That's a data gap, not a logic gap: a curated cohort that documents medications at some
  visits would exercise the numerator in both implementations ([#9](https://github.com/laroccaconsulting/kindling/issues/9)).

Neither number is "wrong". They are two definitions of the same idea, and this table is exactly
the kind of thing a quality team needs to understand before comparing a vendor's eCQM report
with a claims-based dashboard.

## What to take away

- **Pin everything.** Measure content by commit, value sets by VSAC manifest, libraries by
  version. Mixing packagings or VSAC releases gives different answers.
- **Test the engine before your data.** The measures' own test cases turned up three engine
  differences in twenty seconds.
- **Profiles decide what CQL can see.** Under HAPI's default, data must *declare* the profiles a
  measure retrieves. Don't switch profile matching off; declare (and with real data, validate).
- **Real-looking data finds what test cases miss.** The CMS165 defect only shows with data
  outside the Measurement Period.
- **Debug one definition, one patient at a time** with `explain` and `$cql`.

## Reference: HAPI settings

| Setting (env var in `stack/compose.yaml`) | Kindling value | Notes |
|---|---|---|
| `HAPI_FHIR_CR_ENABLED` | `true` | `$evaluate-measure`, `$cql`, `Library/$evaluate`, `$care-gaps`. |
| `HAPI_FHIR_CR_CQL_DATA_PROFILE_MODE` | `DECLARED` (HAPI default) | Override with `KINDLING_CQL_PROFILE_MODE`. See step 5; avoid `OFF`. |
| `HAPI_FHIR_CR_CQL_DATA_TERMINOLOGY_PARAMETER_MODE` | `USE_INLINE_CODES` (HAPI default: `FILTER_IN_MEMORY`) | Override with `KINDLING_CQL_TERMINOLOGY_MODE`. See step 6. |
| `mem_limit` of the `hapi` service | `4g` (`KINDLING_HAPI_MEM`) | Enough for per-patient evaluation of these measures; whole-population `$evaluate-measure` needs more. |
| HAPI image | `hapiproject/hapi:v8.12.0-2` | clinical-reasoning 4.13.0, CQL engine 5.4.0. See the [FAQ](../faq.md#cql-on-hapi) for what changed from `v8.12.0-1`. |

## Known issues

Every issue found while writing this guide, with symptoms, causes, workarounds and the HAPI
versions it affects, is in the [FAQ](../faq.md#cql-on-hapi).
