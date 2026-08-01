---
name: aidrin-hpc-telemetry
description: Domain-specific playbook for auditing HPC job/telemetry datasets (sacct dumps, job-table parquets, pm_counters-style raw node telemetry) with AIDRIN. Use when asked to run an AIDRIN data-quality audit on an HPC scheduler/telemetry dataset, check whether HPC power/energy fields are real measurements vs. synthetic/derived, or produce an AIDRIN findings table for an HPC dataset. Complements the general-purpose `aidrin` skill with HPC-specific data shapes and physics-aware checks that AIDRIN's stock metrics don't know about.
---

# Auditing HPC telemetry with AIDRIN

Generic tabular data-quality tooling (including AIDRIN's stock metrics) has
no notion of HPC-domain physics: it doesn't know that CPU power should track
utilization rather than being a fixed function of run time, that a node's
power should decompose into cpu+mem+gpu+overhead, or that per-accelerator
power has a real idle/max envelope. This skill layers those HPC-specific
checks on top of AIDRIN's CLI, informed by concrete defects found in
production HPC datasets (Adastra MI250, Marconi100/PM100): fabricated
power fields disguised as measurements, non-summable power decompositions,
schema columns stripped to a single constant value in de-identified public
releases, and outcome-rate disparities hiding behind a grouping column that
itself carries no information. Each check below states the finding that
motivated it so you can recognize the same failure mode in a new dataset.

If the general **aidrin** skill is also available, load it too — it covers
MCP-vs-CLI dispatch, the full metric catalog, and custom-module mechanics.
This skill assumes that plumbing and focuses on what to run and why, for
HPC data specifically.

## Step 0: Know your three HPC dataset shapes

HPC telemetry/job data you'll be asked to audit is almost always one of:

1. **Raw node telemetry** (e.g. `pm_counters` logs): one row per
   node per timestamp, real time series, large (100M+ rows). Sample it
   (e.g. every Nth row) before running per-row metrics like `outliers-custom`.
2. **Scheduler accounting log** (e.g. `sacct` dump): one row per job,
   scalar fields only, may need a numeric-cast pass first (energy/counter
   fields with wrap/sentinel values can silently read as string dtype and
   corrupt completeness scores — always verify a `completeness` score isn't
   suspiciously different between the raw and numeric-cast column).
3. **Published job-table parquet/CSV**: one row per job, but power/energy
   fields are frequently **arrays** (one element per allocated node), not
   scalars — AIDRIN's CLI needs flat columns, so these must be flattened
   first (Step 1).

Identify which shape you have before picking metrics.

## Step 1: Flatten array-valued columns

For shape 3 (and occasionally shape 1 if pre-aggregated), run:

```
python3 scripts/flatten_hpc_dataset.py <input.parquet> --out flat.csv \
  --array-strategy mean \
  --submit-col submit_time --start-col start_time --wait-col wait_time_sec \
  --drop <any non-numeric array cols with no scalar meaning> \
  --report-array-variance
```

**Read the array-variance report before trusting any downstream number.**
It tells you whether each array's elements are genuinely distinct per-node
readings or an identical value repeated across the array (the latter was
true for every power field in Adastra's public job-table parquet — the
"array" was cosmetic, not real per-node telemetry). If elements are
genuinely distinct, `mean` silently discards real signal; use `--array-strategy
first` (or don't flatten at all — keep per-node granularity, or leave the
column out of the CSV) instead. Don't skip this check just because the
script ran without error.

## Step 2: Standard HPC AIDRIN battery

Once you have a flat CSV, run this baseline set (adjust column names to the
dataset's schema — the general aidrin skill's Step 3 `summarize` output
tells you what's there):

```
aidrin summarize flat.csv
aidrin run completeness flat.csv
aidrin run duplicity flat.csv
aidrin run outliers flat.csv
aidrin run temporal-completeness flat.csv --timestamp-column submit_time --frequency h
aidrin run class-imbalance flat.csv <job_state_column>
aidrin run representation-rate flat.csv '<job_state_column>,<partition_column>,<qos_column>'
aidrin run statistical-rates flat.csv <job_state_column> <grouping_column>
aidrin run correlations flat.csv '<comma-separated numeric columns>'
aidrin run row-level-completeness flat.csv --required-columns '<job_id>,<start_time>,<end_time>,<run_time>'
```

Notes specific to HPC data:

- **`statistical-rates` grouping column**: try the facility's own
  partition/queue field first (this is what caught Marconi100's MI250
  27.4% vs. 11.8-15.5% failure-rate disparity). If that column turns out
  to be constant across the whole dataset (common in de-identified public
  releases), fall back to `user_id` — it caught a starker disparity (some
  users 100% FAILED, others 0%) on Adastra's public corpus once partition
  carried no information.
- **`completeness` on string-typed "None"**: a categorical column populated
  entirely with the literal string `"None"` (not a real null) will still
  read as 100% complete by naive `isnull()` checks, but pandas' own CSV
  reader treats the literal string `"None"` as NaN on read-back — so
  `aidrin run completeness` on the flattened CSV will correctly show 0%
  for that column even when a raw `df.isnull().sum()` on the parquet
  didn't catch it. Trust the post-flatten CSV completeness number, not a
  pre-flatten null check, for this reason.
- **Constant-value schema columns**: check for columns with a single
  distinct value across the whole dataset (`df[col].nunique() == 1`) —
  common in public/de-identified releases (partition, qos, group_id, etc.
  all constant on Adastra's public parquet). AIDRIN's `completeness` won't
  flag these (they're not null), but they carry zero information and
  should be called out separately, and they rule out using that column as
  a `statistical-rates` grouping variable.

## Step 3: Synthetic-field detection (the check stock AIDRIN can't do)

Run every "measured" numeric column against the job's duration column:

```
python3 scripts/detect_synthetic_fields.py flat.csv --duration-col run_time
```

Any column flagged `LIKELY SYNTHETIC` — ratio-to-duration has near-zero
relative standard deviation across many jobs — is not a real measurement;
it was computed upstream as `rate x duration`. This is a stronger check
than `aidrin run correlations` alone: a Spearman rho of 1.0 against duration
is the trigger to look closer, but the ratio-variance check is what proves
it (this exact sequence — `correlations` flagging rho=1.00, then a manual
ratio check confirming ratio std=0 — is what found Adastra's
`cpu_power_consumption` field to be exactly `140.000 W x run_time` for
every one of 15,285 jobs). **Never report a `correlations` rho=1.0 against
duration as "this field looks synthetic" without running this follow-up
check** — a real field can validly correlate near-1.0 with duration in a
narrow or degenerate sample.

A field flagged synthetic here has a direct downstream consequence worth
calling out explicitly: any physical decomposition that subtracts it from
a total (e.g. `gpu_power = node_power - cpu_power - mem_power`) is not
computing a real physical quantity, regardless of how reasonable the
arithmetic looks.

## Step 4: Physical envelope and decomposition checks (when a system config is available)

If you have access to the facility's device config (idle/max power per
CPU/GPU, devices-per-node — e.g. from a RAPS `raps/config/<system>.yaml` or
equivalent), two more checks are worth running, expressed as
`aidrin run outliers-custom` rules on a per-node/per-job summary CSV:

```
aidrin run outliers-custom flat.csv \
  --rule 'power_mean_w >= <idle x devices_per_node> && power_mean_w <= <max x devices_per_node>' \
  --rule 'accel0_power_min_w >= 1' \
  --max-outliers 0
```

And a **decomposition sanity check** — does `node_power ≈ cpu_power + mem_power +
gpu_power + NIC/overhead` within a small, roughly-constant residual? Check
directly (not just via `correlations`): compute the residual and look at its
range, not just its mean — a single row summing correctly is not
verification (a residual that's small on average but ranges e.g. -750W to
+1400W across samples means the fields are not a clean, independently
summable decomposition, and a per-device renormalization factor derived
from device-count ratios should not be trusted on that node/accelerator
group without resolving why first).

## Step 5: Synthesize findings

Report each finding with the exact AIDRIN command/metric that surfaced it
(not just a claim). A three-column layout works well for this: Anomaly |
Evidence (worst case, with the actual number) | AIDRIN capability that
found it — that shape drops straight into a paper table or a findings doc
either way. Always include the reproduction command (or a path to a script
that reproduces it) alongside each finding — a finding without a rerunnable
command is not verified, it's a claim.

## Failure modes

- `aidrin: command not found` — see the general `aidrin` skill's
  installation reference, or check for a project-specific venv
  (e.g. `/opt/venvs/aidrin`, `/store/venvs/aidrin`) before assuming it's
  not installed.
- Flattening produces all-NaN columns — check the array elements aren't
  themselves nested objects/dicts (some HPC exports encode a placeholder
  structure like `{0: 'None', 1: 'None', ...}` as a string, not a numeric
  array) rather than assuming the flattening strategy is wrong.
- A metric errors on a non-numeric column passed to `correlations` or
  `outliers` — these expect numeric columns only; check `aidrin summarize`
  output for dtypes first rather than guessing which columns to pass.
