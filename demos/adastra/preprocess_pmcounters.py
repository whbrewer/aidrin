#!/usr/bin/env python3
"""
Preprocess Adastra PM counter logs into two CSVs for AIDRIN analysis.

PM counter format (semicolon-delimited, no header):
  col0:  timestamp_s         – Unix epoch (seconds)
  col1:  node_name           – e.g. c1000, g1001
  col2:  node_type           – CPU or GPU
  col3:  node_energy_acc     – Cumulative node energy counter
  col4:  node_energy_ts_us   – Timestamp of energy reading (microseconds)
  col5:  interval_energy     – Energy delivered in this interval
  col6:  component_id        – Component/rack identifier
  col7:  power_W             – Instantaneous node power (Watts)
  col8:  power_ts_us         – Timestamp of power reading
  col9:  power_cap_W         – Power cap/TDP (1452W CPU, 0 GPU)
  col10: version             – Format version (always 10)
  col11: boot_epoch_us       – System boot time (microseconds)
  col12: data_version        – Data format version (always 3)
  col13: temperature_C       – Node/CPU temperature
  col14: temp_ts_us          – Temperature timestamp
  col15: socket_temp_C       – Per-socket temperature
  col16: socket_temp_ts_us   – Socket temperature timestamp
  col17: cpu_energy_acc      – Cumulative CPU energy counter
  col18: cpu_energy_ts_us
  col19: cpu_power_W         – Instantaneous CPU package power
  col20: cpu_power_ts_us
  col21: mem_energy_acc      – Cumulative memory energy counter
  col22: mem_energy_ts_us
  col23: mem_power_W         – Instantaneous memory power
  col24: mem_power_ts_us
  -- GPU nodes only (repeated block per GPU) --
  col25: gpu0_energy_acc
  col26: gpu0_energy_ts_us
  col27: gpu0_power_W
  col28: gpu0_power_ts_us
  col29: gpu0_flag
  col30-34: gpu1_*
  col35-39: gpu2_*
  col40-44: gpu3_*

Outputs:
  1. node_summary.csv    – Per-node statistics (completeness, power stats, gaps)
  2. power_timeseries.csv – Sampled time-series for outlier detection
"""

import glob
import os
import sys
from multiprocessing import Pool, cpu_count

import numpy as np
import pandas as pd

DATA_DIR = "/opt/data/hpc/adastra/adastra-may-2026-pmcounters"
OUT_DIR = os.path.dirname(os.path.abspath(__file__))

# Expected sampling interval and total duration
SAMPLE_INTERVAL_S = 55
TOTAL_DURATION_S = 9964801  # ~115 days observed
EXPECTED_RECORDS = TOTAL_DURATION_S // SAMPLE_INTERVAL_S  # ~181,178

# Physical power bounds (Watts)
CPU_NODE_IDLE_W = 150       # below this is likely erroneous for a running node
CPU_NODE_MAX_W = 1600       # above TDP cap (1452W) + margin
GPU_NODE_IDLE_W = 400       # below this is suspicious for a GPU node
GPU_NODE_MAX_W = 3500       # 4x MI250x + CPU overhead

# Gap threshold: readings more than 3 intervals apart are considered a gap
GAP_THRESHOLD_S = SAMPLE_INTERVAL_S * 3

# For time-series CSV: sample N rows per node to keep file manageable
TIMESERIES_SAMPLE_N = 500


def parse_node_file(filepath: str) -> dict:
    """Parse one node's PM counter log and return summary statistics."""
    node_name = os.path.basename(filepath).replace(".pm_counters.log", "")

    records = []
    with open(filepath) as fh:
        for line in fh:
            parts = line.strip().split(";")
            if len(parts) < 8:
                continue
            try:
                records.append(parts)
            except Exception:
                continue

    if not records:
        return {"node_name": node_name, "error": "no_records"}

    node_type = records[0][2] if len(records[0]) > 2 else "UNKNOWN"

    # Extract key columns
    timestamps = []
    power_vals = []
    cpu_power_vals = []
    mem_power_vals = []
    gpu0_power_vals = []
    null_power_count = 0
    null_field_count = 0

    for parts in records:
        try:
            timestamps.append(int(parts[0]))
        except (ValueError, IndexError):
            timestamps.append(None)
            continue

        # Power (col 7)
        try:
            pw = int(parts[7]) if parts[7].strip() else None
        except (ValueError, IndexError):
            pw = None

        if pw is None:
            null_power_count += 1
        power_vals.append(pw)

        # CPU power (col 19)
        try:
            cp = int(parts[19]) if len(parts) > 19 and parts[19].strip() else None
        except (ValueError, IndexError):
            cp = None
        cpu_power_vals.append(cp)

        # Memory power (col 23)
        try:
            mp = int(parts[23]) if len(parts) > 23 and parts[23].strip() else None
        except (ValueError, IndexError):
            mp = None
        mem_power_vals.append(mp)

        # GPU0 power (col 27, only for GPU nodes)
        if node_type == "GPU":
            try:
                gp = int(parts[27]) if len(parts) > 27 and parts[27].strip() else None
            except (ValueError, IndexError):
                gp = None
            gpu0_power_vals.append(gp)

        # Count null fields (cols 15-16 empty for some GPU nodes)
        for col_idx in [15, 16, 17, 18, 19, 21, 22, 23]:
            if len(parts) <= col_idx or not parts[col_idx].strip():
                null_field_count += 1

    valid_power = [p for p in power_vals if p is not None]
    valid_cpu_power = [p for p in cpu_power_vals if p is not None]
    valid_mem_power = [p for p in mem_power_vals if p is not None]
    valid_gpu0_power = [p for p in gpu0_power_vals if p is not None]

    # Timestamp gap analysis
    valid_ts = [t for t in timestamps if t is not None]
    gaps = []
    if len(valid_ts) > 1:
        for i in range(1, len(valid_ts)):
            delta = valid_ts[i] - valid_ts[i - 1]
            if delta > GAP_THRESHOLD_S:
                gaps.append(delta)

    # Out-of-range power counts
    if node_type == "CPU":
        idle_thresh, max_thresh = CPU_NODE_IDLE_W, CPU_NODE_MAX_W
    else:
        idle_thresh, max_thresh = GPU_NODE_IDLE_W, GPU_NODE_MAX_W

    zero_power = sum(1 for p in valid_power if p == 0)
    below_idle = sum(1 for p in valid_power if 0 < p < idle_thresh)
    above_max = sum(1 for p in valid_power if p > max_thresh)

    total_records = len(records)
    completeness_pct = round(100.0 * total_records / EXPECTED_RECORDS, 2)
    missing_pct = round(100.0 - completeness_pct, 2)

    result = {
        "node_name": node_name,
        "node_type": node_type,
        "total_records": total_records,
        "expected_records": EXPECTED_RECORDS,
        "missing_pct": missing_pct,
        "null_power_count": null_power_count,
        "null_field_count": null_field_count,
        "power_min_W": min(valid_power) if valid_power else None,
        "power_max_W": max(valid_power) if valid_power else None,
        "power_mean_W": round(sum(valid_power) / len(valid_power)) if valid_power else None,
        "power_std_W": round(float(np.std(valid_power)), 1) if valid_power else None,
        "zero_power_count": zero_power,
        "below_idle_power_count": below_idle,
        "above_max_power_count": above_max,
        "bad_power_pct": round(100.0 * (zero_power + below_idle + above_max) / len(valid_power), 3) if valid_power else None,
        "gap_count": len(gaps),
        "max_gap_s": max(gaps) if gaps else 0,
        "total_gap_s": sum(gaps) if gaps else 0,
        "cpu_power_mean_W": round(sum(valid_cpu_power) / len(valid_cpu_power)) if valid_cpu_power else None,
        "mem_power_mean_W": round(sum(valid_mem_power) / len(valid_mem_power)) if valid_mem_power else None,
        "gpu0_power_mean_W": round(sum(valid_gpu0_power) / len(valid_gpu0_power)) if valid_gpu0_power else None,
    }
    return result


def build_timeseries_sample(filepath: str, n: int = TIMESERIES_SAMPLE_N) -> list:
    """Sample N evenly-spaced rows from a node log for time-series analysis."""
    with open(filepath) as fh:
        all_lines = fh.readlines()

    node_name = os.path.basename(filepath).replace(".pm_counters.log", "")
    total = len(all_lines)
    if total == 0:
        return []

    step = max(1, total // n)
    rows = []
    for i in range(0, total, step):
        parts = all_lines[i].strip().split(";")
        if len(parts) < 8:
            continue
        try:
            node_type = parts[2]
            ts = int(parts[0])
            pw = int(parts[7]) if parts[7].strip() else None
            cp = int(parts[19]) if len(parts) > 19 and parts[19].strip() else None
            mp = int(parts[23]) if len(parts) > 23 and parts[23].strip() else None
            gp0 = int(parts[27]) if node_type == "GPU" and len(parts) > 27 and parts[27].strip() else None
            temp = int(parts[13]) if len(parts) > 13 and parts[13].strip() else None
            rows.append({
                "node_name": node_name,
                "node_type": node_type,
                "timestamp_s": ts,
                "power_W": pw,
                "cpu_power_W": cp,
                "mem_power_W": mp,
                "gpu0_power_W": gp0,
                "temperature_C": temp,
            })
        except (ValueError, IndexError):
            continue
    return rows


def process_file(filepath: str) -> tuple:
    """Worker function: returns (summary_dict, timeseries_rows) for one file."""
    return parse_node_file(filepath), build_timeseries_sample(filepath)


def main():
    files = sorted(glob.glob(os.path.join(DATA_DIR, "*.log")))
    nworkers = min(cpu_count(), len(files))
    print(f"Processing {len(files)} node files with {nworkers} workers...")

    summaries = []
    timeseries_rows = []

    with Pool(nworkers) as pool:
        for i, (summary, ts_rows) in enumerate(pool.imap_unordered(process_file, files)):
            summaries.append(summary)
            timeseries_rows.extend(ts_rows)
            if (i + 1) % 100 == 0:
                print(f"  {i+1}/{len(files)} done...")

    print(f"  {len(files)}/{len(files)} done.")

    # Write node summary CSV
    summary_df = pd.DataFrame(summaries)
    summary_path = os.path.join(OUT_DIR, "node_summary.csv")
    summary_df.to_csv(summary_path, index=False)
    print(f"\nWrote {len(summary_df)} rows to {summary_path}")

    # Write time-series sample CSV
    ts_df = pd.DataFrame(timeseries_rows)
    ts_path = os.path.join(OUT_DIR, "power_timeseries.csv")
    ts_df.to_csv(ts_path, index=False)
    print(f"Wrote {len(ts_df)} rows to {ts_path}")

    # Print quick diagnostic
    cpu = summary_df[summary_df.node_type == "CPU"]
    gpu = summary_df[summary_df.node_type == "GPU"]
    print(f"\n--- Quick Summary ---")
    print(f"CPU nodes: {len(cpu)}, GPU nodes: {len(gpu)}")
    print(f"Nodes with missing >10%: {(summary_df.missing_pct > 10).sum()}")
    print(f"Nodes with any zero power: {(summary_df.zero_power_count > 0).sum()}")
    print(f"Nodes with any above-max power: {(summary_df.above_max_power_count > 0).sum()}")
    print(f"Nodes with any below-idle power: {(summary_df.below_idle_power_count > 0).sum()}")
    print(f"Nodes with gaps: {(summary_df.gap_count > 0).sum()}")


if __name__ == "__main__":
    main()
