#!/usr/bin/env python3
"""Select and stage real PCB benchmark candidates from PCBench (+ optional PCBWorld D3 split).

Usage:
  # Scan PCBench and generate benchmarks/real/candidates.csv
  python tools/select_benchmarks.py --pcbench-dir D:\\Data_File\\pcb-datasets\\PCBench --d3-json D:\\Data_File\\pcb-datasets\\d3.json

  # Copy manually confirmed board IDs into benchmarks/real/<board_id>/
  python tools/select_benchmarks.py --pcbench-dir D:\\Data_File\\pcb-datasets\\PCBench --copy-ids id1,id2,id3
"""

from __future__ import annotations

import argparse
import csv
import gc
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PCB_OUT_DIR = REPO_ROOT / "benchmarks" / "real"
DEFAULT_CSV_PATH = DEFAULT_PCB_OUT_DIR / "candidates.csv"

BGA_PATTERN = re.compile(r"(?:^|[^a-z0-9])(?:[a-z]{0,3}bga|wlcsp)(?:[^a-z0-9]|$)", re.IGNORECASE)
BGA_PAD_PATTERN = re.compile(r"^([A-Z]{1,2})(\d{1,2})$")
FOOTPRINT_LAYER_RE = re.compile(r'\((?:module|footprint)\s+(?:[^\n(]*)\(\s*layer\s+"?([^"\)\s]+)"?', re.S)


def _version_key(name: str) -> Tuple[int, ...]:
    nums = [int(x) for x in re.findall(r"\d+", name)]
    return tuple(nums) if nums else (0,)


def find_kicad_python() -> Optional[Path]:
    """Locate KiCad's bundled python.exe (same priority as tools/check_env.py)."""
    env_bin = os.environ.get("KICAD_BIN", "").strip()
    if env_bin:
        p = Path(env_bin)
        for name in ("python.exe", "python"):
            if (p / name).is_file():
                return p / name

    base = Path(r"C:\Program Files\KiCad")
    if base.is_dir():
        candidates: List[Tuple[Tuple[int, ...], Path]] = []
        for child in base.iterdir():
            bin_dir = child / "bin"
            if child.is_dir() and bin_dir.is_dir():
                candidates.append((_version_key(child.name), bin_dir))
        candidates.sort(key=lambda item: item[0], reverse=True)
        for _, bin_dir in candidates:
            for name in ("python.exe", "python"):
                if (bin_dir / name).is_file():
                    return bin_dir / name
    return None


def load_d3_mapping(d3_json_path: Optional[Path]) -> Dict[str, str]:
    """Build a mapping from PCBench board_id -> D3 split label.

    Inspects the actual JSON structure dynamically:
    - Supports nested `{tier: {"train": [...], "test": [...]}}` (e.g. easy/medium/hard or d3a/d3b/d3c)
    - Supports flat `{tier: [...]}`
    - Strips leading numeric prefix `NNNN_` (e.g. `0003_kitspace_grove_adaptor` -> `kitspace_grove_adaptor`)
    """
    if d3_json_path is None or not d3_json_path.is_file():
        return {}

    data = json.loads(d3_json_path.read_text(encoding="utf-8"))
    board_tags: Dict[str, List[str]] = {}
    skip_keys = {"board_filename", "_test_overrides", "dataset_dirs"}

    def _add(raw_name: str, tag: str) -> None:
        stripped = re.sub(r"^\d+_", "", raw_name)
        for key in (raw_name, stripped):
            tags = board_tags.setdefault(key, [])
            if tag not in tags:
                tags.append(tag)

    for tier_key, tier_val in data.items():
        if tier_key in skip_keys or tier_key.startswith("_"):
            continue
        if isinstance(tier_val, dict):
            # Track train vs test so test takes precedence if present in both
            train_set = set(tier_val.get("train", [])) if isinstance(tier_val.get("train"), list) else set()
            test_set = set(tier_val.get("test", [])) if isinstance(tier_val.get("test"), list) else set()
            for entry in sorted(train_set | test_set):
                if entry in test_set and entry in train_set:
                    tag = f"{tier_key}/test"
                elif entry in test_set:
                    tag = f"{tier_key}/test"
                else:
                    tag = f"{tier_key}/train"
                _add(entry, tag)
            # Any other list-valued sub-split keys
            for sub_key, sub_val in tier_val.items():
                if sub_key in ("train", "test") or not isinstance(sub_val, list):
                    continue
                for entry in sub_val:
                    if isinstance(entry, str):
                        _add(entry, f"{tier_key}/{sub_key}")
        elif isinstance(tier_val, list):
            for entry in tier_val:
                if isinstance(entry, str):
                    _add(entry, str(tier_key))

    return {k: ";".join(v) for k, v in board_tags.items()}


def _classify_outline_pcbnew(board: Any, pcbnew: Any) -> Tuple[str, float, float]:
    """Inspect Edge.Cuts drawings and return (outline_type, width_mm, height_mm)."""
    bbox = board.GetBoardEdgesBoundingBox()
    width_mm = pcbnew.ToMM(bbox.GetWidth())
    height_mm = pcbnew.ToMM(bbox.GetHeight())

    edge_drawings = [d for d in board.GetDrawings() if d.GetLayerName() == "Edge.Cuts"]
    if not edge_drawings or width_mm <= 0.0 or height_mm <= 0.0:
        return "none", max(0.0, width_mm), max(0.0, height_mm)

    shapes: List[str] = []
    line_items = []
    arc_items = []
    other_items = []
    for d in edge_drawings:
        shape_str = d.GetShapeStr() if hasattr(d, "GetShapeStr") else type(d).__name__
        shapes.append(shape_str)
        low = shape_str.lower()
        if "rect" in low:
            other_items.append("rect")
        elif "line" in low or "segment" in low:
            line_items.append(d)
        elif "arc" in low:
            arc_items.append(d)
        else:
            other_items.append(low)

    # Single rectangle primitive
    if len(edge_drawings) == 1 and other_items == ["rect"]:
        return "rect", width_mm, height_mm

    # Check if line items are strictly axis-aligned (2 horizontal + 2 vertical)
    def _is_axis_aligned_four(lines: List[Any]) -> bool:
        if len(lines) != 4:
            return False
        horiz = 0
        vert = 0
        tol_mm = 0.05
        for seg in lines:
            p1 = seg.GetStart()
            p2 = seg.GetEnd()
            dx = abs(pcbnew.ToMM(p1.x - p2.x))
            dy = abs(pcbnew.ToMM(p1.y - p2.y))
            if dy <= tol_mm and dx > tol_mm:
                horiz += 1
            elif dx <= tol_mm and dy > tol_mm:
                vert += 1
            else:
                return False
        return horiz == 2 and vert == 2

    if not other_items and not arc_items and _is_axis_aligned_four(line_items):
        return "rect", width_mm, height_mm

    if not other_items and len(arc_items) <= 4 and _is_axis_aligned_four(line_items):
        return "rounded_rect", width_mm, height_mm

    return "complex", width_mm, height_mm


def _is_bga_footprint(fp: Any) -> bool:
    """Detect BGA/WLCSP footprints by name/metadata or pad-grid naming heuristic."""
    texts = [
        str(fp.GetFPIDAsString()) if hasattr(fp, "GetFPIDAsString") else "",
        str(fp.GetDescription()) if hasattr(fp, "GetDescription") else "",
        str(fp.GetKeywords()) if hasattr(fp, "GetKeywords") else "",
        str(fp.GetValue()) if hasattr(fp, "GetValue") else "",
    ]
    combined = " ".join(texts)
    if BGA_PATTERN.search(combined):
        return True

    # Secondary check: grid-named pads like A1..D4 with >= 16 pads
    pads = list(fp.Pads())
    if len(pads) >= 16:
        rows = set()
        cols = set()
        grid_like = 0
        for pad in pads:
            name = pad.GetName().strip().upper()
            m = BGA_PAD_PATTERN.match(name)
            if m:
                rows.add(m.group(1))
                cols.add(int(m.group(2)))
                grid_like += 1
        if grid_like >= 16 and grid_like >= 0.8 * len(pads) and len(rows) >= 4 and len(cols) >= 4:
            return True

    return False


def _run_kicad_scan_worker(manifest_path: Path, out_json_path: Path) -> int:
    """Worker entrypoint executed under KiCad's bundled python.exe."""
    import pcbnew  # type: ignore

    manifest: List[Dict[str, str]] = json.loads(manifest_path.read_text(encoding="utf-8"))
    results: List[Dict[str, Any]] = []

    for idx, item in enumerate(manifest):
        board_id = item["board_id"]
        pcb_path = item["pcb_path"]
        rec: Dict[str, Any] = {"board_id": board_id, "ok": False}
        board = None
        try:
            board = pcbnew.LoadBoard(pcb_path)
            copper_layers = int(board.GetCopperLayerCount())
            fps = list(board.GetFootprints())
            comp_count = len(fps)

            layers_used = {fp.GetLayerName() for fp in fps}
            all_front = (comp_count > 0) and (layers_used == {"F.Cu"})

            has_bga = any(_is_bga_footprint(fp) for fp in fps)
            pad_count = sum(len(fp.Pads()) for fp in fps)

            nets_map = board.GetNetsByNetcode()
            net_count = sum(1 for code in nets_map.keys() if code != 0)

            outline_type, width_mm, height_mm = _classify_outline_pcbnew(board, pcbnew)

            rec.update(
                {
                    "ok": True,
                    "copper_layers": copper_layers,
                    "comp_count": comp_count,
                    "pad_count": pad_count,
                    "net_count": net_count,
                    "all_front": all_front,
                    "fp_layers": sorted(layers_used),
                    "has_bga": has_bga,
                    "outline_type": outline_type,
                    "width_mm": round(width_mm, 2),
                    "height_mm": round(height_mm, 2),
                }
            )
        except Exception as exc:  # noqa: BLE001
            rec["error"] = f"{type(exc).__name__}: {exc}"
        finally:
            if board is not None:
                del board
            if (idx + 1) % 10 == 0:
                gc.collect()

        results.append(rec)

    out_json_path.write_text(json.dumps(results, indent=2), encoding="utf-8")
    return 0


def _prefilter_kicad_pcb_text(pcb_file: Path) -> Tuple[bool, str]:
    """Fast pure-Python S-expression pre-filter to skip boards outside 15..100 comps or not F.Cu-only."""
    try:
        txt = pcb_file.read_text(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        return True, "read_error_fallback"

    layers = FOOTPRINT_LAYER_RE.findall(txt)
    if not layers:
        # Unrecognized formatting; let pcbnew verify
        return True, "unknown_format_fallback"
    if not (15 <= len(layers) <= 100):
        return False, "comp_range"
    if set(layers) != {"F.Cu"}:
        return False, "not_single_sided"
    return True, "pass"


def _run_kicad_batch(
    kicad_py: Path,
    batch: List[Dict[str, str]],
    timeout_s: int = 60,
) -> List[Dict[str, Any]]:
    """Run KiCad pcbnew scan on a batch; on failure/timeout fall back to per-board calls."""
    with tempfile.TemporaryDirectory(prefix="pcbench_scan_") as tmpdir:
        manifest_path = Path(tmpdir) / "manifest.json"
        out_json_path = Path(tmpdir) / "scan_results.json"
        manifest_path.write_text(json.dumps(batch), encoding="utf-8")
        cmd = [
            str(kicad_py),
            "-W",
            "ignore",
            str(Path(__file__).resolve()),
            "--_kicad-scan-worker",
            str(manifest_path),
            str(out_json_path),
        ]
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=timeout_s,
                encoding="utf-8",
                errors="replace",
            )
            if proc.returncode == 0 and out_json_path.is_file():
                return json.loads(out_json_path.read_text(encoding="utf-8"))
        except subprocess.TimeoutExpired:
            pass

    if len(batch) == 1:
        return [{"board_id": batch[0]["board_id"], "ok": False, "error": f"KiCad worker failed/timed out ({timeout_s}s)"}]

    # Isolate any problematic board by running individually
    results: List[Dict[str, Any]] = []
    for item in batch:
        results.extend(_run_kicad_batch(kicad_py, [item], timeout_s=15))
    return results


def _tier_for_comp_count(comp_count: int) -> Optional[str]:
    if 15 <= comp_count <= 30:
        return "Small"
    if 31 <= comp_count <= 60:
        return "Medium"
    if 61 <= comp_count <= 100:
        return "Large"
    return None


def _build_reason(row: Dict[str, Any]) -> str:
    reasons: List[str] = []
    if row["outline_type"] == "rect":
        reasons.append("矩形板框")
    elif row["outline_type"] == "rounded_rect":
        reasons.append("圆角矩形板框")
    else:
        reasons.append(f"非矩形板框({row['outline_type']})")

    d3_split = row["d3_split"]
    if d3_split != "unmatched":
        if "/test" in d3_split:
            reasons.append(f"D3测试集({d3_split})")
        else:
            reasons.append(f"D3训练集({d3_split})")

    if row["has_visual_png"]:
        reasons.append("含visual.png")

    reasons.append(f"{row['layers']}层单面F.Cu")
    return "; ".join(reasons)


def scan_and_export(pcbench_dir: Path, d3_json: Optional[Path], output_csv: Path) -> int:
    pcbs_dir = pcbench_dir / "PCBs"
    if not pcbs_dir.is_dir():
        print(f"[ERROR] PCBs directory not found: {pcbs_dir}", file=sys.stderr)
        return 1

    # 1. Read master_metadata.json (actual fields)
    master_meta_path = pcbs_dir / "master_metadata.json"
    master_meta: Dict[str, Any] = {}
    if master_meta_path.is_file():
        raw_mm = json.loads(master_meta_path.read_text(encoding="utf-8"))
        master_meta = {k: v for k, v in raw_mm.items() if k != "Global Info" and isinstance(v, dict)}
        print(f"[INFO] Loaded master_metadata.json ({len(master_meta)} entries).")
    else:
        print(f"[WARN] master_metadata.json not found at {master_meta_path}; relying on per-board metadata.json.")

    # 2. Load D3 mapping if provided
    d3_map = load_d3_mapping(d3_json)
    if d3_json is not None:
        print(f"[INFO] Loaded d3.json ({len(d3_map)} lookup keys from {d3_json}).")

    # 3. Collect board directories and pre-filter by metadata layers + fast S-expression check
    board_dirs = sorted([d for d in pcbs_dir.iterdir() if d.is_dir()], key=lambda p: p.name)
    manifest: List[Dict[str, str]] = []
    board_extra: Dict[str, Dict[str, Any]] = {}
    skipped_layer_meta = 0
    skipped_no_pcb = 0
    skipped_pre_comp = 0
    skipped_pre_side = 0

    for bdir in board_dirs:
        board_id = bdir.name
        meta: Dict[str, Any] = {}
        if board_id in master_meta:
            meta.update(master_meta[board_id])
        local_meta_path = bdir / "metadata.json"
        if local_meta_path.is_file():
            try:
                local_meta = json.loads(local_meta_path.read_text(encoding="utf-8"))
                if isinstance(local_meta, dict):
                    meta.update(local_meta)
            except Exception:  # noqa: BLE001
                pass

        meta_layers = meta.get("layers")
        if isinstance(meta_layers, int) and meta_layers not in (2, 4):
            skipped_layer_meta += 1
            continue

        pcb_file = bdir / "processed.kicad_pcb"
        if not pcb_file.is_file():
            skipped_no_pcb += 1
            continue

        keep, reason = _prefilter_kicad_pcb_text(pcb_file)
        if not keep:
            if reason == "comp_range":
                skipped_pre_comp += 1
            elif reason == "not_single_sided":
                skipped_pre_side += 1
            continue

        manifest.append({"board_id": board_id, "pcb_path": str(pcb_file)})
        board_extra[board_id] = {
            "has_visual_png": (bdir / "visual.png").is_file(),
            "d3_split": d3_map.get(board_id, "unmatched"),
            "meta_layers": meta_layers,
        }

    print(
        f"[INFO] Total board dirs: {len(board_dirs)} | "
        f"Pre-filtered out -> layers: {skipped_layer_meta}, no pcb: {skipped_no_pcb}, "
        f"comp range: {skipped_pre_comp}, not F.Cu-only: {skipped_pre_side} | "
        f"Verifying with KiCad pcbnew: {len(manifest)} boards..."
    )

    # 4. Run batched KiCad python workers to verify all pre-filtered boards via pcbnew
    kicad_py = find_kicad_python()
    if kicad_py is None:
        print("[ERROR] Could not locate KiCad bundled python.exe (set KICAD_BIN or install KiCad).", file=sys.stderr)
        return 1

    scan_results: List[Dict[str, Any]] = []
    batch_size = 25
    for start in range(0, len(manifest), batch_size):
        batch = manifest[start : start + batch_size]
        scan_results.extend(_run_kicad_batch(kicad_py, batch, timeout_s=60))

    # 5. Apply strict filtering criteria
    stats = {
        "load_errors": 0,
        "fail_layers": 0,
        "fail_single_sided": 0,
        "fail_comp_range": 0,
        "fail_bga": 0,
        "passed": 0,
    }
    candidates: List[Dict[str, Any]] = []

    for rec in scan_results:
        if not rec.get("ok"):
            stats["load_errors"] += 1
            continue
        layers = rec["copper_layers"]
        if layers not in (2, 4):
            stats["fail_layers"] += 1
            continue
        if not rec["all_front"]:
            stats["fail_single_sided"] += 1
            continue
        tier = _tier_for_comp_count(rec["comp_count"])
        if tier is None:
            stats["fail_comp_range"] += 1
            continue
        if rec["has_bga"]:
            stats["fail_bga"] += 1
            continue

        stats["passed"] += 1
        board_id = rec["board_id"]
        extra = board_extra[board_id]
        w = rec["width_mm"]
        h = rec["height_mm"]
        row = {
            "tier": tier,
            "board_id": board_id,
            "d3_split": extra["d3_split"],
            "layers": layers,
            "comp_count": rec["comp_count"],
            "pad_count": rec["pad_count"],
            "net_count": rec["net_count"],
            "board_size_mm": f"{w:.2f}x{h:.2f}" if (w > 0 and h > 0) else "unknown",
            "outline_type": rec["outline_type"],
            "has_visual_png": extra["has_visual_png"],
            "_w": w,
            "_h": h,
        }
        row["recommend_reason"] = _build_reason(row)
        candidates.append(row)

    # 6. Sort by tier -> outline preference -> D3 split preference -> visual.png -> aspect/size -> comp_count
    tier_rank = {"Small": 0, "Medium": 1, "Large": 2}
    outline_rank = {"rect": 0, "rounded_rect": 1, "complex": 2, "none": 3}

    def _d3_rank(split: str) -> int:
        if split == "unmatched":
            return 2
        if "/test" in split:
            return 0
        return 1

    def _aspect_penalty(w: float, h: float) -> int:
        if w <= 0 or h <= 0:
            return 2
        ratio = max(w, h) / min(w, h)
        return 0 if ratio <= 3.0 else 1

    candidates.sort(
        key=lambda r: (
            tier_rank[r["tier"]],
            outline_rank.get(r["outline_type"], 3),
            _d3_rank(r["d3_split"]),
            0 if r["has_visual_png"] else 1,
            _aspect_penalty(r["_w"], r["_h"]),
            r["comp_count"],
            r["board_id"],
        )
    )

    # 7. Write CSV
    output_csv.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = [
        "tier",
        "board_id",
        "d3_split",
        "layers",
        "comp_count",
        "pad_count",
        "net_count",
        "board_size_mm",
        "outline_type",
        "has_visual_png",
        "recommend_reason",
    ]
    with output_csv.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for r in candidates:
            writer.writerow({k: r[k] for k in fieldnames})

    # 8. Print summary
    tier_counts = {t: sum(1 for r in candidates if r["tier"] == t) for t in ("Small", "Medium", "Large")}
    rect_counts = {
        t: sum(1 for r in candidates if r["tier"] == t and r["outline_type"] == "rect")
        for t in ("Small", "Medium", "Large")
    }
    print("\n=== Scan Summary ===")
    print(f"Scanned boards      : {len(scan_results)}")
    print(f"Load errors         : {stats['load_errors']}")
    print(f"Filtered (layers)   : {stats['fail_layers']}")
    print(f"Filtered (not F.Cu) : {stats['fail_single_sided']}")
    print(f"Filtered (comp #)   : {stats['fail_comp_range']}")
    print(f"Filtered (BGA)      : {stats['fail_bga']}")
    print(f"Total candidates    : {stats['passed']}")
    for t in ("Small", "Medium", "Large"):
        print(f"  - {t:6s}: {tier_counts[t]:3d} total ({rect_counts[t]:3d} strict rect)")
    print(f"Saved candidates CSV: {output_csv}")

    print("\n=== Top 5 Recommendations per Tier ===")
    for t in ("Small", "Medium", "Large"):
        top = [r for r in candidates if r["tier"] == t][:5]
        print(f"[{t}]")
        for r in top:
            print(
                f"  {r['board_id']} | d3={r['d3_split']} | {r['layers']}L | "
                f"comp={r['comp_count']} pad={r['pad_count']} net={r['net_count']} | "
                f"{r['board_size_mm']} mm | {r['recommend_reason']}"
            )
    return 0


def copy_selected_boards(pcbench_dir: Path, copy_ids_str: str, dest_root: Path) -> int:
    pcbs_dir = pcbench_dir / "PCBs"
    if not pcbs_dir.is_dir():
        print(f"[ERROR] PCBs directory not found: {pcbs_dir}", file=sys.stderr)
        return 1

    ids = [x.strip() for x in copy_ids_str.split(",") if x.strip()]
    if not ids:
        print("[ERROR] --copy-ids is empty.", file=sys.stderr)
        return 1

    files_to_copy = [
        "processed.kicad_pcb",
        "raw.kicad_pcb",
        "metadata.json",
        "visual.png",
        "final.json",
    ]

    ok_all = True
    for board_id in ids:
        src_dir = pcbs_dir / board_id
        if not src_dir.is_dir():
            print(f"[FAIL] Board directory not found in PCBench: {src_dir}", file=sys.stderr)
            ok_all = False
            continue

        dst_dir = dest_root / board_id
        dst_dir.mkdir(parents=True, exist_ok=True)
        copied: List[str] = []
        missing: List[str] = []
        for fname in files_to_copy:
            src_file = src_dir / fname
            if src_file.is_file():
                shutil.copy2(src_file, dst_dir / fname)
                copied.append(fname)
            else:
                missing.append(fname)

        print(f"[OK]   {board_id} -> {dst_dir}")
        print(f"       copied : {', '.join(copied) if copied else '(none)'}")
        if missing:
            print(f"       absent : {', '.join(missing)}")

    return 0 if ok_all else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="Filter PCBench boards and stage selected real PCB benchmarks.")
    parser.add_argument(
        "--pcbench-dir",
        type=Path,
        default=Path(r"D:\Data_File\pcb-datasets\PCBench"),
        help="Path to PCBench root directory (containing PCBs/).",
    )
    parser.add_argument(
        "--d3-json",
        type=Path,
        default=None,
        help="Optional path to PCBWorld d3.json for split matching.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_CSV_PATH,
        help="Output CSV path for candidate boards (default: benchmarks/real/candidates.csv).",
    )
    parser.add_argument(
        "--copy-ids",
        type=str,
        default=None,
        help="Comma-separated board IDs to copy into benchmarks/real/<board_id>/.",
    )
    parser.add_argument(
        "--_kicad-scan-worker",
        nargs=2,
        metavar=("MANIFEST_JSON", "OUT_JSON"),
        default=None,
        help=argparse.SUPPRESS,
    )
    args = parser.parse_args()

    if args._kicad_scan_worker is not None:
        return _run_kicad_scan_worker(Path(args._kicad_scan_worker[0]), Path(args._kicad_scan_worker[1]))

    if args.copy_ids:
        return copy_selected_boards(args.pcbench_dir, args.copy_ids, DEFAULT_PCB_OUT_DIR)

    return scan_and_export(args.pcbench_dir, args.d3_json, args.output)


if __name__ == "__main__":
    sys.exit(main())
