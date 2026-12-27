#!/usr/bin/env python3
"""Convert a KiCad (.kicad_pcb) board into pcb_engine JSON inputs (connect.json, config.json, meta.json).

All KiCad `pcbnew` API calls are executed inside KiCad's bundled `python.exe` via subprocess,
reusing `tools/check_env.py` for KiCad path discovery.

Usage:
  python tools/kicad_to_json.py --input benchmarks/real/<id>/processed.kicad_pcb --out-dir benchmarks/real/tmp/<id>
"""

from __future__ import annotations

import argparse
import json
import math
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

# Reuse KiCad path discovery from tools/check_env.py
TOOLS_DIR = Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from check_env import find_kicad_bin  # noqa: E402


DEFAULT_PARAMS_TEMPLATE: Dict[str, Any] = {
    "num_layers": 2,
    "grid_res": 1.0,
    "wirelength_weight": 1.0,
    "capacitance_weight": 1.0,
    "base_wire_cross_penalty": 500.0,
    "base_component_overlap_penalty": 6000.0,
    "group_base_component_overlap_penalty": 6000.0,
    "wire_comp_overlap_penalty": 400.0,
    "via_penalty": 25.0,
    "independent_via_penalty": 25.0,
    "board_hpwl_weight": 5.0,
    "board_oob_penalty": 2000.0,
    "distance_weight": 0.5,
    "centripetal_factor": 0.15,
    "layout_score_cap_weight": 1.5,
    "layout_score_wire_weight": 1.0,
    "layout_score_congestion_weight": 5.0,
    "component_repulsion_weight": 30.0,
    "group_repulsion_weight": 30.0,
    "group_pop_size": 300,
    "group_generations": 500,
    "group_routing_start_gen": 200,
    "group_mutation_rate": 0.2,
    "group_crossover_rate": 0.7,
    "group_tournament_size": 3,
    "group_area_coef": 2.5,
    "top_n": 10,
    "diversity_threshold": 1.0,
    "out_pop_size": 300,
    "out_generations": 3000,
    "out_routing_start_gen": 300,
    "out_combine_start_gen": 800,
    "out_mutation_rate": 0.2,
    "out_crossover_rate": 0.7,
    "out_tournament_size": 3,
    "ema_alpha": 0.3,
    "softmax_t0": 5000.0,
    "softmax_tend": 10.0,
    "stage2_step_max_factor": 0.05,
    "stage2_step_min_factor": 0.0005,
    "out_full_reroute_interval": 30,
    "diversity_std_threshold": 0.0001,
    "diversity_mutation_delta": 0.005,
    "diversity_crossover_delta": 0.2,
}


def find_kicad_python() -> Path:
    kicad_bin = find_kicad_bin()
    if kicad_bin is None:
        raise RuntimeError(
            "KiCad bin directory not found. Set KICAD_BIN or install KiCad under C:\\Program Files\\KiCad\\*\\bin."
        )
    for name in ("python.exe", "python"):
        cand = kicad_bin / name
        if cand.is_file():
            return cand
    raise RuntimeError(f"KiCad bundled python executable not found in {kicad_bin}")


def _normalize_angle(deg: float) -> float:
    ang = deg % 360.0
    if abs(ang) < 1e-9 or abs(ang - 360.0) < 1e-9:
        return 0.0
    return ang


def _kicad_rotate(dx: float, dy: float, deg: float) -> Tuple[float, float]:
    """Exact KiCad 10 rotation matrix (CCW in Y-down coordinates)."""
    rad = math.radians(deg)
    c = math.cos(rad)
    s = math.sin(rad)
    return (dx * c + dy * s, -dx * s + dy * c)


def _should_skip_footprint(ref: str, fpid: str, pad_count: int) -> Optional[str]:
    ref_up = ref.strip().upper()
    fpid_low = fpid.strip().lower()

    # Always keep H* mounting holes (even if 0 pads)
    if ref_up.startswith("H"):
        return None

    # Filter fiducials (alignment markers)
    if ref_up.startswith("FID") or "fiducial" in fpid_low:
        return "fiducial_marker"

    # Filter pure silkscreen / logos / graphic footprints with 0 pads
    if pad_count == 0:
        return "zero_pad_graphic_or_silkscreen"

    return None


def _is_auto_fixed(ref: str, extra_fixed: Set[str]) -> bool:
    ref_clean = ref.strip()
    ref_up = ref_clean.upper()
    if ref_up in extra_fixed or ref_clean in extra_fixed:
        return True
    if ref_up.startswith("J") or ref_up.startswith("H") or re.match(r"^P\d+", ref_up):
        return True
    return False


def _union_bboxes_mm(items: Sequence[Any], pcbnew: Any) -> Optional[Tuple[float, float, float, float]]:
    xmin = math.inf
    ymin = math.inf
    xmax = -math.inf
    ymax = -math.inf
    found = False
    for it in items:
        bb = it.GetBoundingBox()
        l = pcbnew.ToMM(bb.GetLeft())
        t = pcbnew.ToMM(bb.GetTop())
        r = pcbnew.ToMM(bb.GetRight())
        b = pcbnew.ToMM(bb.GetBottom())
        if r >= l and b >= t:
            xmin = min(xmin, l)
            ymin = min(ymin, t)
            xmax = max(xmax, r)
            ymax = max(ymax, b)
            found = True
    if not found:
        return None
    return (xmin, ymin, xmax, ymax)


def _compute_fp_bbox_at_zero_deg(fp: Any, pcbnew: Any) -> Tuple[Tuple[float, float, float, float], str]:
    """Compute footprint bounding box (xmin, ymin, xmax, ymax) in mm at 0 deg rotation.

    Priority:
      1. F.CrtYd graphical items (if non-degenerate)
      2. Pads + F.Fab graphical items (if non-degenerate)
      3. All graphical items / GetBoundingBox(False, False) / 1x1mm fallback
    """
    graphical = list(fp.GraphicalItems())
    pads = list(fp.Pads())

    crtyd_items = [
        g for g in graphical
        if g.GetLayer() == pcbnew.F_CrtYd or g.GetLayerName() in ("F.CrtYd", "F.Courtyard")
    ]
    bb = _union_bboxes_mm(crtyd_items, pcbnew)
    if bb is not None and (bb[2] - bb[0]) > 1e-3 and (bb[3] - bb[1]) > 1e-3:
        return bb, "F.CrtYd"

    fab_items = [
        g for g in graphical
        if g.GetLayer() == pcbnew.F_Fab or g.GetLayerName() == "F.Fab"
    ]
    bb = _union_bboxes_mm(pads + fab_items, pcbnew)
    if bb is not None and (bb[2] - bb[0]) > 1e-3 and (bb[3] - bb[1]) > 1e-3:
        return bb, "Pads+F.Fab"

    # Fallback for 0-pad mounting holes or footprints with only silkscreen/edge items
    bb = _union_bboxes_mm(pads + graphical, pcbnew)
    if bb is not None and (bb[2] - bb[0]) > 1e-3 and (bb[3] - bb[1]) > 1e-3:
        return bb, "FallbackGraphics"

    fb = fp.GetBoundingBox(False, False)
    l, t, r, b = (
        pcbnew.ToMM(fb.GetLeft()),
        pcbnew.ToMM(fb.GetTop()),
        pcbnew.ToMM(fb.GetRight()),
        pcbnew.ToMM(fb.GetBottom()),
    )
    if (r - l) > 1e-3 and (b - t) > 1e-3:
        return (l, t, r, b), "FallbackFootprintBBox"

    pos = fp.GetPosition()
    ax, ay = pcbnew.ToMM(pos.x), pcbnew.ToMM(pos.y)
    return (ax - 0.5, ay - 0.5, ax + 0.5, ay + 0.5), "FallbackMinimal"


def _auto_extract_groups(
    nets: List[Dict[str, Any]],
    movable_refs: List[str],
    max_group_size: int = 7,
) -> List[Dict[str, Any]]:
    """Cluster strongly connected movable components (same heuristic as PCB_connect_generator.py)."""
    movable_set = set(movable_refs)
    edges: Dict[str, Dict[str, float]] = {ref: {} for ref in movable_refs}
    total_comps = max(1, len(movable_refs))

    for net in nets:
        comps_in_net = sorted({c["comp_id"] for c in net["connections"] if c["comp_id"] in movable_set})
        n = len(comps_in_net)
        if n < 2 or n > max(15, int(total_comps * 0.25)):
            continue
        weight = 1.0 / (n - 1)
        for i in range(n):
            for j in range(i + 1, n):
                c1, c2 = comps_in_net[i], comps_in_net[j]
                edges[c1][c2] = edges[c1].get(c2, 0.0) + weight
                edges[c2][c1] = edges[c2].get(c1, 0.0) + weight

    groups: Dict[str, List[str]] = {ref: [ref] for ref in movable_refs}
    group_id_map: Dict[str, str] = {ref: ref for ref in movable_refs}

    edge_list: List[Tuple[float, str, str]] = []
    for c1, neighbors in edges.items():
        for c2, w in neighbors.items():
            if c1 < c2:
                edge_list.append((w, c1, c2))
    edge_list.sort(key=lambda x: (-x[0], x[1], x[2]))

    for _, c1, c2 in edge_list:
        g1, g2 = group_id_map[c1], group_id_map[c2]
        if g1 != g2 and (len(groups[g1]) + len(groups[g2]) <= max_group_size):
            for member in groups[g2]:
                groups[g1].append(member)
                group_id_map[member] = g1
            del groups[g2]

    out_groups: List[Dict[str, Any]] = []
    g_idx = 1
    for members in groups.values():
        if len(members) >= 2:
            out_groups.append({"group_name": f"AutoGroup_{g_idx}", "members": sorted(members)})
            g_idx += 1
    return out_groups


def _kicad_worker(args_json_path: Path, result_json_path: Path) -> int:
    """Worker executed inside KiCad's bundled python.exe."""
    import pcbnew  # type: ignore

    req = json.loads(args_json_path.read_text(encoding="utf-8"))
    pcb_path = Path(req["pcb_path"])
    extra_fixed: Set[str] = {x.strip().upper() for x in req.get("extra_fixed", []) if x.strip()}
    ignore_nets: Set[str] = {x.strip() for x in req.get("ignore_nets", []) if x.strip()}
    high_fanout_threshold = int(req.get("high_fanout_threshold", 25))
    grid_res = float(req.get("grid_res", 1.0))
    oob_penalty = float(req.get("oob_penalty", 2000.0))

    board = pcbnew.LoadBoard(str(pcb_path))
    copper_layers = int(board.GetCopperLayerCount())

    # 1. Edge.Cuts bounding box -> coordinate origin
    ebbox = board.GetBoardEdgesBoundingBox()
    ec_xmin = pcbnew.ToMM(ebbox.GetLeft())
    ec_ymin = pcbnew.ToMM(ebbox.GetTop())
    ec_xmax = pcbnew.ToMM(ebbox.GetRight())
    ec_ymax = pcbnew.ToMM(ebbox.GetBottom())
    ec_width = ec_xmax - ec_xmin
    ec_height = ec_ymax - ec_ymin

    if ec_width <= 1e-3 or ec_height <= 1e-3:
        # Fallback to overall board bounding box if Edge.Cuts is absent/degenerate
        fbbox = board.GetBoundingBox()
        ec_xmin = pcbnew.ToMM(fbbox.GetLeft())
        ec_ymin = pcbnew.ToMM(fbbox.GetTop())
        ec_xmax = pcbnew.ToMM(fbbox.GetRight())
        ec_ymax = pcbnew.ToMM(fbbox.GetBottom())
        ec_width = max(1.0, ec_xmax - ec_xmin)
        ec_height = max(1.0, ec_ymax - ec_ymin)

    # Coordinate mapping:
    #   KiCad (X right, Y down) -> Engine (X right, Y up, board in [0, W] x [0, H])
    #   x_eng = x_kicad - origin_x          (origin_x = ec_xmin)
    #   y_eng = origin_y - y_kicad          (origin_y = ec_ymax)
    #   angle_eng = angle_kicad % 360.0     (both CCW!)
    origin_x = ec_xmin
    origin_y = ec_ymax

    components: List[Dict[str, Any]] = []
    meta_footprints: Dict[str, Any] = {}
    skipped_footprints: List[Dict[str, Any]] = []
    net_connections: Dict[str, List[Dict[str, str]]] = {}

    seen_refs: Dict[str, int] = {}
    all_fps = sorted(
        list(board.GetFootprints()),
        key=lambda f: (f.GetReference(), pcbnew.ToMM(f.GetPosition().x), pcbnew.ToMM(f.GetPosition().y)),
    )

    for fp in all_fps:
        raw_ref = fp.GetReference().strip() or "UNNAMED"
        fpid = fp.GetFPIDAsString() if hasattr(fp, "GetFPIDAsString") else ""
        pads = list(fp.Pads())

        skip_reason = _should_skip_footprint(raw_ref, fpid, len(pads))
        if skip_reason is not None:
            skipped_footprints.append(
                {
                    "reference": raw_ref,
                    "fpid": fpid,
                    "pad_count": len(pads),
                    "reason": skip_reason,
                }
            )
            continue

        # Ensure unique comp_id if duplicate reference ever exists
        occ = seen_refs.get(raw_ref, 0) + 1
        seen_refs[raw_ref] = occ
        comp_id = raw_ref if occ == 1 else f"{raw_ref}__{occ}"

        orig_pos = fp.GetPosition()
        ax_k = pcbnew.ToMM(orig_pos.x)
        ay_k = pcbnew.ToMM(orig_pos.y)
        orig_angle_k = _normalize_angle(float(fp.GetOrientationDegrees()))

        # Temporarily rotate to 0 deg to measure canonical width/height, anchor offset, and local pins
        fp.SetOrientationDegrees(0.0)
        (bb_xmin, bb_ymin, bb_xmax, bb_ymax), bbox_source = _compute_fp_bbox_at_zero_deg(fp, pcbnew)

        width_mm = bb_xmax - bb_xmin
        height_mm = bb_ymax - bb_ymin
        anchor_offset_x_k = ((bb_xmin + bb_xmax) / 2.0) - ax_k
        anchor_offset_y_k = ((bb_ymin + bb_ymax) / 2.0) - ay_k

        # Extract pads with deterministic unique pin names
        pins_list: List[Dict[str, Any]] = []
        pad_name_counts: Dict[str, int] = {}
        unnamed_idx = 0

        for pad in pads:
            ppos = pad.GetPosition()
            px0_k = pcbnew.ToMM(ppos.x)
            py0_k = pcbnew.ToMM(ppos.y)

            # Offset from body center at 0 deg in KiCad coords
            pdx_k = (px0_k - ax_k) - anchor_offset_x_k
            pdy_k = (py0_k - ay_k) - anchor_offset_y_k

            # Convert local offset to Engine Y-up coords
            pdx_e = pdx_k
            pdy_e = -pdy_k

            raw_pname = pad.GetName().strip()
            if not raw_pname:
                unnamed_idx += 1
                pname = f"_PAD{unnamed_idx}"
            else:
                cnt = pad_name_counts.get(raw_pname, 0) + 1
                pad_name_counts[raw_pname] = cnt
                pname = raw_pname if cnt == 1 else f"{raw_pname}__{cnt}"

            pins_list.append(
                {
                    "name": pname,
                    "dx": round(pdx_e, 6),
                    "dy": round(pdy_e, 6),
                }
            )

            net_name = pad.GetNetname().strip()
            if net_name and not net_name.lower().startswith("unconnected-") and net_name not in ignore_nets:
                net_connections.setdefault(net_name, []).append(
                    {"comp_id": comp_id, "pin_name": pname}
                )

        # Restore original footprint orientation
        fp.SetOrientationDegrees(orig_angle_k)

        # Compute exact original KiCad body center and Engine center
        rot_ox, rot_oy = _kicad_rotate(anchor_offset_x_k, anchor_offset_y_k, orig_angle_k)
        cx_k = ax_k + rot_ox
        cy_k = ay_k + rot_oy

        x_e = cx_k - origin_x
        y_e = origin_y - cy_k
        angle_e = orig_angle_k

        is_fixed = _is_auto_fixed(comp_id, extra_fixed)

        comp_entry: Dict[str, Any] = {
            "id": comp_id,
            "width": round(width_mm, 6),
            "height": round(height_mm, 6),
            "fixed": is_fixed,
            "x": round(x_e, 6),
            "y": round(y_e, 6),
            "angle": round(angle_e, 4),
            "pins": pins_list,
        }
        components.append(comp_entry)

        meta_footprints[comp_id] = {
            "reference": raw_ref,
            "fpid": fpid,
            "fixed": is_fixed,
            "bbox_source": bbox_source,
            "width_mm": round(width_mm, 6),
            "height_mm": round(height_mm, 6),
            "anchor_offset_kicad_mm": [round(anchor_offset_x_k, 6), round(anchor_offset_y_k, 6)],
            "orig_anchor_kicad_mm": [round(ax_k, 6), round(ay_k, 6)],
            "orig_center_kicad_mm": [round(cx_k, 6), round(cy_k, 6)],
            "orig_angle_kicad_deg": round(orig_angle_k, 4),
            "orig_center_engine_mm": [round(x_e, 6), round(y_e, 6)],
            "pad_count": len(pads),
        }

    # Filter out single-pin nets and collect high-fanout warnings
    nets_list: List[Dict[str, Any]] = []
    high_fanout_warnings: List[Dict[str, Any]] = []
    filtered_single_pin_nets: List[str] = []

    for net_name in sorted(net_connections.keys()):
        conns = net_connections[net_name]
        if len(conns) < 2:
            filtered_single_pin_nets.append(net_name)
            continue
        if len(conns) > high_fanout_threshold:
            high_fanout_warnings.append(
                {
                    "net_id": net_name,
                    "pin_count": len(conns),
                    "threshold": high_fanout_threshold,
                    "kept": True,
                    "message": f"High-fanout net '{net_name}' has {len(conns)} pins (>{high_fanout_threshold}); kept by default (use --ignore-nets to exclude).",
                }
            )
        nets_list.append({"net_id": net_name, "connections": conns})

    movable_refs = [c["id"] for c in components if not c["fixed"]]
    groups_list = _auto_extract_groups(nets_list, movable_refs, max_group_size=7)

    connect_data: Dict[str, Any] = {
        "metadata": {
            "source_pcb": str(pcb_path),
            "board_id": pcb_path.parent.name,
            "V_count": len(components),
            "E_count": len(nets_list),
            "P_count": sum(len(n["connections"]) for n in nets_list),
            "fixed_count": sum(1 for c in components if c["fixed"]),
            "copper_layers": copper_layers,
        },
        "pcb_bounds": {
            "xmin": 0.0,
            "ymin": 0.0,
            "xmax": round(ec_width, 6),
            "ymax": round(ec_height, 6),
        },
        "components": components,
        "groups": groups_list,
        "nets": nets_list,
    }

    config_params = dict(DEFAULT_PARAMS_TEMPLATE)
    config_params["num_layers"] = copper_layers
    config_params["grid_res"] = grid_res
    config_params["via_penalty"] = 25.0
    config_params["independent_via_penalty"] = 25.0
    config_params["board_hpwl_weight"] = 5.0
    config_params["board_bounds"] = [0.0, 0.0, round(ec_width, 6), round(ec_height, 6)]
    config_params["board_oob_penalty"] = oob_penalty

    meta_data: Dict[str, Any] = {
        "source_pcb": str(pcb_path),
        "board_id": pcb_path.parent.name,
        "copper_layers": copper_layers,
        "edge_cuts_mm": {
            "xmin": round(ec_xmin, 6),
            "ymin": round(ec_ymin, 6),
            "xmax": round(ec_xmax, 6),
            "ymax": round(ec_ymax, 6),
            "width": round(ec_width, 6),
            "height": round(ec_height, 6),
        },
        "coordinate_mapping": {
            "origin_x": round(origin_x, 6),
            "origin_y": round(origin_y, 6),
            "kicad_y_axis": "down",
            "engine_y_axis": "up",
            "kicad_angle_convention": "CCW degrees in Y-down screen space: (dx',dy')=(dx*cos+dy*sin, -dx*sin+dy*cos)",
            "engine_angle_convention": "CCW degrees in Y-up plane: (dx',dy')=(dx*cos-dy*sin, dx*sin+dy*cos)",
            "forward": "x_eng = x_kicad - origin_x; y_eng = origin_y - y_kicad; angle_eng = angle_kicad % 360",
            "inverse": "x_kicad = x_eng + origin_x; y_kicad = origin_y - y_eng; angle_kicad = angle_eng % 360",
        },
        "high_fanout_warnings": high_fanout_warnings,
        "ignored_nets": sorted(ignore_nets),
        "filtered_single_pin_net_count": len(filtered_single_pin_nets),
        "skipped_footprints": skipped_footprints,
        "footprints": meta_footprints,
    }

    result_json_path.write_text(
        json.dumps(
            {"connect": connect_data, "config": config_params, "meta": meta_data},
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    del board
    return 0


def convert_kicad_to_json(
    input_pcb: Path,
    out_dir: Path,
    extra_fixed: Optional[List[str]] = None,
    ignore_nets: Optional[List[str]] = None,
    high_fanout_threshold: int = 25,
    grid_res: float = 1.0,
    oob_penalty: float = 2000.0,
) -> Tuple[Path, Path, Path]:
    if not input_pcb.is_file():
        raise FileNotFoundError(f"Input KiCad PCB not found: {input_pcb}")

    kicad_py = find_kicad_python()
    out_dir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="kicad_to_json_") as tmpdir:
        req_path = Path(tmpdir) / "req.json"
        res_path = Path(tmpdir) / "res.json"
        req_path.write_text(
            json.dumps(
                {
                    "pcb_path": str(input_pcb.resolve()),
                    "extra_fixed": extra_fixed or [],
                    "ignore_nets": ignore_nets or [],
                    "high_fanout_threshold": high_fanout_threshold,
                    "grid_res": grid_res,
                    "oob_penalty": oob_penalty,
                },
                indent=2,
            ),
            encoding="utf-8",
        )

        cmd = [
            str(kicad_py),
            "-W",
            "ignore",
            str(Path(__file__).resolve()),
            "--_kicad-worker",
            str(req_path),
            str(res_path),
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if proc.returncode != 0 or not res_path.is_file():
            raise RuntimeError(
                f"KiCad pcbnew worker failed (rc={proc.returncode}):\n{proc.stderr or proc.stdout}"
            )

        payload = json.loads(res_path.read_text(encoding="utf-8"))

    connect_path = out_dir / "connect.json"
    config_path = out_dir / "config.json"
    meta_path = out_dir / "meta.json"

    connect_path.write_text(json.dumps(payload["connect"], indent=2, ensure_ascii=False), encoding="utf-8")
    config_path.write_text(json.dumps(payload["config"], indent=2, ensure_ascii=False), encoding="utf-8")
    meta_path.write_text(json.dumps(payload["meta"], indent=2, ensure_ascii=False), encoding="utf-8")

    return connect_path, config_path, meta_path


def main() -> int:
    parser = argparse.ArgumentParser(description="Convert KiCad .kicad_pcb into pcb_engine JSON files.")
    parser.add_argument("--input", "-i", type=Path, help="Input .kicad_pcb file path.")
    parser.add_argument(
        "--out-dir",
        "-o",
        type=Path,
        default=None,
        help="Output directory for config.json, connect.json, meta.json (default: input parent dir).",
    )
    parser.add_argument(
        "--extra-fixed",
        type=str,
        default="",
        help="Comma-separated additional fixed component references (e.g. SW1,USB1).",
    )
    parser.add_argument(
        "--ignore-nets",
        type=str,
        default="",
        help="Comma-separated net names to exclude (e.g. GND,+3V3).",
    )
    parser.add_argument(
        "--high-fanout-threshold",
        type=int,
        default=25,
        help="Pin count threshold for logging high-fanout net warnings in meta.json (default: 25).",
    )
    parser.add_argument(
        "--grid-res",
        type=float,
        default=1.0,
        help="Default grid_res to write into config.json (default: 1.0).",
    )
    parser.add_argument(
        "--oob-penalty",
        type=float,
        default=2000.0,
        help="Soft out-of-bounds penalty weight written as board_oob_penalty in config.json (default: 2000.0).",
    )
    parser.add_argument(
        "--_kicad-worker",
        nargs=2,
        metavar=("REQ_JSON", "RES_JSON"),
        default=None,
        help=argparse.SUPPRESS,
    )
    args = parser.parse_args()

    if args._kicad_worker is not None:
        return _kicad_worker(Path(args._kicad_worker[0]), Path(args._kicad_worker[1]))

    if args.input is None:
        parser.error("--input is required.")

    out_dir = args.out_dir if args.out_dir is not None else args.input.parent
    extra_fixed = [x.strip() for x in args.extra_fixed.split(",") if x.strip()]
    ignore_nets = [x.strip() for x in args.ignore_nets.split(",") if x.strip()]

    connect_path, config_path, meta_path = convert_kicad_to_json(
        input_pcb=args.input,
        out_dir=out_dir,
        extra_fixed=extra_fixed,
        ignore_nets=ignore_nets,
        high_fanout_threshold=args.high_fanout_threshold,
        grid_res=args.grid_res,
        oob_penalty=args.oob_penalty,
    )

    connect = json.loads(connect_path.read_text(encoding="utf-8"))
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    ec = meta["edge_cuts_mm"]
    print(f"[OK] Converted: {args.input}")
    print(f"     Output   : {connect_path.name}, {config_path.name}, {meta_path.name} in {out_dir}")
    print(
        f"     Board    : {ec['width']:.2f} x {ec['height']:.2f} mm | {meta['copper_layers']}L | "
        f"comps={len(connect['components'])} (fixed={connect['metadata']['fixed_count']}) | "
        f"nets={len(connect['nets'])} | groups={len(connect['groups'])} | "
        f"skipped={len(meta['skipped_footprints'])}"
    )
    for w in meta["high_fanout_warnings"]:
        print(f"     [WARN]   {w['message']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
