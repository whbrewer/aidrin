# AIDRIN Data Quality Analysis: Adastra PM Counters

**Dataset:** `/opt/data/hpc/adastra/adastra-may-2026-pmcounters`  
**Period:** 2026-01-31 to 2026-05-26 (~115 days, 55-second sampling)  
**Fleet:** 900 nodes — 544 CPU (`c*`) and 356 GPU (`g*`)  
**Total records:** ~144 million

---

## AIDRIN Metrics Run

| Dataset | Completeness | Outlier Score | Duplicity |
|---|---|---|---|
| `node_summary.csv` (900-row per-node stats) | 0.396* | 0.024 | 0.0 |
| `power_timeseries.csv` (451K sampled readings) | 0.396* | 0.025 | — |

\* Overall completeness is driven down by `gpu0_power_W` being NA for all 544 CPU-only nodes (expected, not a data fault).

---

## Findings by CINES Question

### Question 1 — Nodes reporting 0 or exceeding power capacity

AIDRIN outlier detection (stratified by node type) identified **14 GPU nodes** with erroneous power readings. CPU nodes are completely clean.

**Per-node breakdown:**

| Node | Bad readings | Bad % | Failure mode | Max power (W) |
|---|---|---|---|---|
| g1232 | 160,822 | **99.9%** | zero + overflow | 5,236,020,148 |
| g1320 | 98,877 | 61.5% | zero only | 2,453 |
| g1246 | 70,141 | 44.5% | zero + overflow | 5,258,723,159 |
| g1048 | 49,592 | 31.4% | overflow only | 5,261,690,840 |
| g1270 | 49,668 | 30.9% | zero + overflow | 522,865,575 |
| g1108 | 29,976 | 18.8% | zero only | 2,893 |
| g1162 | 11,965 | 7.4% | zero + overflow | 5,262,185,571 |
| g1180 | 533 | 0.3% | overflow only | 5,262,185,571 |
| g1022 | 94 | 0.06% | overflow only | 5,232,573,205 |
| g1042 | 44 | 0.03% | overflow only | 2,616,286,872 |
| g1330 | 1 | <0.01% | zero | 2,786 |

**Two distinct failure modes observed:**

1. **Zero-power readings** — The node power field reads 0 W while the node is in production. Likely a sensor/BMC reporting fault. Nodes: g1232, g1320, g1246, g1108, g1270, g1162, g1330.

2. **Counter overflow / field mismatch** — Power values up to **5.26 GW** (≈ 5,262,185,571 W). These values match the magnitude of the cumulative energy accumulator column (col3), suggesting a data collection bug where the energy counter is written into the instantaneous power field. Nodes: g1162, g1180, g1048, g1246, g1232, g1022, g1042, g1270.

All 11 severe nodes have a consistent ~3.4-day maximum gap in their records, indicating they were taken out of service for a maintenance/repair event.

**Fleet-wide impact:**  
- 471,713 bad GPU power readings out of 56,751,181 total → **0.8% of GPU telemetry corrupted**  
- 0 bad CPU power readings

---

### Question 2 — Job energy consumption incorrect for >50% of jobs

Slurm derives job energy from the same PM counter power values. Jobs that ran on any of the 11 identified GPU nodes during the affected periods received incorrect energy accounting.

The worst nodes (g1232 at 99.9% bad, g1320 at 61.5% bad) would corrupt **every job that touched them**. If Adastra's scheduler spread work across the GPU partition without skipping these nodes, a significant fraction of GPU jobs ran on at least one bad node.

Specific patterns:
- A node like g1232 with 99.9% corrupted readings essentially contributes bad energy to every job it participates in throughout the ~115-day window.
- Jobs using multi-node GPU allocations have a proportionally higher chance of including at least one bad node.

**Recommendation:** Cross-reference the list of 11 bad nodes with Slurm job accounting (`sacct`) to identify affected jobs, then filter those job records from energy reporting or recompute energy using only the healthy partner nodes in each allocation.

---

### Question 3 — PM counter data missing or erroneous; energy-to-power conversion issues

**Missing data (completeness):**

| Group | Mean missing | Median missing | Max missing |
|---|---|---|---|
| All 900 nodes | 12.0% | 11.5% | 55.0% |
| CPU (544 nodes) | 12.0% | 11.5% | 55.0% |
| GPU (356 nodes) | 12.0% | 11.2% | 43.8% |

The ~11–12% baseline missing rate is **fleet-wide and systematic**, not node-specific. It reflects collection interruptions (system reboots, network hiccups, scheduled maintenance) rather than sensor faults.

**Seven nodes have severe data loss:**

| Node | Records | Missing % | Max gap |
|---|---|---|---|
| c1399 | 81,545 | 55.0% | 58.2 days |
| c1462 | 81,545 | 55.0% | 58.2 days |
| g1247 | 101,792 | 43.8% | 13.5 days |
| g1203 | 122,456 | 32.4% | 3.4 days |
| g1089 | 123,573 | 31.8% | 17.7 days |
| g1098 | 135,051 | 25.5% | 4.9 days |
| g1000 | 137,945 | 23.9% | 17.5 days |

c1399 and c1462 each have a single continuous ~58-day gap, meaning they were offline (or not collecting) for exactly half the observation window.

**Missing internal fields (GPU nodes):**  
GPU node records are missing 2 fields per record on average (the socket temperature fields, cols 15–16), consistent across the GPU fleet — this appears to be a structural difference in the GPU node firmware rather than a data fault.

**Energy-to-power conversion errors:**  
The overflow values (up to 5.26 GW) on the affected GPU nodes are consistent with the cumulative energy accumulator (col3) being misrouted to the instantaneous power field (col7). The energy accumulator for GPU nodes reaches values in the 5–6 × 10⁹ range, matching the corrupted power values exactly. This is a **data pipeline bug**, not a sensor fault — the same hardware can report correct values in one field while the conversion step writes the wrong source counter into the power field.

---

## Comparison to Frontier

On Frontier (OLCF), similar patterns have been observed:
- **Zero-power readings** occur when BMC/HSS communication is interrupted; affected nodes are flagged by NHC and removed from the scheduler queue automatically.
- **Overflow/counter-mismatch values** in power fields are rare but have been seen after firmware updates that changed counter scaling; they show up in monitoring dashboards immediately because they spike the total facility power graph by orders of magnitude.
- Frontier uses `cray-pm-counters` with the same semicolon-delimited format; the baseline ~10–12% missing rate is similar (dominated by the biweekly maintenance windows and rolling reboots).
- Job energy tracking on Frontier filters readings where `power_W < idle_threshold OR power_W > TDP_cap` before computing per-job totals.

**Suggested mitigation for Adastra:**
1. Add a real-time filter on the PM counter ingest pipeline: reject any power reading < 50 W or > 4,000 W (GPU nodes) / > 1,600 W (CPU nodes).
2. Alert on any node where > 5% of readings in a 1-hour window are zero — this catches sensor faults before they accumulate.
3. Recompute historical job energy for the 11 identified GPU nodes by linear interpolation from neighboring clean nodes in the same chassis, or simply flag those jobs as having unreliable energy data.
4. The 11 bad nodes all show the same ~3.4-day common gap — review whether a firmware update deployed during that window is the root cause of the overflow bug.

---

## Files Produced

| File | Description |
|---|---|
| `demos/adastra/node_summary.csv` | Per-node statistics (900 rows): completeness, power bounds, gap analysis |
| `demos/adastra/power_timeseries.csv` | 451K sampled readings across all nodes for outlier detection |
| `demos/adastra/adastra_node_summary.yaml` | AIDRIN batch config for node summary |
| `demos/adastra/adastra_power_timeseries.yaml` | AIDRIN batch config for time-series |
| `demos/adastra/preprocess_pmcounters.py` | Parallelized (32-core) preprocessing script |
