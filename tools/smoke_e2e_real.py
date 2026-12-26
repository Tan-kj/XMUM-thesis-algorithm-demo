#!/usr/bin/env python3
"""End-to-end 3-path smoke benchmark on real PCBench KiCad boards.

Paths evaluated per board:
  A. Human-Orig : Evaluate designer's original routed `processed.kicad_pcb` (`--skip-routing`).
  B. Human-FR   : Strip original routing, re-route designer's original placement via FreeRouting + KiCad DRC.
  C. Ours-Short : kicad_to_json -> pcb_engine short-gen GA -> json_to_kicad -> FreeRouting + KiCad DRC.

Outputs:
  - Temporary artifacts under `benchmarks/real/tmp/smoke_e2e/<board_id>/`
  - Markdown comparison report at `benchmarks/real/smoke_summary.md`

Usage:
  python tools/smoke_e2e_real.py
  python tools/smoke_e2e_real.py --boards kicad-workshop_fancyboard,data-manager_data-manager --max-passes 50 --timeout 180
"""

from __future__ import annotations

import argparse
import json
import math
import random
import sys
import time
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


DEFAULT_BOARDS = ["kicad-workshop_fancyboard", "data-manager_data-manager"]
DEFAULT_WORK_DIR = REPO_ROOT / "benchmarks" / "real" / "tmp" / "smoke_e2e"
DEFAULT_SUMMARY_MD = REPO_ROOT / "benchmarks" / "real" / "smoke_summary.md"


def _detect_edge_connectors(meta: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Inspect converted board metadata for edge-mounted connectors, headers, or overhanging parts."""
    ec = meta["edge_cuts_mm"]
    ex1, ey1, ex2, ey2 = ec["xmin"], ec["ymin"], ec["xmax"], ec["ymax"]
    notes: List[Dict[str, Any]] = []

    for cid, fp in sorted(meta["footprints"].items()):
        ref = fp["reference"]
        fpid = fp.get("fpid", "")
        cx, cy = fp["orig_center_kicad_mm"]
        w, h = fp["width_mm"], fp["height_mm"]
        ang = fp["orig_angle_kicad_deg"]
        rad = math.radians(ang)
        eff_w = abs(w * math.cos(rad)) + abs(h * math.sin(rad))
        eff_h = abs(w * math.sin(rad)) + abs(h * math.cos(rad))
        x1, x2 = cx - eff_w / 2.0, cx + eff_w / 2.0
        y1, y2 = cy - eff_h / 2.0, cy + eff_h / 2.0
        overhang = max(ex1 - x1, ey1 - y1, x2 - ex2, y2 - ey2)
        min_edge_gap = min(x1 - ex1, y1 - ey1, ex2 - x2, ey2 - y2)

        ref_up = ref.upper()
        fpid_low = fpid.lower()
        is_conn_like = (
            ref_up.startswith(("P", "J", "H", "CON", "USB", "SW"))
            or any(tok in fpid_low for tok in ("connect", "header", "usb", "rj45", "rj12", "jack", "socket", "mounting"))
        )
        if overhang > 0.05 or (is_conn_like and min_edge_gap < 3.0):
            notes.append(
                {
                    "id": cid,
                    "fpid": fpid,
                    "fixed": bool(fp.get("fixed", False)),
                    "overhang_mm": round(overhang, 2),
                    "min_edge_gap_mm": round(min_edge_gap, 2),
                }
            )
    return notes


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


def run_board_e2e(
    board_id: str,
    work_root: Path,
    max_passes: int,
    timeout_sec: int,
    freerouting_jar: Optional[Path],
    seed: int,
    group_pop: int,
    group_gen: int,
    out_pop: int,
    out_gen: int,
) -> Dict[str, Any]:
    src_pcb = REPO_ROOT / "benchmarks" / "real" / board_id / "processed.kicad_pcb"
    if not src_pcb.is_file():
        raise FileNotFoundError(f"Benchmark PCB not found: {src_pcb}")

    bwork = work_root / board_id
    prep_dir = bwork / "prep"
    dir_a = bwork / "path_a_human_orig"
    dir_b = bwork / "path_b_human_fr"
    dir_c = bwork / "path_c_ours_short"

    print(f"\n{'=' * 72}")
    print(f"[BOARD] {board_id} ({src_pcb})")
    print(f"{'=' * 72}")

    # 0. Convert KiCad -> JSON
    conn_path, cfg_path, meta_path = convert_kicad_to_json(src_pcb, prep_dir)
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    conn = json.loads(conn_path.read_text(encoding="utf-8"))
    params = json.loads(cfg_path.read_text(encoding="utf-8"))

    edge_notes = _detect_edge_connectors(meta)
    print(
        f"[INFO] Converted: {meta['copper_layers']}L | "
        f"{meta['edge_cuts_mm']['width']:.2f}x{meta['edge_cuts_mm']['height']:.2f} mm | "
        f"comps={len(conn['components'])} (fixed={conn['metadata']['fixed_count']}, "
        f"movable={len(conn['components']) - conn['metadata']['fixed_count']}) | "
        f"nets={len(conn['nets'])} | groups={len(conn['groups'])}"
    )
    if edge_notes:
        print(f"[INFO] Detected {len(edge_notes)} board-edge connector/header/overhanging component(s):")
        for n in edge_notes:
            tag = "FIXED" if n["fixed"] else "MOVABLE"
            print(
                f"       - {n['id']} [{tag}] ({n['fpid']}) | "
                f"overhang={n['overhang_mm']:+.2f} mm, min_edge_gap={n['min_edge_gap_mm']:+.2f} mm"
            )
    else:
        print("[INFO] No overhanging or board-edge connector/header footprints detected.")

    # ------------------------------------------------------------------
    # Path A: Human-Orig (--skip-routing)
    # ------------------------------------------------------------------
    print(f"\n[Path A] Human-Orig (--skip-routing) ...")
    metrics_a = evaluate_kicad_board(
        pcb_path=src_pcb,
        out_dir=dir_a,
        timeout_sec=timeout_sec,
        max_passes=max_passes,
        freerouting_jar=freerouting_jar,
        skip_routing=True,
    )
    print(
        f"[Path A] status={metrics_a['status']} | comp_rate={metrics_a.get('completion_rate', 0)*100:.2f}% | "
        f"wire={metrics_a.get('total_wire_length_mm', 0):.2f}mm | vias={metrics_a.get('via_count', 0)} | "
        f"drc={metrics_a.get('drc_errors', 0)} (routing={metrics_a.get('routing_drc_errors', 0)}) | "
        f"unconn={metrics_a.get('unconnected_items', 0)}"
    )

    # ------------------------------------------------------------------
    # Path B: Human-FR (clear tracks -> FreeRouting -> DRC)
    # ------------------------------------------------------------------
    print(f"\n[Path B] Human-FR (strip tracks -> FreeRouting max_passes={max_passes}) ...")
    human_unrouted_pcb = dir_b / "placed_human.kicad_pcb"
    write_layout_to_kicad(src_pcb, meta_path, conn_path, human_unrouted_pcb)
    metrics_b = evaluate_kicad_board(
        pcb_path=human_unrouted_pcb,
        out_dir=dir_b,
        timeout_sec=timeout_sec,
        max_passes=max_passes,
        freerouting_jar=freerouting_jar,
        skip_routing=False,
    )
    print(
        f"[Path B] status={metrics_b['status']} | comp_rate={metrics_b.get('completion_rate', 0)*100:.2f}% | "
        f"wire={metrics_b.get('total_wire_length_mm', 0):.2f}mm | vias={metrics_b.get('via_count', 0)} | "
        f"drc={metrics_b.get('drc_errors', 0)} (routing={metrics_b.get('routing_drc_errors', 0)}) | "
        f"unconn={metrics_b.get('unconnected_items', 0)} | fr_time={metrics_b['timings_sec']['freerouting']:.2f}s"
    )

    # ------------------------------------------------------------------
    # Path C: Ours-Short (pcb_engine short GA -> json_to_kicad -> FreeRouting -> DRC)
    # ------------------------------------------------------------------
    print(
        f"\n[Path C] Ours-Short (GA group={group_pop}/{group_gen}, out={out_pop}/{out_gen}, seed={seed}) ..."
    )
    random.seed(seed)
    ga_params = dict(params)
    ga_params.update(
        {
            "seed": seed,
            "via_penalty": 25.0,
            "independent_via_penalty": 25.0,
            "board_hpwl_weight": 5.0,
            "group_pop_size": group_pop,
            "group_generations": group_gen,
            "group_routing_start_gen": max(1, int(group_gen * 0.4)),
            "out_pop_size": out_pop,
            "out_generations": out_gen,
            "out_routing_start_gen": max(1, int(out_gen * 0.2)),
            "out_combine_start_gen": max(2, int(out_gen * 0.4)),
            "out_full_reroute_interval": 20,
            "top_n": 5,
        }
    )
    ga_input = dict(conn)
    ga_input["PARAMS"] = ga_params

    t0 = time.perf_counter()
    ga_res = pcb_engine.run_ga_optimization(ga_input)
    ga_elapsed = time.perf_counter() - t0

    best_ind = ga_res["best_individuals"][0]
    fits = ga_res["fitness_history"]
    if not all(math.isfinite(x) for x in fits) or not math.isfinite(best_ind["fitness"]):
        raise RuntimeError(f"Non-finite GA fitness detected on {board_id}!")

    dir_c.mkdir(parents=True, exist_ok=True)
    best_json_path = dir_c / "best_00.json"
    best_json_path.write_text(json.dumps(best_ind, indent=2), encoding="utf-8")

    ours_placed_pcb = dir_c / "placed_ours.kicad_pcb"
    write_layout_to_kicad(src_pcb, meta_path, best_json_path, ours_placed_pcb)

    metrics_c = evaluate_kicad_board(
        pcb_path=ours_placed_pcb,
        out_dir=dir_c,
        timeout_sec=timeout_sec,
        max_passes=max_passes,
        freerouting_jar=freerouting_jar,
        skip_routing=False,
    )
    metrics_c["ga_time_sec"] = round(ga_elapsed, 4)
    metrics_c["ga_best_fitness"] = round(float(best_ind["fitness"]), 4)
    metrics_c["ga_internal_wire_length"] = round(float(best_ind["total_wire_length"]), 4)
    metrics_c["ga_internal_overlap_score"] = round(float(best_ind["overlap_score"]), 4)
    metrics_c["ga_internal_wire_cross_count"] = int(best_ind["wire_cross_count"])
    (dir_c / "metrics.json").write_text(json.dumps(metrics_c, indent=2, ensure_ascii=False), encoding="utf-8")

    oob_c_fixed, oob_c_movable = _split_oob_fixed_vs_movable(metrics_c, meta)
    print(
        f"[Path C] status={metrics_c['status']} | comp_rate={metrics_c.get('completion_rate', 0)*100:.2f}% | "
        f"wire={metrics_c.get('total_wire_length_mm', 0):.2f}mm | vias={metrics_c.get('via_count', 0)} | "
        f"drc={metrics_c.get('drc_errors', 0)} (routing={metrics_c.get('routing_drc_errors', 0)}) | "
        f"unconn={metrics_c.get('unconnected_items', 0)} | "
        f"oob={metrics_c.get('oob_comp_count', 0)} (fixed={len(oob_c_fixed)}, movable={len(oob_c_movable)}) | "
        f"ga_time={ga_elapsed:.2f}s | fr_time={metrics_c['timings_sec']['freerouting']:.2f}s"
    )

    return {
        "board_id": board_id,
        "meta": meta,
        "comp_count": len(conn["components"]),
        "fixed_count": conn["metadata"]["fixed_count"],
        "net_count": len(conn["nets"]),
        "edge_notes": edge_notes,
        "paths": {
            "Human-Orig": metrics_a,
            "Human-FR": metrics_b,
            "Ours-Short": metrics_c,
        },
        "ga_elapsed": ga_elapsed,
    }


def _fmt_oob(metrics: Dict[str, Any], meta: Dict[str, Any]) -> str:
    if metrics.get("status") != "ok":
        return "—"
    fixed_oob, movable_oob = _split_oob_fixed_vs_movable(metrics, meta)
    total = len(fixed_oob) + len(movable_oob)
    return f"{total} (fix:{len(fixed_oob)}, mov:{len(movable_oob)})"


def _fmt_delta(val: Optional[int], base: Optional[int]) -> str:
    if val is None or base is None:
        return "—"
    d = val - base
    return f"{d:+d}"


def build_summary_markdown(
    results: List[Dict[str, Any]],
    max_passes: int,
    timeout_sec: int,
    ga_cfg_desc: str,
    jar_path: Optional[Path],
) -> str:
    lines: List[str] = []
    lines.append("# Real PCB End-to-End Smoke Benchmark Summary (Phase 6.4)")
    lines.append("")
    lines.append(f"- **FreeRouting JAR**: `{jar_path.name if jar_path else 'N/A'}` (`--max-passes {max_passes}`, `--timeout {timeout_sec}s`)")
    lines.append(f"- **Ours-Short GA Config**: `{ga_cfg_desc}`")
    lines.append("- **KiCad DRC**: KiCad 10.0 `kicad-cli pcb drc --format json --refill-zones --severity-all`")
    lines.append("")
    lines.append("## Comparison Table (Paths A / B / C)")
    lines.append("")
    lines.append(
        "| Board | Path | Status | Completion | Wire Len (mm) | Vias | Total DRC / Routing DRC | ΔDRC vs Orig (Total / Routing) | Unconnected | OOB Comps (Fixed / Movable) | GA Time (s) | FR Time (s) |"
    )
    lines.append(
        "| --- | --- | :---: | ---: | ---: | ---: | :---: | :---: | :---: | :---: | ---: | ---: |"
    )

    for res in results:
        bid = res["board_id"]
        meta = res["meta"]
        base_m = res["paths"]["Human-Orig"]
        base_tot_drc = base_m.get("drc_errors") if base_m.get("status") == "ok" else None
        base_rt_drc = base_m.get("routing_drc_errors") if base_m.get("status") == "ok" else None

        for pname in ("Human-Orig", "Human-FR", "Ours-Short"):
            m = res["paths"][pname]
            st = m.get("status", "error")
            ok = st == "ok"
            comp_rate = f"{m['completion_rate'] * 100:.2f}%" if ok else "—"
            wlen = f"{m['total_wire_length_mm']:.2f}" if ok else "—"
            vias = str(m["via_count"]) if ok else "—"
            if ok:
                tot_drc = m["drc_errors"]
                rt_drc = m["routing_drc_errors"]
                drc_str = f"{tot_drc} / {rt_drc}"
                if pname == "Human-Orig":
                    delta_str = "0 / 0 (ref)"
                else:
                    delta_str = f"{_fmt_delta(tot_drc, base_tot_drc)} / {_fmt_delta(rt_drc, base_rt_drc)}"
                unconn_str = f"{m['unconnected_items']} / {m['total_ratsnest_edges']}"
            else:
                drc_str = "—"
                delta_str = "—"
                unconn_str = "—"

            oob_str = _fmt_oob(m, meta)
            ga_t = f"{m['ga_time_sec']:.2f}" if pname == "Ours-Short" and "ga_time_sec" in m else "—"
            fr_t = f"{m['timings_sec']['freerouting']:.2f}" if pname != "Human-Orig" else "—"

            lines.append(
                f"| `{bid}` | **{pname}** | `{st}` | {comp_rate} | {wlen} | {vias} | {drc_str} | {delta_str} | {unconn_str} | {oob_str} | {ga_t} | {fr_t} |"
            )

    lines.append("")
    lines.append("## Per-Board Diagnostics & Edge-Connector Notes")
    lines.append("")
    for res in results:
        bid = res["board_id"]
        meta = res["meta"]
        ec = meta["edge_cuts_mm"]
        lines.append(
            f"### `{bid}` ({meta['copper_layers']}L, `{ec['width']:.2f} x {ec['height']:.2f} mm`, "
            f"`{res['comp_count']}` comps = `{res['fixed_count']}` fixed + `{res['comp_count'] - res['fixed_count']}` movable, "
            f"`{res['net_count']}` nets)"
        )
        lines.append("")
        if res["edge_notes"]:
            lines.append("- **Board-edge connectors / headers / overhanging footprints detected**:")
            for n in res["edge_notes"]:
                tag = "FIXED" if n["fixed"] else "MOVABLE"
                lines.append(
                    f"  - `{n['id']}` (`{tag}`, `{n['fpid']}`): overhang `{n['overhang_mm']:+.2f} mm`, min edge gap `{n['min_edge_gap_mm']:+.2f} mm`"
                )
        else:
            lines.append("- **Board-edge connectors / headers**: None detected.")

        for pname in ("Human-Orig", "Human-FR", "Ours-Short"):
            m = res["paths"][pname]
            if m.get("status") != "ok":
                lines.append(f"- **{pname}**: `{m.get('status')}` — {m.get('message', '')}")
                continue
            fixed_oob, movable_oob = _split_oob_fixed_vs_movable(m, meta)
            rt_bd = m.get("routing_drc_breakdown", {})
            mov_oob_desc = (
                ", ".join(f"`{x['reference']}` (+{x['overhang_mm']:.2f} mm)" for x in movable_oob)
                if movable_oob
                else "none"
            )
            fix_oob_desc = (
                ", ".join(f"`{x['reference']}` (+{x['overhang_mm']:.2f} mm)" for x in fixed_oob)
                if fixed_oob
                else "none"
            )
            lines.append(
                f"- **{pname}**: routing DRC breakdown = `{rt_bd}` | "
                f"fixed OOB ({len(fixed_oob)}) = {fix_oob_desc} | "
                f"movable OOB ({len(movable_oob)}) = {mov_oob_desc}"
            )
        lines.append("")

    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="Run 3-path E2E smoke benchmark on real KiCad boards.")
    parser.add_argument(
        "--boards",
        type=str,
        default=",".join(DEFAULT_BOARDS),
        help=f"Comma-separated board IDs under benchmarks/real/ (default: {','.join(DEFAULT_BOARDS)}).",
    )
    parser.add_argument("--work-dir", type=Path, default=DEFAULT_WORK_DIR, help="Working directory for tmp outputs.")
    parser.add_argument("--summary-md", type=Path, default=DEFAULT_SUMMARY_MD, help="Output Markdown summary path.")
    parser.add_argument("--max-passes", type=int, default=50, help="FreeRouting max passes (default: 50).")
    parser.add_argument("--timeout", type=int, default=180, help="FreeRouting timeout in seconds (default: 180).")
    parser.add_argument("--freerouting-jar", type=Path, default=None, help="Optional explicit FreeRouting JAR path.")
    parser.add_argument("--seed", type=int, default=42, help="Seed label for Ours-Short (default: 42).")
    parser.add_argument("--group-pop", type=int, default=30, help="GA group_pop_size (default: 30).")
    parser.add_argument("--group-gen", type=int, default=50, help="GA group_generations (default: 50).")
    parser.add_argument("--out-pop", type=int, default=30, help="GA out_pop_size (default: 30).")
    parser.add_argument("--out-gen", type=int, default=100, help="GA out_generations (default: 100).")
    args = parser.parse_args()

    jar_path = resolve_freerouting_jar(args.freerouting_jar)
    if jar_path is None:
        print(
            "[ERROR] FreeRouting JAR not found. Put freerouting-*.jar in tools/bin/, set FREEROUTING_JAR, "
            "or pass --freerouting-jar.",
            file=sys.stderr,
        )
        return 1

    board_ids = [b.strip() for b in args.boards.split(",") if b.strip()]
    results: List[Dict[str, Any]] = []
    for bid in board_ids:
        res = run_board_e2e(
            board_id=bid,
            work_root=args.work_dir,
            max_passes=args.max_passes,
            timeout_sec=args.timeout,
            freerouting_jar=jar_path,
            seed=args.seed,
            group_pop=args.group_pop,
            group_gen=args.group_gen,
            out_pop=args.out_pop,
            out_gen=args.out_gen,
        )
        results.append(res)

    ga_cfg_desc = (
        f"group={args.group_pop}/{args.group_gen}, out={args.out_pop}/{args.out_gen}, "
        f"seed={args.seed}, via_penalty=25.0, board_hpwl_weight=5.0"
    )
    md = build_summary_markdown(
        results=results,
        max_passes=args.max_passes,
        timeout_sec=args.timeout,
        ga_cfg_desc=ga_cfg_desc,
        jar_path=jar_path,
    )
    args.summary_md.parent.mkdir(parents=True, exist_ok=True)
    args.summary_md.write_text(md, encoding="utf-8")

    print(f"\n{'=' * 72}")
    print(f"[OK] Saved E2E smoke summary to: {args.summary_md}")
    print(f"{'=' * 72}\n")
    print(md)
    return 0


if __name__ == "__main__":
    sys.exit(main())
