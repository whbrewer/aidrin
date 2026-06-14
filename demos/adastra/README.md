# AIDRIN HPC Demo: Adastra PM Counter Analysis

This demo applies AIDRIN data-quality metrics to HPE Cray PM counter telemetry
from the [Adastra supercomputer](https://www.cines.fr/calcul/adastra/) at CINES
(France), detecting missing, zero, and erroneous power readings across a 900-node
fleet (544 CPU + 356 GPU).

## Background

Adastra collects per-node energy and power data every ~55 seconds via the Cray PM
counter service.  CINES observed two classes of problems in this telemetry:

1. **Nodes reporting 0 W or values exceeding their power cap** — sensor/BMC faults
   that corrupt Slurm job-energy accounting.
2. **PM counter fields that are missing or contain implausible values** — including
   multi-gigawatt readings caused by a counter-overflow / field-mismatch bug.

This demo shows how AIDRIN's `completeness`, `outliers`, and `duplicity` metrics
can automatically surface both classes of fault across the full 115-day dataset
(~144 million records).

## Data Format

Each file in the raw dataset is named `<node>.pm_counters.log` and is
semicolon-delimited with no header.  Key columns:

| Index | Field | Description |
|---|---|---|
| 0 | `timestamp_s` | Unix epoch (seconds) |
| 1 | `node_name` | e.g. `c1000`, `g1001` |
| 2 | `node_type` | `CPU` or `GPU` |
| 3 | `node_energy_acc` | Cumulative node energy counter |
| 7 | `power_W` | Instantaneous node power (Watts) |
| 9 | `power_cap_W` | TDP cap (1452 W for CPU nodes) |
| 13 | `temperature_C` | Node temperature |
| 19 | `cpu_power_W` | CPU package power |
| 23 | `mem_power_W` | Memory subsystem power |
| 27 | `gpu0_power_W` | GPU 0 power (GPU nodes only) |
| 32 | `gpu1_power_W` | GPU 1 power (GPU nodes only) |
| 37 | `gpu2_power_W` | GPU 2 power (GPU nodes only) |
| 42 | `gpu3_power_W` | GPU 3 power (GPU nodes only) |

Columns 25–44 are absent (empty semicolons) on CPU nodes.

## Prerequisites

```bash
# Activate the shared AIDRIN environment
source /opt/venvs/drai/bin/activate

# Confirm aidrin CLI is available
aidrin --version
```

The raw data must be present at:
```
/opt/data/hpc/adastra/adastra-may-2026-pmcounters/
```

## Step 1 — Preprocess the Raw Logs

`preprocess_pmcounters.py` reads all 900 node files in parallel (using all
available CPU cores) and writes two CSVs used by AIDRIN:

```bash
cd /path/to/aidrin
python demos/adastra/preprocess_pmcounters.py
```

**Runtime:** ~2–3 minutes on a 32-core machine.

**Outputs:**

| File | Rows | Description |
|---|---|---|
| `demos/adastra/node_summary.csv` | 900 | Per-node statistics: record counts, power min/max/mean/std, zero-power count, overflow count, gap analysis |
| `demos/adastra/power_timeseries.csv` | ~451 K | 500 evenly-spaced sampled readings per node: timestamp, power_W, cpu_power_W, mem_power_W, gpu0_power_W, temperature_C |

The script applies these physical sanity bounds to classify bad readings:

| Node type | Idle threshold | Max threshold |
|---|---|---|
| CPU | 150 W | 1 600 W |
| GPU | 400 W | 3 500 W |

## Step 2 — Run AIDRIN Metrics

Two YAML batch configs are provided.

### Node-level analysis (completeness + outliers + duplicity)

```bash
aidrin batch demos/adastra/adastra_node_summary.yaml --no-viz -v
```

Detects nodes whose aggregate statistics are outliers relative to the fleet —
e.g. nodes with abnormally high missing rates, outlier mean power, or extreme gap
counts.

### Time-series power outlier analysis

```bash
aidrin batch demos/adastra/adastra_power_timeseries.yaml --no-viz -v
```

Detects individual power readings that are statistical outliers within the sampled
time-series.  When stratified by node type, AIDRIN finds:

- **CPU nodes:** 0% outlier rate — telemetry is clean
- **GPU nodes:** 0.3% outlier rate — driven entirely by the 11 identified
  problem nodes

### Or run both at once

```bash
for cfg in demos/adastra/adastra_node_summary.yaml demos/adastra/adastra_power_timeseries.yaml; do
    echo "=== $cfg ==="
    aidrin batch "$cfg" --no-viz -v
    echo
done
```

## Step 3 — Generate Charts

```bash
python demos/adastra/plot_adastra.py
```

Produces 6 PNG files in `demos/adastra/`:

| File | Description |
|---|---|
| `00_dashboard.png` | Summary dashboard: node health pie, typical power, missing distribution, worst nodes |
| `01_power_distribution.png` | CPU vs GPU power histograms (clipped to physical range) |
| `02_bad_nodes.png` | Bad GPU nodes — stacked bar of zero-power vs overflow readings |
| `03_missing_data.png` | All 900 nodes sorted by missing %, colour-coded by type |
| `04_gap_analysis.png` | Scatter: longest gap vs missing rate, bubble-sized by gap count |
| `05_bad_node_timeseries.png` | Power traces for 3 bad nodes vs 1 healthy reference |

## Key Findings

### CPU nodes (544) — completely clean
- Power range: 283–1 127 W, median 537 W
- Zero outlier power readings
- ~12% missing baseline (fleet-wide, systematic — maintenance windows)

### GPU nodes (356) — 11 nodes with bad power data

**Zero-power readings (sensor/BMC fault):**

| Node | Zero readings | % of records |
|---|---|---|
| g1232 | 116 775 | 73% |
| g1320 | 98 877 | 62% |
| g1246 | 34 604 | 22% |
| g1108 | 29 976 | 19% |
| g1270 | 17 288 | 11% |

**Counter overflow / field mismatch (values up to 5.26 GW):**

| Node | Overflow readings | Max value (W) |
|---|---|---|
| g1048 | 49 592 | 5 261 690 840 |
| g1232 | 44 047 | 5 236 020 148 |
| g1246 | 35 537 | 5 258 723 159 |
| g1270 | 32 380 | 522 865 575 |
| g1162 | 10 960 | 5 262 185 571 |

The overflow values match the magnitude of the cumulative energy accumulator
(col 3), suggesting the data pipeline writes the energy counter into the power
field under certain conditions.

### Missing data

| Node | Missing % | Longest gap |
|---|---|---|
| c1399 | 55% | 58 days |
| c1462 | 55% | 58 days |
| g1247 | 44% | 13.5 days |
| g1089 | 32% | 17.7 days |

All 11 bad GPU nodes share a common ~3.4-day gap, pointing to a firmware
update or chassis maintenance event as the likely trigger.

## Suggested Mitigations

1. **Real-time ingest filter:** reject readings where `power_W == 0` or
   `power_W > 4 000` (GPU) / `> 1 600` (CPU) before writing to the TSDB.
2. **Alert rule:** page on-call if >5% of a node's readings in any 1-hour
   window are zero.
3. **Slurm job energy correction:** cross-reference bad nodes with `sacct`
   to flag or recompute energy for affected jobs.
4. **Root-cause investigation:** the shared ~3.4-day gap across all overflow
   nodes suggests a single firmware deployment — compare firmware versions
   before and after that window.
