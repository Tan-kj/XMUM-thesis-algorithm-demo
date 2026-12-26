#!/usr/bin/env python3
"""Write a pcb_engine placement layout JSON back into a KiCad (.kicad_pcb) file.

Clears all existing copper tracks, vias, and zone fills, and updates only movable
footprint positions and orientations (fixed footprints remain completely untouched).
All KiCad `pcbnew` calls run inside KiCad's bundled `python.exe` via subprocess.

Supported layout JSON schemas:
  1. Engine `best_individuals[i]` dict: {"comps": {"R1": {"x": ..., "y": ..., "angle": ...}}}
  2. Full engine output dict: {"best_individuals": [{"comps": ...}, ...]}
  3. `main_wrapper.py` individual JSON: {"footprints": [{"reference": ..., "position": {"x": ..., "y": ...}, "rotation_deg": ...}]}
  4. Original `connect.json` / `config.json` with components: {"components": [{"id": ..., "x": ..., "y": ..., "angle": ...}]}

Usage:
  python tools/json_to_kicad.py --pcb benchmarks/real/<id>/processed.kicad_pcb \\
      --meta benchmarks/real/tmp/<id>/meta.json \\
      --layout benchmarks/real/tmp/<id>/connect.json \\
      --output benchmarks/real/tmp/<id>/roundtrip.kicad_pcb
"""

from __future__ import annotations

import argparse
import json
import math
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

TOOLS_DIR = Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from check_env import find_kicad_bin  # noqa: E402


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


def extract_poses_from_layout(layout_data: Any, rank: int = 0) -> Dict[str, Dict[str, float]]:
    """Parse component poses {comp_id: {x, y, angle}} from supported layout JSON formats."""
    poses: Dict[str, Dict[str, float]] = {}

    # Format 0: list of best_individuals
    if isinstance(layout_data, list):
        if not layout_data:
            raise ValueError("Layout JSON list is empty.")
        if rank < 0 or rank >= len(layout_data):
            raise IndexError(f"Rank {rank} out of range for layout list of length {len(layout_data)}.")
        return extract_poses_from_layout(layout_data[rank], rank=0)

    if not isinstance(layout_data, dict):
        raise ValueError(f"Unsupported layout JSON root type: {type(layout_data).__name__}")

    # Format 1: full engine output containing best_individuals
    if "best_individuals" in layout_data and isinstance(layout_data["best_individuals"], list):
        return extract_poses_from_layout(layout_data["best_individuals"], rank=rank)

    # Format 2: single best_individual dict {"comps": {id: {x, y, angle}}}
    if "comps" in layout_data and isinstance(layout_data["comps"], dict):
        for comp_id, info in layout_data["comps"].items():
            poses[str(comp_id)] = {
                "x": float(info["x"]),
                "y": float(info["y"]),
                "angle": float(info.get("angle", 0.0)),
            }
        return poses

    # Format 3: main_wrapper.py saved best_XX.json {"footprints": [{"reference": ..., "position": {"x", "y"}, "rotation_deg": ...}]}
    if "footprints" in layout_data and isinstance(layout_data["footprints"], list):
        for fp in layout_data["footprints"]:
            ref = str(fp["reference"])
            pos = fp["position"]
            poses[ref] = {
                "x": float(pos["x"]),
                "y": float(pos["y"]),
                "angle": float(fp.get("rotation_deg", 0.0)),
            }
        return poses

    # Format 4: connect.json / original layout {"components": [{"id": ..., "x": ..., "y": ..., "angle": ...}]}
    if "components" in layout_data and isinstance(layout_data["components"], list):
        for comp in layout_data["components"]:
            if "x" not in comp or "y" not in comp:
                raise ValueError(f"Component '{comp.get('id')}' in layout JSON is missing 'x'/'y' coordinates.")
            cid = str(comp["id"])
            poses[cid] = {
                "x": float(comp["x"]),
                "y": float(comp["y"]),
                "angle": float(comp.get("angle", 0.0)),
            }
        return poses

    raise ValueError(
        "Unrecognized layout JSON schema. Expected one of: 'comps', 'best_individuals', 'footprints', or 'components'."
    )


def _kicad_worker(req_json_path: Path, summary_json_path: Path) -> int:
    """Worker executed inside KiCad's bundled python.exe."""
    import pcbnew  # type: ignore

    req = json.loads(req_json_path.read_text(encoding="utf-8"))
    pcb_path = Path(req["pcb_path"])
    output_pcb = Path(req["output_pcb"])
    meta = req["meta"]
    poses: Dict[str, Dict[str, float]] = req["poses"]

    origin_x = float(meta["coordinate_mapping"]["origin_x"])
    origin_y = float(meta["coordinate_mapping"]["origin_y"])
    meta_fps: Dict[str, Any] = meta["footprints"]

    board = pcbnew.LoadBoard(str(pcb_path))

    # 1. Clear all tracks and vias
    tracks = list(board.GetTracks())
    removed_tracks = len(tracks)
    for tr in tracks:
        board.Remove(tr)

    # 2. Clear all zone fills (keep zone outlines)
    zones = list(board.Zones())
    unfilled_zones = 0
    for zone in zones:
        if hasattr(zone, "UnFill"):
            zone.UnFill()
            unfilled_zones += 1

    # 3. Update movable footprint positions and orientations; keep fixed footprints untouched
    seen_refs: Dict[str, int] = {}
    updated_count = 0
    kept_fixed_count = 0
    untouched_other_count = 0

    all_fps = sorted(
        list(board.GetFootprints()),
        key=lambda f: (f.GetReference(), pcbnew.ToMM(f.GetPosition().x), pcbnew.ToMM(f.GetPosition().y)),
    )

    # Track skipped references so duplicate-ref counting matches kicad_to_json.py
    skipped_set = {
        (s["reference"], s["fpid"], s["pad_count"]) for s in meta.get("skipped_footprints", [])
    }

    for fp in all_fps:
        raw_ref = fp.GetReference().strip() or "UNNAMED"
        fpid = fp.GetFPIDAsString() if hasattr(fp, "GetFPIDAsString") else ""
        pad_count = len(list(fp.Pads()))
        if (raw_ref, fpid, pad_count) in skipped_set and raw_ref not in meta_fps:
            untouched_other_count += 1
            continue

        occ = seen_refs.get(raw_ref, 0) + 1
        seen_refs[raw_ref] = occ
        comp_id = raw_ref if occ == 1 else f"{raw_ref}__{occ}"

        if comp_id not in meta_fps:
            untouched_other_count += 1
            continue

        fp_meta = meta_fps[comp_id]
        if fp_meta.get("fixed", False):
            kept_fixed_count += 1
            continue

        if comp_id not in poses:
            untouched_other_count += 1
            continue

        pose = poses[comp_id]
        x_e = float(pose["x"])
        y_e = float(pose["y"])
        angle_e = _normalize_angle(float(pose.get("angle", 0.0)))

        # Inverse coordinate mapping: Engine (Y-up) -> KiCad (Y-down)
        cx_k = x_e + origin_x
        cy_k = origin_y - y_e
        theta_k = angle_e

        # Recover KiCad footprint anchor from body center and 0-deg anchor offset
        ox, oy = fp_meta["anchor_offset_kicad_mm"]
        rot_ox, rot_oy = _kicad_rotate(float(ox), float(oy), theta_k)
        ax_k = cx_k - rot_ox
        ay_k = cy_k - rot_oy

        fp.SetOrientationDegrees(theta_k)
        fp.SetPosition(pcbnew.VECTOR2I(pcbnew.FromMM(ax_k), pcbnew.FromMM(ay_k)))
        updated_count += 1

    output_pcb.parent.mkdir(parents=True, exist_ok=True)
    pcbnew.SaveBoard(str(output_pcb), board)

    summary = {
        "output_pcb": str(output_pcb),
        "removed_tracks_and_vias": removed_tracks,
        "unfilled_zones": unfilled_zones,
        "updated_movable_footprints": updated_count,
        "kept_fixed_footprints": kept_fixed_count,
        "untouched_other_footprints": untouched_other_count,
    }
    summary_json_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    del board
    return 0


def _copy_optional_companion_files(src_pcb: Path, dst_pcb: Path) -> list[str]:
    """Copy .kicad_pro and .kicad_dru from source directory if present (silent if absent)."""
    copied: list[str] = []
    src_dir = src_pcb.parent
    dst_dir = dst_pcb.parent
    for ext in (".kicad_pro", ".kicad_dru"):
        exact = src_dir / f"{src_pcb.stem}{ext}"
        if exact.is_file():
            dst_file = dst_dir / f"{dst_pcb.stem}{ext}"
            shutil.copy2(exact, dst_file)
            copied.append(dst_file.name)
        else:
            matches = sorted(src_dir.glob(f"*{ext}"))
            for m in matches:
                dst_file = dst_dir / (f"{dst_pcb.stem}{ext}" if len(matches) == 1 else m.name)
                shutil.copy2(m, dst_file)
                copied.append(dst_file.name)
    return copied


def write_layout_to_kicad(
    pcb_path: Path,
    meta_path: Path,
    layout_path: Path,
    output_pcb: Path,
    rank: int = 0,
) -> Dict[str, Any]:
    if not pcb_path.is_file():
        raise FileNotFoundError(f"Original KiCad PCB not found: {pcb_path}")
    if not meta_path.is_file():
        raise FileNotFoundError(f"Meta JSON not found: {meta_path}")
    if not layout_path.is_file():
        raise FileNotFoundError(f"Layout JSON not found: {layout_path}")

    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    layout_data = json.loads(layout_path.read_text(encoding="utf-8"))
    poses = extract_poses_from_layout(layout_data, rank=rank)

    kicad_py = find_kicad_python()
    output_pcb.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="json_to_kicad_") as tmpdir:
        req_path = Path(tmpdir) / "req.json"
        sum_path = Path(tmpdir) / "summary.json"
        req_path.write_text(
            json.dumps(
                {
                    "pcb_path": str(pcb_path.resolve()),
                    "output_pcb": str(output_pcb.resolve()),
                    "meta": meta,
                    "poses": poses,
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
            str(sum_path),
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if proc.returncode != 0 or not sum_path.is_file():
            raise RuntimeError(
                f"KiCad pcbnew worker failed (rc={proc.returncode}):\n{proc.stderr or proc.stdout}"
            )

        summary = json.loads(sum_path.read_text(encoding="utf-8"))

    copied = _copy_optional_companion_files(pcb_path, output_pcb)
    summary["copied_companion_files"] = copied
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description="Write pcb_engine placement JSON back to KiCad .kicad_pcb.")
    parser.add_argument("--pcb", type=Path, help="Original processed.kicad_pcb file path.")
    parser.add_argument("--meta", type=Path, help="meta.json generated by kicad_to_json.py.")
    parser.add_argument("--layout", type=Path, help="Layout JSON (best_individuals, best_00.json, or connect.json).")
    parser.add_argument("--output", "-o", type=Path, help="Output .kicad_pcb file path.")
    parser.add_argument(
        "--rank",
        type=int,
        default=0,
        help="Individual index when layout JSON contains a list/best_individuals (default: 0).",
    )
    parser.add_argument(
        "--_kicad-worker",
        nargs=2,
        metavar=("REQ_JSON", "SUMMARY_JSON"),
        default=None,
        help=argparse.SUPPRESS,
    )
    args = parser.parse_args()

    if args._kicad_worker is not None:
        return _kicad_worker(Path(args._kicad_worker[0]), Path(args._kicad_worker[1]))

    if not (args.pcb and args.meta and args.layout and args.output):
        parser.error("--pcb, --meta, --layout, and --output are all required.")

    summary = write_layout_to_kicad(
        pcb_path=args.pcb,
        meta_path=args.meta,
        layout_path=args.layout,
        output_pcb=args.output,
        rank=args.rank,
    )
    print(f"[OK] Wrote KiCad PCB: {summary['output_pcb']}")
    print(
        f"     Tracks/vias removed={summary['removed_tracks_and_vias']} | "
        f"zones unfilled={summary['unfilled_zones']} | "
        f"updated movable={summary['updated_movable_footprints']} | "
        f"kept fixed={summary['kept_fixed_footprints']} | "
        f"other untouched={summary['untouched_other_footprints']}"
    )
    if summary["copied_companion_files"]:
        print(f"     Copied companion files: {', '.join(summary['copied_companion_files'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
