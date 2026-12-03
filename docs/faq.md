# FAQ

Answers to the questions people run into when they use this stack, with the evidence behind
each one. Most of them were found the hard way while writing the walkthroughs; if you hit
something that isn't here, please open an issue.

## Synthetic data

### Why are my counts different from the ones in the guides?

Synthea simulates each patient's life up to **the day you run it**. The pipeline's reference date
(`2026-01-01`) sets ages and history, but encounters keep being generated until today: data
generated on 2026-09-25 runs to 2026-09-23. So the same seed gives somewhat different encounter,
claim and measure counts depending on the day you generate it. Compare runs made on the same day,
or regenerate both. Pinning the end date is tracked in [#11](https://github.com/laroccaconsulting/kindling/issues/11).

### Why do the eCQM walkthroughs evaluate 2025 when the measures say 2026?

The measures are written for the 2026 reporting year, but the Synthea data only covers part of
2026 (see above). 2025 is the last complete year. Change it with `--period-start`/`--period-end`
or `measurement_period` in `content/ecqm.yaml`.

## Measure content and value sets

### Why does Kindling need my UMLS key? Can't it ship the value sets?

CMS measures name their value sets by VSAC OID; the codes themselves come from VSAC, whose terms
don't allow redistributing them. Nobody publishes them, including the upstream measure
repositories, whose value set bundles are empty. A UMLS account is free; put your API key in
`.env` and `scripts/ecqm.py valuesets` expands them for you, cached locally.

### A value set has exactly 1,000 codes. Is that right?

Probably not. VSAC returns at most 1,000 codes per `$expand` response and you have to page with
`offset` (*Advanced Illness* has 2,030 codes, *Pregnancy* 1,987). `scripts/ecqm.py` pages for you.

### Which value set version should I use?

The one the measure was built for. Pass VSAC's `manifest` parameter for the eCQM release
(`http://cts.nlm.nih.gov/fhir/Library/ecqm-fhir-update-2025` for the 2026 reporting year).
Without it you get today's codes.

### `Could not load source for library Status, version 1.13.000`

You mixed packagings. In `ecqm-content-qicore-2025`, `bundles/measure/` holds older measure
versions while `input/resources/library` has newer shared libraries. Use the MADiE export in
`bundles/mat/<measure>-R2-MeasureExport/`, which bundles every library at the version the measure
was authored against.

### Is there anything wrong with the measures themselves?

One defect so far, in **CMS165 0.5.000** (Controlling High Blood Pressure). Its
"Qualifying Systolic/Diastolic Blood Pressure Reading" definitions are a union of two branches, and
only the second is limited to the Measurement Period. The first admits every reading the patient
has ever had outside an inpatient or ED stay, so the "most recent" reading can fall *after* the
period: 6 of the 8 Synthea patients in the denominator were judged on a 2026 reading when
evaluating 2025. The MADiE test cases can't catch it because all their data is inside the period.
Details in [Your first eCQM](guides/first-ecqm.md#7-trace-a-patient-through-the-logic); tracked
in [#3](https://github.com/laroccaconsulting/kindling/issues/3).

## CQL on HAPI

These apply to HAPI FHIR's clinical reasoning module (`HAPI_FHIR_CR_ENABLED`), which provides
`$evaluate-measure`, `Library/$evaluate` and `$cql`. Versions matter: the table at the end of this
section says which HAPI image each issue was seen on.

### Every measure returns 0 for everyone

Almost certainly profiles. QI-Core measures retrieve by profile: `[Encounter]` means "QI-Core
Encounters", and with HAPI's default `profile_mode: DECLARED` a resource only matches if its
`meta.profile` lists the QI-Core profile URL. Synthea (and most US data) declares US Core
profiles, so nothing matches. Declare the QI-Core profiles on the data: `scripts/ecqm.py prepare`
does this for Synthea. See [Your first eCQM, step 5](guides/first-ecqm.md#5-prepare-the-synthea-data).

### Should I set `profile_mode` to `OFF` instead?

No. It looks like the fix but breaks retrieves that are defined only by a profile:
`[USCoreBloodPressureProfile]` then returns every Observation the patient has (587 instead of 13
for one Synthea patient), and measure logic quietly runs over the wrong data. It also makes
`[ConditionEncounterDiagnosis]` and `[ConditionProblemsHealthConcerns]` return the same thing. The
modes, from the engine's source:

| `profile_mode` | Behaviour |
|---|---|
| `ENFORCED` | Validate each resource against the profile. Not implemented. |
| `DECLARED` | HAPI's default. Keep resources whose `meta.profile` lists the exact profile URL. |
| `OPTIONAL` | Like `DECLARED`, but keep resources that declare no profile at all. |
| `TRUST` | Leave profile checking to the repository. |
| `OFF` | Ignore profiles; match on type, patient and codes. |

### A measure's own test cases fail at a boundary (`23:59:59.000`)

`$evaluate-measure` turns `periodStart`/`periodEnd` into a **second**-precision Measurement Period;
measure authors (MADiE) use milliseconds. Data at the last millisecond of a window compares as
*uncertain* and drops out. You can't work around it in the operation: timestamps with milliseconds
are rejected (`Unsupported Date/Time format`) and passing the period as a CQL parameter fails with
a `ClassCastException`. `Library/$evaluate` does accept a millisecond period, which is what
`scripts/ecqm.py test` uses to tell these cases apart from real failures. Real data with whole
seconds is unaffected.

### `$evaluate-measure` is extremely slow for some patients

Check for QI-Core-declared Medication resources. Under QI-Core, `[MedicationRequest: X]` compiles to
a union that also retrieves `[Medication: X]` and joins on `medicationReference`, and HAPI repeats
that Medication retrieve for every MedicationRequest: 19 minutes for one patient with 738
prescriptions, 20 seconds once the Medications weren't visible to it. If your prescriptions carry
their codes inline (`scripts/ecqm.py prepare` copies them in), the Medications don't need a
QI-Core declaration.

Code filtering also matters: `terminology_parameter_mode: USE_INLINE_CODES` (filter value set
codes in the database search) was about 1.5× faster than HAPI's default `FILTER_IN_MEMORY` here.
It only sees `medicationCodeableConcept`, so inline medication codes first.

### `OutOfMemoryError: Java heap space`

Two different causes:

- **Whole-population `$evaluate-measure`** keeps every patient's results in memory and ran out of
  heap on 107 patients in a 3 GB container. Evaluate one patient at a time and add up the
  populations (what `scripts/ecqm.py evaluate` does).
- **One patient with a long history.** HAPI's CQL engine 5.4.0 (`v8.12.0-2`) tracks every resource
  each expression touches, and one Synthea patient with 5,064 Observations needed about 3 GB on
  their own (the same patient took 20 seconds on engine 5.0.0). The Kindling stack gives HAPI
  4 GB; raise `KINDLING_HAPI_MEM` for larger histories.

### Can I evaluate patients in parallel?

On `v8.12.0-1` concurrent `$evaluate-measure` calls failed with
`ConcurrentModificationException`. On `v8.12.0-2` all 68 CMS165 test cases evaluated correctly
with 4 workers, but `scripts/ecqm.py` still defaults to one at a time.

### `Unable to extract codes from fhirType Reference`

A MedicationRequest uses `medicationReference` and the CQL engine tried to read its codes. Seen
on `v8.12.0-1` (engine 5.0.0); fixed in `v8.12.0-2`. Inlining medication codes avoids it on either.

### A search returns fewer results than `_summary=count` says

HAPI's paged searches can stop early on large result sets, with no `next` link and no error: a
search for all Observations returned 2,238 (`v8.12.0-1`) or 2,840 (`v8.12.0-2`) of 36,871, and
per-patient searches stopped at 3,000. Synchronous searches (`Cache-Control: no-store`) are capped
at 1,000. For complete reads use Bulk Data `$export`, as `scripts/ecqm.py prepare` does, and check
counts against `_summary=count`.

### My changed CQL (or a `$cql` probe) gives the old result

HAPI caches compiled libraries by name and version. Bump the library version when you change it.

### Is HAPI's CQL engine any good?

On the evidence here: it computes the right answers and it is rough around the edges. On
`v8.12.0-2` every MADiE test case for CMS165, CMS122 and CMS68 passes once the Measurement Period
precision issue is accounted for, and the Synthea results match what we predicted independently
from the warehouse. The problems are mostly in how HAPI connects the engine to its database and
operations (defaults, paging, period handling) and in memory and speed on patients with long
histories, which test cases with a handful of resources don't exercise. Versions move quickly
(the CQL engine released 5.4.0, 5.5.0, 5.6.0 and 5.6.1 between 30 September and 11 November 2026), so check the table
below against the version you run.

### Which issues affect which HAPI version?

| Issue | `v8.12.0-1` (clinical-reasoning 4.9.0, CQL engine 5.0.0) | `v8.12.0-2` (4.13.0, 5.4.0) |
|---|---|---|
| Measurement Period forced to second precision; millisecond timestamps rejected | Yes | Yes |
| Measurement Period as a CQL parameter → `ClassCastException` | Yes | Yes |
| `convert 90 'days' to days` returns null | Yes (16 MADiE test cases fail) | Fixed |
| `Unable to extract codes from fhirType Reference` | Yes | Fixed |
| `ConcurrentModificationException` under parallel evaluation | Yes | Not reproduced |
| `[Medication: X]` re-retrieved per MedicationRequest | Yes | Not re-tested (`prepare` avoids it) |
| Whole-population evaluation out of heap at 3 GB | Yes | Not re-tested (`evaluate` runs per patient) |
| One long-history patient needs ~3 GB | No | Yes (4 GB works) |
| Paged searches end early | Yes | Yes |

MADiE test results: `v8.12.0-1` passed 11/68 (CMS165), 50/56 (CMS122), 19/19 (CMS68) directly;
`v8.12.0-2` passes 14/68, 56/56 and 19/19, and the other 54 CMS165 cases pass at millisecond
precision. Follow-ups, including upstream reports, are tracked in issues [#4](https://github.com/laroccaconsulting/kindling/issues/4) (period
precision), [#5](https://github.com/laroccaconsulting/kindling/issues/5) (paging), [#6](https://github.com/laroccaconsulting/kindling/issues/6) (memory) and [#8](https://github.com/laroccaconsulting/kindling/issues/8) (comparison with other CQL
engines). Newer clinical-reasoning (4.15.0) and CQL engine (5.6.1) releases weren't in a HAPI
image when this was written.

## Tuva

### Why do Tuva's quality measures and the CQL eCQMs give different numbers?

They are different definitions of the same idea. For Documentation of Current Medications (CMS68
in CQL, MIPS 130 / `CQM130` in Tuva): the eCQM counts encounters from a specific value set with
no age limit; Tuva counts patients aged 18 and over with any office-based or outpatient visit; and
Tuva drops anyone with a death date, even one after the period. Details in
[Your first eCQM, step 8](guides/first-ecqm.md#8-one-measure-two-ways-cms68-and-tuva); the death-date
behaviour is tracked in [#7](https://github.com/laroccaconsulting/kindling/issues/7).
