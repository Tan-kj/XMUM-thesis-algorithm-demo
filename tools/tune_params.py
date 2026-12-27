#!/usr/bin/env python3
"""Phase 7.3 hyperparameter sensitivity & compute-budget tuning sweep on real PCBs.

Runs structured sweeps on Small / Medium / Large representative boards selected from
`benchmarks/real/board_manifest.json` (respecting `extra_fixed` and `ignore_nets`):
  1. `board_oob_penalty` sweep: {1000.0, 2000.0, 5000.0} across seeds {42, 123}
  2. `grid_res` sweep: Large {1.0, 1.5, 2.0}, Medium {1.0, 1.5}, Small {1.0}
  3. Population / generation tier sweep: B1_low vs B2_mid vs B3_high

All temporary files are isolated in `benchmarks/real/tmp/tune_7_3/`.
Supports `--resume` to skip completed runs with valid `run_result.json`.

Outputs:
  - `benchmarks/real/tmp/tune_7_3/tuning_results.json`
  - `benchmarks/real/tuning_summary.md`

Usage:
  python -u tools/tune_params.py
  python -u tools/tune_params.py --resume
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

TOOLS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TOOLS_DIR.parent
SRC_DIR = REPO_ROOT / "src"

for p in (str(TOOLS_DIR), str(SRC_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from eval_kicad_external import evaluate_kicad_board, resolve_freerouting_jar  # noqa: E402
from json_to_kicad import write_layout_to_kicad  # noqa: E402
from kicad_to_json import convert_kicad_to_json  # noqa: E402
import pcb_engine  # noqa: E402


DEFAULT_MANIFEST = REPO_ROOT / "benchmarks" / "real" / "board_manifest.json"
DEFAULT_AUDIT_RECORDS = REPO_ROOT / "benchmarks" / "real" / "tmp" / "audit_7_1" / "audit_records.json"
DEFAULT_WORK_DIR = REPO_ROOT / "benchmarks" / "real" / "tmp" / "tune_7_3"
DEFAULT_SUMMARY_MD = REPO_ROOT / "benchmarks" / "real" / "tuning_summary.md"
DEFAULT_FR_JAR = REPO_ROOT / "tools" / "bin" / "freerouting-1.7.0.jar"

DEFAULT_REP_BOARDS: Dict[str, str] = {
    "Small": "kicad-workshop_fancyboard",
    "Medium": "data-manager_data-manager",
    "Large": "led_array_atmega8_led_array",
}

DEFAULT_SEEDS = [42, 123]
DEFAULT_OOB_VALUES = [1000.0, 2000.0, 5000.0]

# Population / generation budget tiers
BUDGET_TIERS: Dict[str, Dict[str, int]] = {
    "B1_low": {
        "group_pop_size": 25,
        "group_generations": 40,
        "group_routing_start_gen": 16,
        "out_pop_size": 30,
        "out_generations": 80,
        "out_routing_start_gen": 16,
        "out_combine_start_gen": 32,
        "out_full_reroute_interval": 20,
        "top_n": 5,
    },
    "B2_mid": {
        "group_pop_size": 30,
        "group_generations": 60,
        "group_routing_start_gen": 24,
        "out_pop_size": 40,
        "out_generations": 150,
        "out_routing_start_gen": 30,
        "out_combine_start_gen": 60,
        "out_full_reroute_interval": 25,
        "top_n": 8,
    },
    "B3_high": {
        "group_pop_size": 40,
        "group_generations": 80,
        "group_routing_start_gen": 32,
        "out_pop_size": 50,
        "out_generations": 240,
        "out_routing_start_gen": 48,
        "out_combine_start_gen": 96,
        "out_full_reroute_interval": 30,
        "top_n": 10,
    },
}

TIER_ORDER = {"Small": 0, "Medium": 1, "Large": 2}
BUDGET_ORDER = {"B1_low": 0, "B2_mid": 1, "B3_high": 2}


def _load_manifest(manifest_path: Path) -> List[Dict[str, Any]]:
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError(f"Expected list in {manifest_path}")
    return data


def _load_audit_baselines(audit_records_path: Path) -> Dict[str, Dict[str, Any]]:
    if not audit_records_path.is_file():
        return {}
    records = json.loads(audit_records_path.read_text(encoding="utf-8"))
    return {str(r["board_id"]): r for r in records if isinstance(r, dict) and "board_id" in r}


def _split_oob_fixed_vs_movable(
    metrics: Dict[str, Any], meta: Dict[str, Any]
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    fixed_refs = {fp["reference"] for fp in meta["footprints"].values() if fp.get("fixed", False)}
    oob_fixed: List[Dict[str, Any]] = []
    oob_movable: List[Dict[str, Any]] = []
    for item in metrics.get("oob_components", []):
        if item["reference"] in fixed_refs:
            oob_fixed.append(item)
        else:
            oob_movable.append(item)
    return oob_fixed, oob_movable


def _run_key(oob_penalty: float, grid_res: float, budget_name: str, seed: int) -> str:
    oob_s = str(int(oob_penalty)) if float(oob_penalty).is_integer() else str(oob_penalty).replace(".", "p")
    gres_s = str(grid_res).replace(".", "p")
    return f"oob{oob_s}_g{gres_s}_{budget_name}_s{seed}"


def _is_valid_run_result(path: Path) -> Optional[Dict[str, Any]]:
    if not path.is_file() or path.stat().st_size == 0:
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(data, dict):
        return None
    required = (
        "board_id",
        "tier",
        "oob_penalty",
        "grid_res",
        "budget",
        "seed",
        "ga_time_sec",
        "ga_best_fitness",
        "movable_oob_count",
        "movable_oob_max_mm",
        "fr_status",
        "fr_time_sec",
    )
    if not all(k in data for k in required):
        return None
    if data.get("fr_status") not in ("ok", "timeout"):
        return None
    return data


def _prepare_board_json(
    board_entry: Dict[str, Any],
    prep_dir: Path,
    resume: bool,
) -> Tuple[Path, Path, Path, Path]:
    board_id = board_entry["board_id"]
    src_pcb = REPO_ROOT / "benchmarks" / "real" / board_id / "processed.kicad_pcb"
    if not src_pcb.is_file():
        raise FileNotFoundError(f"Missing processed.kicad_pcb for {board_id}: {src_pcb}")

    conn_p = prep_dir / "connect.json"
    cfg_p = prep_dir / "config.json"
    meta_p = prep_dir / "meta.json"

    if resume and conn_p.is_file() and cfg_p.is_file() and meta_p.is_file():
        return src_pcb, conn_p, cfg_p, meta_p

    conn_p, cfg_p, meta_p = convert_kicad_to_json(
        input_pcb=src_pcb,
        out_dir=prep_dir,
        extra_fixed=board_entry.get("extra_fixed", []),
        ignore_nets=board_entry.get("ignore_nets", []),
        grid_res=1.0,
        oob_penalty=1000.0,
    )
    return src_pcb, conn_p, cfg_p, meta_p


def run_single_config(
    board_entry: Dict[str, Any],
    src_pcb: Path,
    conn_path: Path,
    cfg_path: Path,
    meta_path: Path,
    work_root: Path,
    jar_path: Path,
    oob_penalty: float,
    grid_res: float,
    budget_name: str,
    seed: int,
    max_passes: int,
    timeout_sec: int,
    fr_postroute_threads: int,
    resume: bool,
) -> Dict[str, Any]:
    board_id = board_entry["board_id"]
    tier = board_entry["tier"]
    rkey = _run_key(oob_penalty, grid_res, budget_name, seed)
    run_dir = work_root / board_id / rkey
    result_path = run_dir / "run_result.json"

    if resume:
        cached = _is_valid_run_result(result_path)
        if cached is not None:
            print(
                f"  [SKIP] {board_id:28s} | {rkey:30s} | "
                f"GA={cached['ga_time_sec']:6.2f}s | movOOB={cached['movable_oob_count']} "
                f"({cached['movable_oob_max_mm']:.2f}mm) | comp={cached.get('completion_rate_pct', 0):.2f}% | "
                f"rtDRC={cached.get('routing_drc_errors', '?')}",
                flush=True,
            )
            return cached

    run_dir.mkdir(parents=True, exist_ok=True)
    conn = json.loads(conn_path.read_text(encoding="utf-8"))
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    meta = json.loads(meta_path.read_text(encoding="utf-8"))

    budget_cfg = BUDGET_TIERS[budget_name]
    ga_params = dict(cfg)
    ga_params.update(budget_cfg)
    ga_params.update(
        {
            "seed": int(seed),
            "grid_res": float(grid_res),
            "board_oob_penalty": float(oob_penalty),
            "via_penalty": 25.0,
            "independent_via_penalty": 25.0,
            "board_hpwl_weight": 5.0,
            "stage2_angle_mutation_rate": 0.15,
            "use_annealed_softmax": True,
        }
    )

    ga_input = dict(conn)
    ga_input["PARAMS"] = ga_params

    print(
        f"  [RUN ] {board_id:28s} | {rkey:30s} "
        f"(grp={budget_cfg['group_pop_size']}/{budget_cfg['group_generations']}, "
        f"out={budget_cfg['out_pop_size']}/{budget_cfg['out_generations']}, "
        f"gres={grid_res}, oob={oob_penalty:g}, seed={seed}) ...",
        flush=True,
    )

    t0 = time.perf_counter()
    ga_res = pcb_engine.run_ga_optimization(ga_input)
    ga_elapsed = time.perf_counter() - t0

    best_ind = ga_res["best_individuals"][0]
    fits = ga_res["fitness_history"]
    if not all(math.isfinite(x) for x in fits) or not math.isfinite(best_ind["fitness"]):
        raise RuntimeError(f"Non-finite GA fitness detected on {board_id} / {rkey}!")

    best_json_path = run_dir / "best_00.json"
    best_json_path.write_text(json.dumps(best_ind, indent=2), encoding="utf-8")

    placed_pcb = run_dir / "placed_ours.kicad_pcb"
    write_layout_to_kicad(src_pcb, meta_path, best_json_path, placed_pcb)

    eval_dir = run_dir / "eval"
    metrics = evaluate_kicad_board(
        pcb_path=placed_pcb,
        out_dir=eval_dir,
        timeout_sec=timeout_sec,
        max_passes=max_passes,
        freerouting_jar=jar_path,
        skip_routing=False,
        fr_postroute_threads=fr_postroute_threads,
    )

    fr_status = str(metrics.get("status", "error"))
    fr_ok = fr_status == "ok"
    fr_time = float(metrics.get("timings_sec", {}).get("freerouting", 0.0))
    eval_total_time = float(metrics.get("timings_sec", {}).get("total", 0.0))

    if fr_ok:
        fixed_oob, movable_oob = _split_oob_fixed_vs_movable(metrics, meta)
        mov_oob_cnt = len(movable_oob)
        mov_oob_max = max((float(x["overhang_mm"]) for x in movable_oob), default=0.0)
        fix_oob_cnt = len(fixed_oob)
        comp_rate_pct = round(float(metrics["completion_rate"]) * 100.0, 2)
        unconn = int(metrics["unconnected_items"])
        total_edges = int(metrics["total_ratsnest_edges"])
        wire_mm = round(float(metrics["total_wire_length_mm"]), 2)
        vias = int(metrics["via_count"])
        tot_drc = int(metrics["drc_errors"])
        rt_drc = int(metrics["routing_drc_errors"])
        rt_drc_bd = metrics.get("routing_drc_breakdown", {})
    else:
        fixed_oob, movable_oob = [], []
        mov_oob_cnt = -1
        mov_oob_max = -1.0
        fix_oob_cnt = -1
        comp_rate_pct = None
        unconn = None
        total_edges = None
        wire_mm = None
        vias = None
        tot_drc = None
        rt_drc = None
        rt_drc_bd = {}

    s1_end_idx = min(len(fits) - 1, max(0, budget_cfg["out_combine_start_gen"] - 1))
    s2_mid_idx = min(len(fits) - 1, (s1_end_idx + len(fits) - 1) // 2)

    record: Dict[str, Any] = {
        "run_key": rkey,
        "board_id": board_id,
        "tier": tier,
        "layers": int(meta["copper_layers"]),
        "oob_penalty": float(oob_penalty),
        "grid_res": float(grid_res),
        "budget": budget_name,
        "budget_cfg": budget_cfg,
        "seed": int(seed),
        "ga_time_sec": round(ga_elapsed, 4),
        "ga_best_fitness": round(float(best_ind["fitness"]), 4),
        "ga_internal_wire_length": round(float(best_ind["total_wire_length"]), 4),
        "ga_internal_overlap_score": round(float(best_ind["overlap_score"]), 4),
        "ga_internal_wire_cross_count": int(best_ind["wire_cross_count"]),
        "ga_fit_stage1_end": round(float(fits[s1_end_idx]), 4),
        "ga_fit_stage2_mid": round(float(fits[s2_mid_idx]), 4),
        "ga_fit_stage2_end": round(float(fits[-1]), 4),
        "movable_oob_count": mov_oob_cnt,
        "movable_oob_max_mm": round(mov_oob_max, 4),
        "movable_oob_items": movable_oob,
        "fixed_oob_count": fix_oob_cnt,
        "fr_status": fr_status,
        "fr_time_sec": round(fr_time, 4),
        "eval_total_time_sec": round(eval_total_time, 4),
        "completion_rate_pct": comp_rate_pct,
        "unconnected_items": unconn,
        "total_ratsnest_edges": total_edges,
        "wire_length_mm": wire_mm,
        "via_count": vias,
        "drc_errors": tot_drc,
        "routing_drc_errors": rt_drc,
        "routing_drc_breakdown": rt_drc_bd,
    }

    result_path.write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    comp_s = f"{comp_rate_pct:.2f}%" if comp_rate_pct is not None else "N/A"
    wlen_s = f"{wire_mm:.1f}mm" if wire_mm is not None else "N/A"
    print(
        f"  [DONE] {board_id:28s} | {rkey:30s} | GA={ga_elapsed:6.2f}s | fit={best_ind['fitness']:10.1f} "
        f"(ov={best_ind['overlap_score']:.0f}) | movOOB={mov_oob_cnt} (+{mov_oob_max:.2f}mm) | "
        f"FR={fr_status} {fr_time:5.2f}s | comp={comp_s} | wire={wlen_s} | vias={vias} | rtDRC={rt_drc}",
        flush=True,
    )
    return record


def _mean(vals: List[Optional[float]]) -> Optional[float]:
    clean = [float(v) for v in vals if v is not None]
    if not clean:
        return None
    return statistics.mean(clean)


def _fmt(v: Optional[float], spec: str = ".2f", suffix: str = "") -> str:
    if v is None:
        return "—"
    return f"{v:{spec}}{suffix}"


def _build_sweep_plan(
    rep_boards: Dict[str, str],
    seeds: List[int],
    oob_values: List[float],
    ref_oob: float,
) -> List[Tuple[str, float, float, str, int, List[str]]]:
    """Build deduplicated sweep plan: (board_id, oob, grid_res, budget, seed, tags)."""
    plan_map: Dict[Tuple[str, float, float, str, int], List[str]] = {}

    def add(bid: str, oob: float, gres: float, budget: str, seed: int, tag: str) -> None:
        k = (bid, float(oob), float(gres), budget, int(seed))
        plan_map.setdefault(k, [])
        if tag not in plan_map[k]:
            plan_map[k].append(tag)

    small_id = rep_boards["Small"]
    med_id = rep_boards["Medium"]
    large_id = rep_boards["Large"]

    # 1. OOB penalty sensitivity sweep (B1_low, Small/Med gres=1.0, Large gres=1.5)
    for oob in oob_values:
        for s in seeds:
            add(small_id, oob, 1.0, "B1_low", s, "oob_sweep")
            add(med_id, oob, 1.0, "B1_low", s, "oob_sweep")
            add(large_id, oob, 1.5, "B1_low", s, "oob_sweep")

    # 2. grid_res comparison (B1_low, ref_oob)
    for s in seeds:
        add(small_id, ref_oob, 1.0, "B1_low", s, "grid_sweep")
        for gres in (1.0, 1.5):
            add(med_id, ref_oob, gres, "B1_low", s, "grid_sweep")
        for gres in (1.0, 1.5, 2.0):
            add(large_id, ref_oob, gres, "B1_low", s, "grid_sweep")

    # 3. Budget tier comparison (B1_low vs B2_mid vs B3_high, ref_oob)
    for budget in ("B1_low", "B2_mid", "B3_high"):
        for s in seeds:
            add(small_id, ref_oob, 1.0, budget, s, "budget_sweep")
            add(med_id, ref_oob, 1.0, budget, s, "budget_sweep")
            add(large_id, ref_oob, 1.5, budget, s, "budget_sweep")

    ordered: List[Tuple[str, float, float, str, int, List[str]]] = []
    for (bid, oob, gres, budget, seed), tags in plan_map.items():
        ordered.append((bid, oob, gres, budget, seed, tags))
    return ordered


def build_tuning_summary_md(
    records: List[Dict[str, Any]],
    manifest: List[Dict[str, Any]],
    audit_baselines: Dict[str, Dict[str, Any]],
    rep_boards: Dict[str, str],
    seeds: List[int],
    ref_oob: float,
    jar_path: Path,
    max_passes: int,
    timeout_sec: int,
) -> str:
    lines: List[str] = []
    lines.append("# Phase 7.3 Hyperparameter Sensitivity & Compute-Budget Tuning Summary")
    lines.append("")
    lines.append(f"- **Representative Boards** (from `benchmarks/real/board_manifest.json`):")
    for tier in ("Small", "Medium", "Large"):
        bid = rep_boards[tier]
        m = next(x for x in manifest if x["board_id"] == bid)
        lines.append(
            f"  - **{tier}**: `{bid}` (`{m['layers']}L`, `extra_fixed={m['extra_fixed']}`, `ignore_nets={m['ignore_nets']}`)"
        )
    lines.append(f"- **Seeds**: `{seeds}` (using Phase 7.3a `PARAMS[\"seed\"]` deterministic seeding)")
    lines.append(
        f"- **External Evaluator**: `{jar_path.name}` (`-mt 0`, `--max-passes {max_passes}`, `--timeout {timeout_sec}s`) + KiCad 10.0 DRC"
    )
    lines.append("- **Budget Tiers**:")
    for bname in ("B1_low", "B2_mid", "B3_high"):
        bc = BUDGET_TIERS[bname]
        lines.append(
            f"  - `{bname}`: `group={bc['group_pop_size']}/{bc['group_generations']}` (route `{bc['group_routing_start_gen']}`), "
            f"`out={bc['out_pop_size']}/{bc['out_generations']}` (route `{bc['out_routing_start_gen']}`, "
            f"combine `{bc['out_combine_start_gen']}`, reroute `{bc['out_full_reroute_interval']}`, `top_n={bc['top_n']}`)"
        )
    lines.append("")

    # Helper to render aggregated + per-seed tables
    def render_table(sub_records: List[Dict[str, Any]], group_label_fn) -> None:
        grouped: Dict[Tuple[str, str], List[Dict[str, Any]]] = defaultdict(list)
        order_keys: List[Tuple[str, str]] = []
        for r in sub_records:
            k = (r["board_id"], group_label_fn(r))
            if k not in grouped:
                order_keys.append(k)
            grouped[k].append(r)

        lines.append(
            "| Board | Tier | Config | Seed | GA Time (s) | Internal Fitness | Overlap | Mov OOB (cnt / max mm) | FR Time (s) | Completion | Wire Len (mm) | Vias | Routing DRC (Δ vs Orig) |"
        )
        lines.append(
            "| --- | :---: | --- | :---: | ---: | ---: | ---: | :---: | ---: | ---: | ---: | ---: | :---: |"
        )
        for bid, cfg_lbl in order_keys:
            grp = sorted(grouped[(bid, cfg_lbl)], key=lambda x: x["seed"])
            base_rt = None
            if bid in audit_baselines and audit_baselines[bid].get("human_orig", {}).get("status") == "ok":
                base_rt = int(audit_baselines[bid]["human_orig"]["routing_drc_errors"])

            for r in grp:
                oob_s = (
                    f"{r['movable_oob_count']} / +{r['movable_oob_max_mm']:.2f}"
                    if r["movable_oob_count"] >= 0
                    else "—"
                )
                if r["routing_drc_errors"] is not None:
                    d_s = f" ({r['routing_drc_errors'] - base_rt:+d})" if base_rt is not None else ""
                    drc_s = f"{r['routing_drc_errors']}{d_s}"
                else:
                    drc_s = f"`{r['fr_status']}`"
                lines.append(
                    f"| `{bid}` | {r['tier']} | {cfg_lbl} | {r['seed']} | "
                    f"{r['ga_time_sec']:.2f} | {r['ga_best_fitness']:.1f} | {r['ga_internal_overlap_score']:.0f} | "
                    f"{oob_s} | {r['fr_time_sec']:.2f} | {_fmt(r['completion_rate_pct'], '.2f', '%')} | "
                    f"{_fmt(r['wire_length_mm'], '.1f')} | {r['via_count'] if r['via_count'] is not None else '—'} | {drc_s} |"
                )

            if len(grp) >= 2:
                m_ga = _mean([x["ga_time_sec"] for x in grp])
                m_fit = _mean([x["ga_best_fitness"] for x in grp])
                m_ov = _mean([x["ga_internal_overlap_score"] for x in grp])
                m_oob_c = _mean([x["movable_oob_count"] for x in grp if x["movable_oob_count"] >= 0])
                m_oob_m = _mean([x["movable_oob_max_mm"] for x in grp if x["movable_oob_count"] >= 0])
                m_fr = _mean([x["fr_time_sec"] for x in grp])
                m_comp = _mean([x["completion_rate_pct"] for x in grp])
                m_wire = _mean([x["wire_length_mm"] for x in grp])
                m_vias = _mean([x["via_count"] for x in grp])
                m_drc = _mean([x["routing_drc_errors"] for x in grp])
                drc_mean_s = (
                    f"**{m_drc:.1f}**" + (f" ({m_drc - base_rt:+.1f})" if (base_rt is not None and m_drc is not None) else "")
                    if m_drc is not None
                    else "—"
                )
                lines.append(
                    f"| `{bid}` | {grp[0]['tier']} | **{cfg_lbl} (Mean)** | avg | "
                    f"**{_fmt(m_ga, '.2f')}** | **{_fmt(m_fit, '.1f')}** | **{_fmt(m_ov, '.0f')}** | "
                    f"**{_fmt(m_oob_c, '.1f')} / +{_fmt(m_oob_m, '.2f')}** | **{_fmt(m_fr, '.2f')}** | "
                    f"**{_fmt(m_comp, '.2f', '%')}** | **{_fmt(m_wire, '.1f')}** | **{_fmt(m_vias, '.1f')}** | {drc_mean_s} |"
                )
        lines.append("")

    # Reference baselines table
    lines.append("## 0. Human Baselines on Representative Boards (from Phase 7.1 Audit)")
    lines.append("")
    lines.append("| Board | Tier | Human-Orig Comp / Wire / Vias / Rt-DRC | Human-FR Comp / Wire / Vias / Rt-DRC / FR Time |")
    lines.append("| --- | :---: | :---: | :---: |")
    for tier in ("Small", "Medium", "Large"):
        bid = rep_boards[tier]
        ab = audit_baselines.get(bid, {})
        orig = ab.get("human_orig", {})
        fr = ab.get("human_fr", {})
        o_s = (
            f"{orig['completion_rate']*100:.2f}% / {orig['total_wire_length_mm']:.1f}mm / {orig['via_count']}v / {orig['routing_drc_errors']}"
            if orig.get("status") == "ok"
            else "—"
        )
        f_s = (
            f"{fr['completion_rate']*100:.2f}% / {fr['total_wire_length_mm']:.1f}mm / {fr['via_count']}v / {fr['routing_drc_errors']} / {fr['timings_sec']['freerouting']:.2f}s"
            if fr.get("status") == "ok"
            else "—"
        )
        lines.append(f"| `{bid}` | {tier} | {o_s} | {f_s} |")
    lines.append("")

    # Section 1: OOB penalty sweep
    lines.append("## 1. `board_oob_penalty` Sensitivity Sweep (`{1000.0, 2000.0, 5000.0}`, `B1_low`)")
    lines.append("")
    oob_recs = [r for r in records if "oob_sweep" in r.get("tags", [])]
    oob_recs.sort(key=lambda r: (TIER_ORDER.get(r["tier"], 9), r["oob_penalty"], r["seed"]))
    render_table(oob_recs, lambda r: f"`oob={int(r['oob_penalty'])}, g={r['grid_res']}`")

    # Section 2: grid_res comparison
    lines.append(f"## 2. `grid_res` Comparison (`B1_low`, `board_oob_penalty={int(ref_oob)}`)")
    lines.append("")
    grid_recs = [r for r in records if "grid_sweep" in r.get("tags", [])]
    grid_recs.sort(key=lambda r: (TIER_ORDER.get(r["tier"], 9), r["grid_res"], r["seed"]))
    render_table(grid_recs, lambda r: f"`g={r['grid_res']}, oob={int(r['oob_penalty'])}`")

    # Section 3: Population / Generation budget tiers
    lines.append(f"## 3. Population / Generation Tier Scaling (`B1_low` vs `B2_mid` vs `B3_high`, `oob={int(ref_oob)}`)")
    lines.append("")
    bud_recs = [r for r in records if "budget_sweep" in r.get("tags", [])]
    bud_recs.sort(key=lambda r: (TIER_ORDER.get(r["tier"], 9), BUDGET_ORDER.get(r["budget"], 9), r["seed"]))
    render_table(bud_recs, lambda r: f"`{r['budget']}, g={r['grid_res']}`")

    # Section 4: Compute Budget Estimation
    lines.append("## 4. Total Compute Budget Estimation (10 Boards × 7 Methods × 20 / 30 Repeats)")
    lines.append("")

    enabled_boards = [b for b in manifest if b.get("enabled", True)]
    tier_counts = {t: sum(1 for b in enabled_boards if b.get("tier") == t) for t in ("Small", "Medium", "Large")}
    n_boards = len(enabled_boards)

    # Compute measured per-tier mean GA and FR (and total eval) times per budget tier
    lines.append(
        f"Enabled suite composition in `board_manifest.json`: **{n_boards} boards** = "
        f"**{tier_counts['Small']} Small** + **{tier_counts['Medium']} Medium** + **{tier_counts['Large']} Large**."
    )
    lines.append("")
    lines.append(
        "Per-tier representative runtimes are measured from `kicad-workshop_fancyboard` (Small, `g=1.0`), "
        "`data-manager_data-manager` (Medium, `g=1.0`), and `led_array_atmega8_led_array` (Large, `g=1.5`)."
    )
    lines.append("")

    lines.append(
        "| Budget Tier | Tier Mean GA (S / M / L) | Tier Mean FR Eval (S / M / L) | 10-Board 1× Pass (GA / FR) | "
        "10×7×20 = 1,400 Runs (GA / FR / Total) | 10×7×30 = 2,100 Runs (GA / FR / Total) |"
    )
    lines.append("| --- | :---: | :---: | :---: | :---: | :---: |")

    tier_timing_summary: Dict[str, Dict[str, float]] = {}
    for bname in ("B1_low", "B2_mid", "B3_high"):
        ga_t: Dict[str, float] = {}
        fr_t: Dict[str, float] = {}
        for tier in ("Small", "Medium", "Large"):
            sub = [r for r in bud_recs if r["budget"] == bname and r["tier"] == tier]
            ga_t[tier] = statistics.mean(r["ga_time_sec"] for r in sub) if sub else 0.0
            fr_t[tier] = statistics.mean(r["eval_total_time_sec"] for r in sub) if sub else 0.0

        one_pass_ga_s = sum(tier_counts[t] * ga_t[t] for t in ("Small", "Medium", "Large"))
        one_pass_fr_s = sum(tier_counts[t] * fr_t[t] for t in ("Small", "Medium", "Large"))
        tier_timing_summary[bname] = {
            "one_pass_ga_s": one_pass_ga_s,
            "one_pass_fr_s": one_pass_fr_s,
            "ga_S": ga_t["Small"],
            "ga_M": ga_t["Medium"],
            "ga_L": ga_t["Large"],
            "fr_S": fr_t["Small"],
            "fr_M": fr_t["Medium"],
            "fr_L": fr_t["Large"],
        }

        ga_20_h = one_pass_ga_s * 7 * 20 / 3600.0
        fr_20_h = one_pass_fr_s * 7 * 20 / 3600.0
        tot_20_h = ga_20_h + fr_20_h

        ga_30_h = one_pass_ga_s * 7 * 30 / 3600.0
        fr_30_h = one_pass_fr_s * 7 * 30 / 3600.0
        tot_30_h = ga_30_h + fr_30_h

        lines.append(
            f"| **`{bname}`** | {ga_t['Small']:.1f}s / {ga_t['Medium']:.1f}s / {ga_t['Large']:.1f}s | "
            f"{fr_t['Small']:.1f}s / {fr_t['Medium']:.1f}s / {fr_t['Large']:.1f}s | "
            f"{one_pass_ga_s/60.0:.1f}m / {one_pass_fr_s/60.0:.1f}m | "
            f"**{ga_20_h:.1f}h** / {fr_20_h:.1f}h / **{tot_20_h:.1f}h** ({tot_20_h/24.0:.2f}d) | "
            f"**{ga_30_h:.1f}h** / {fr_30_h:.1f}h / **{tot_30_h:.1f}h** ({tot_30_h/24.0:.2f}d) |"
        )
    lines.append("")

    # Also show practical 5-GA-method breakdown (since Human-Orig & Human-FR are 1x deterministic,
    # while w/o PR&R has ~3x Stage II overhead)
    lines.append("### Practical Breakdown for the 7-Method Journal Suite")
    lines.append("")
    lines.append(
        "- **2 Deterministic Baselines (`Human-Orig`, `Human-FR`)**: Already audited `1×` per board in Phase 7.1 (`~110 s` total, `0 s` GA time)."
    )
    lines.append(
        "- **5 Stochastic GA Methods (`Ours-Full`, `w/o Ghost Pins`, `w/o Annealed Softmax`, `w/o PR&R`, `Stage I Only`)**:"
    )
    lines.append(
        "  - Note: `w/o PR&R` (`out_full_reroute_interval=1`) performs full global rerouting on every Stage II generation (~`2.5×–5×` slower than `Ours-Full`), "
        "whereas `Stage I Only` skips Stage II (~`0.6×–0.8×`). Thus the 5 stochastic GA methods combined take roughly **`~6.5×–8.5×`** the GA time of a single `Ours-Full` sweep (closely bracketing the nominal `7×` upper-bound formula above), while FreeRouting external evaluation runs `5×` (not `7×`)."
    )
    lines.append(
        "- **Dense Large-Board Caveat**: `Electronics-MainBoard_MainBoard` (`89` comps, `97` nets, `ignore_nets=[\"GND\"]`) and `a123-battery-integration_BCM` (`67` comps, `4L`, `ignore_nets=[\"GND\"]`) have more nets than `led_array_atmega8_led_array` (`25` nets), so real 10-board GA wall-clock time may be `~1.3×–1.8×` the representative estimate; using `grid_res=1.5` (or `2.0` on `Electronics-MainBoard_MainBoard` if needed) keeps them bounded."
    )
    lines.append("")

    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Phase 7.3 hyperparameter sensitivity & timing sweep.")
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST, help="Path to board_manifest.json.")
    parser.add_argument("--audit-records", type=Path, default=DEFAULT_AUDIT_RECORDS, help="Optional Phase 7.1 audit_records.json.")
    parser.add_argument("--work-dir", type=Path, default=DEFAULT_WORK_DIR, help="Temp directory under benchmarks/real/tmp/.")
    parser.add_argument("--summary-md", type=Path, default=DEFAULT_SUMMARY_MD, help="Output tuning_summary.md path.")
    parser.add_argument("--freerouting-jar", type=Path, default=None, help="FreeRouting JAR path.")
    parser.add_argument("--max-passes", type=int, default=50, help="FreeRouting max passes (default: 50).")
    parser.add_argument("--timeout", type=int, default=300, help="FreeRouting timeout in seconds (default: 300).")
    parser.add_argument("--fr-postroute-threads", type=int, default=0, help="FreeRouting -mt threads (default: 0).")
    parser.add_argument("--seeds", type=str, default="42,123", help="Comma-separated seeds (default: 42,123).")
    parser.add_argument("--oob-values", type=str, default="1000,2000,5000", help="Comma-separated OOB penalties.")
    parser.add_argument("--ref-oob", type=float, default=2000.0, help="Reference OOB penalty for grid/budget sweeps (default: 2000).")
    parser.add_argument("--small-board", type=str, default=DEFAULT_REP_BOARDS["Small"])
    parser.add_argument("--medium-board", type=str, default=DEFAULT_REP_BOARDS["Medium"])
    parser.add_argument("--large-board", type=str, default=DEFAULT_REP_BOARDS["Large"])
    parser.add_argument("--resume", action="store_true", help="Skip runs with existing complete run_result.json.")
    args = parser.parse_args()

    jar_path: Optional[Path] = args.freerouting_jar
    if jar_path is None and DEFAULT_FR_JAR.is_file():
        jar_path = DEFAULT_FR_JAR
    if jar_path is None:
        jar_path = resolve_freerouting_jar(None)
    if jar_path is None or not jar_path.is_file():
        print(f"[ERROR] FreeRouting JAR not found (expected {DEFAULT_FR_JAR}).", file=sys.stderr)
        return 1

    manifest = _load_manifest(args.manifest)
    manifest_by_id = {e["board_id"]: e for e in manifest}
    audit_baselines = _load_audit_baselines(args.audit_records)

    rep_boards = {
        "Small": args.small_board,
        "Medium": args.medium_board,
        "Large": args.large_board,
    }
    for tier, bid in rep_boards.items():
        if bid not in manifest_by_id:
            raise ValueError(f"Representative {tier} board '{bid}' not found in {args.manifest}")
        if not manifest_by_id[bid].get("enabled", True):
            raise ValueError(f"Representative {tier} board '{bid}' is disabled in {args.manifest}")

    seeds = [int(x.strip()) for x in args.seeds.split(",") if x.strip()]
    oob_values = [float(x.strip()) for x in args.oob_values.split(",") if x.strip()]

    plan = _build_sweep_plan(rep_boards, seeds, oob_values, args.ref_oob)
    print(f"[INFO] Phase 7.3 Tuning Sweep | Total unique runs: {len(plan)} | resume={args.resume}")
    print(f"[INFO] Rep boards: {rep_boards} | seeds={seeds} | oob={oob_values} | ref_oob={args.ref_oob}")
    print(f"[INFO] FreeRouting JAR: {jar_path} (-mt {args.fr_postroute_threads}, -mp {args.max_passes}, timeout={args.timeout}s)")

    # Prepare converted JSONs once per representative board
    prepped: Dict[str, Tuple[Path, Path, Path, Path]] = {}
    for tier in ("Small", "Medium", "Large"):
        bid = rep_boards[tier]
        entry = manifest_by_id[bid]
        prepped[bid] = _prepare_board_json(entry, args.work_dir / bid / "prep", resume=args.resume)

    t_all = time.perf_counter()
    results: List[Dict[str, Any]] = []
    for idx, (bid, oob, gres, budget, seed, tags) in enumerate(plan, start=1):
        print(f"\n--- Run {idx}/{len(plan)} ({', '.join(tags)}) ---", flush=True)
        src_pcb, conn_p, cfg_p, meta_p = prepped[bid]
        rec = run_single_config(
            board_entry=manifest_by_id[bid],
            src_pcb=src_pcb,
            conn_path=conn_p,
            cfg_path=cfg_p,
            meta_path=meta_p,
            work_root=args.work_dir,
            jar_path=jar_path,
            oob_penalty=oob,
            grid_res=gres,
            budget_name=budget,
            seed=seed,
            max_passes=args.max_passes,
            timeout_sec=args.timeout,
            fr_postroute_threads=args.fr_postroute_threads,
            resume=args.resume,
        )
        rec_with_tags = dict(rec)
        rec_with_tags["tags"] = tags
        results.append(rec_with_tags)

    args.work_dir.mkdir(parents=True, exist_ok=True)
    (args.work_dir / "tuning_results.json").write_text(
        json.dumps(results, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )

    md = build_tuning_summary_md(
        records=results,
        manifest=manifest,
        audit_baselines=audit_baselines,
        rep_boards=rep_boards,
        seeds=seeds,
        ref_oob=args.ref_oob,
        jar_path=jar_path,
        max_passes=args.max_passes,
        timeout_sec=args.timeout,
    )
    args.summary_md.parent.mkdir(parents=True, exist_ok=True)
    args.summary_md.write_text(md, encoding="utf-8")

    print(f"\n{'=' * 76}")
    print(f"[OK] Phase 7.3 sweep finished ({len(results)} runs) in {time.perf_counter() - t_all:.1f}s")
    print(f"     Summary : {args.summary_md}")
    print(f"     Raw JSON: {args.work_dir / 'tuning_results.json'}")
    print(f"{'=' * 76}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
