#!/usr/bin/env python3
"""Phase 7.1 full benchmark audit for real KiCad PCBs under `benchmarks/real/`.

Scans all board directories under `benchmarks/real/*/` containing `processed.kicad_pcb`
(skipping `tmp/`), converts each board via `tools/kicad_to_json.py`, and evaluates:
  1. `Human-Orig` (`tools/eval_kicad_external.py --skip-routing`)
  2. `Human-FR`   (strip tracks via `tools/json_to_kicad.py`, then route with FreeRouting
                   1.7.0 `-mt 0` and evaluate via `tools/eval_kicad_external.py`)

All intermediate files are placed in `benchmarks/real/tmp/audit_7_1/<board_id>/`
so `benchmarks/real/<board_id>/` is never modified.

Outputs:
  - `benchmarks/real/audit_summary.md`
  - `benchmarks/real/board_manifest.json`

Usage:
  python tools/audit_benchmarks.py
  python tools/audit_benchmarks.py --resume --max-passes 50 --timeout 300
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

TOOLS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TOOLS_DIR.parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from eval_kicad_external import evaluate_kicad_board, resolve_freerouting_jar  # noqa: E402
from json_to_kicad import write_layout_to_kicad  # noqa: E402
from kicad_to_json import convert_kicad_to_json  # noqa: E402


DEFAULT_REAL_DIR = REPO_ROOT / "benchmarks" / "real"
DEFAULT_WORK_DIR = DEFAULT_REAL_DIR / "tmp" / "audit_7_1"
DEFAULT_SUMMARY_MD = DEFAULT_REAL_DIR / "audit_summary.md"
DEFAULT_MANIFEST_JSON = DEFAULT_REAL_DIR / "board_manifest.json"
DEFAULT_CANDIDATES_CSV = DEFAULT_REAL_DIR / "candidates.csv"
DEFAULT_FR_JAR = REPO_ROOT / "tools" / "bin" / "freerouting-1.7.0.jar"

TIER_ORDER = {"Small": 0, "Medium": 1, "Large": 2}

REQUIRED_OK_METRICS_KEYS = (
    "status",
    "completion_rate",
    "unconnected_items",
    "total_ratsnest_edges",
    "total_wire_length_mm",
    "via_count",
    "drc_errors",
    "routing_drc_errors",
    "oob_components",
    "timings_sec",
)


def _discover_boards(real_dir: Path) -> List[Path]:
    """Return sorted list of board directories containing processed.kicad_pcb (skipping tmp/)."""
    boards: List[Path] = []
    if not real_dir.is_dir():
        return boards
    for child in sorted(real_dir.iterdir(), key=lambda p: p.name.lower()):
        if not child.is_dir():
            continue
        if child.name.lower() == "tmp":
            continue
        if (child / "processed.kicad_pcb").is_file():
            boards.append(child)
    return boards


def _load_candidate_tiers(csv_path: Path) -> Dict[str, str]:
    tiers: Dict[str, str] = {}
    if not csv_path.is_file():
        return tiers
    with csv_path.open("r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            bid = (row.get("board_id") or "").strip()
            tier = (row.get("tier") or "").strip()
            if bid and tier in TIER_ORDER:
                tiers[bid] = tier
    return tiers


def _infer_tier(board_id: str, raw_fp_count: int, candidate_tiers: Dict[str, str]) -> str:
    if board_id in candidate_tiers:
        return candidate_tiers[board_id]
    if raw_fp_count <= 30:
        return "Small"
    if raw_fp_count <= 60:
        return "Medium"
    return "Large"


def _unquote_sexp_token(tok: str) -> str:
    t = tok.strip()
    if len(t) >= 2 and t[0] == '"' and t[-1] == '"':
        return t[1:-1].replace('\\"', '"').replace("\\\\", "\\")
    return t


def _extract_footprint_values_from_pcb(pcb_path: Path) -> Dict[str, str]:
    """Lightweight pure-Python parser to extract Reference -> Value from a .kicad_pcb file.

    Supports both KiCad 4/5 `(module ... (fp_text reference X) (fp_text value Y))`
    and KiCad 6+ `(footprint ... (property "Reference" "X") (property "Value" "Y"))`.
    """
    text = pcb_path.read_text(encoding="utf-8", errors="replace")
    ref_to_val: Dict[str, str] = {}

    # Split roughly on top-level footprint/module openings
    block_starts = [m.start() for m in re.finditer(r"(?m)^\s*\((?:module|footprint)\s+", text)]
    if not block_starts:
        return ref_to_val

    ref_pat_v4 = re.compile(r'\(fp_text\s+reference\s+("(?:[^"\\]|\\.)*"|[^\s()]+)')
    val_pat_v4 = re.compile(r'\(fp_text\s+value\s+("(?:[^"\\]|\\.)*"|[^\s()]+)')
    ref_pat_v6 = re.compile(r'\(property\s+"Reference"\s+("(?:[^"\\]|\\.)*"|[^\s()]+)')
    val_pat_v6 = re.compile(r'\(property\s+"Value"\s+("(?:[^"\\]|\\.)*"|[^\s()]+)')

    for idx, start in enumerate(block_starts):
        end = block_starts[idx + 1] if idx + 1 < len(block_starts) else len(text)
        chunk = text[start:end]

        m_ref = ref_pat_v4.search(chunk) or ref_pat_v6.search(chunk)
        m_val = val_pat_v4.search(chunk) or val_pat_v6.search(chunk)
        if m_ref:
            ref = _unquote_sexp_token(m_ref.group(1)).strip()
            val = _unquote_sexp_token(m_val.group(1)).strip() if m_val else ""
            if ref and ref not in ref_to_val:
                ref_to_val[ref] = val
    return ref_to_val


def _is_valid_json_file(path: Path) -> bool:
    if not path.is_file() or path.stat().st_size == 0:
        return False
    try:
        json.loads(path.read_text(encoding="utf-8"))
        return True
    except Exception:  # noqa: BLE001
        return False


def _load_complete_metrics(
    metrics_path: Path,
    expected_max_passes: Optional[int] = None,
    expected_timeout_sec: Optional[int] = None,
) -> Optional[Dict[str, Any]]:
    """Return parsed metrics dict if metrics.json is complete (ok status + all required keys, or matching timeout)."""
    if not metrics_path.is_file() or metrics_path.stat().st_size == 0:
        return None
    try:
        data = json.loads(metrics_path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(data, dict):
        return None
    status = data.get("status")
    if status == "ok" and all(k in data for k in REQUIRED_OK_METRICS_KEYS):
        return data
    if (
        status == "timeout"
        and "timings_sec" in data
        and (expected_max_passes is None or data.get("max_passes") == expected_max_passes)
        and (expected_timeout_sec is None or data.get("timeout_sec") == expected_timeout_sec)
    ):
        return data
    return None


def _extract_movable_oob_in_orig(
    metrics_orig: Dict[str, Any],
    meta: Dict[str, Any],
    ref_values: Dict[str, str],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Return (movable_oob_items, fixed_oob_items) from Human-Orig metrics.json + meta.json."""
    by_ref: Dict[str, List[Tuple[str, Dict[str, Any]]]] = {}
    for cid, fp in meta.get("footprints", {}).items():
        ref = str(fp.get("reference", cid)).strip()
        by_ref.setdefault(ref, []).append((cid, fp))

    movable_oob: List[Dict[str, Any]] = []
    fixed_oob: List[Dict[str, Any]] = []

    for item in metrics_orig.get("oob_components", []):
        ref = str(item.get("reference", "")).strip()
        overhang_mm = float(item.get("overhang_mm", 0.0))
        matches = by_ref.get(ref, [])

        if matches:
            # If any footprint with this reference is fixed and all are fixed -> fixed OOB
            non_fixed = [(cid, fp) for cid, fp in matches if not fp.get("fixed", False)]
            fixed_only = [(cid, fp) for cid, fp in matches if fp.get("fixed", False)]
            if non_fixed:
                cid, fp = non_fixed[0]
                movable_oob.append(
                    {
                        "ref": ref,
                        "comp_id": cid,
                        "fpid": str(fp.get("fpid", "")),
                        "value": ref_values.get(ref, ""),
                        "overhang_mm": round(overhang_mm, 4),
                        "bbox_source": str(fp.get("bbox_source", "")),
                    }
                )
            elif fixed_only:
                cid, fp = fixed_only[0]
                fixed_oob.append(
                    {
                        "ref": ref,
                        "comp_id": cid,
                        "fpid": str(fp.get("fpid", "")),
                        "value": ref_values.get(ref, ""),
                        "overhang_mm": round(overhang_mm, 4),
                    }
                )
        else:
            movable_oob.append(
                {
                    "ref": ref,
                    "comp_id": ref,
                    "fpid": "",
                    "value": ref_values.get(ref, ""),
                    "overhang_mm": round(overhang_mm, 4),
                    "bbox_source": "",
                }
            )

    movable_oob.sort(key=lambda x: (-x["overhang_mm"], x["ref"]))
    fixed_oob.sort(key=lambda x: (-x["overhang_mm"], x["ref"]))
    return movable_oob, fixed_oob


def _classify_oob_hint(item: Dict[str, Any]) -> str:
    """Best-effort human-review hint for an overhanging movable component."""
    ref_up = item["ref"].upper()
    blob = f"{item['fpid']} {item['value']}".lower()
    if any(tok in blob for tok in ("esp32", "esp8266", "esp-12", "rf_module", "antenna", "ble", "wifi", "nrf")):
        return "RF/antenna module (likely intentional overhang)"
    if ref_up.startswith(("SW", "BTN", "KEY", "S")) or any(tok in blob for tok in ("switch", "button", "tact", "dip", "slide", "toggle")):
        return "Edge switch/button (check if mechanical edge access)"
    if ref_up.startswith(("USB", "CON", "CN", "X", "TB", "BT")) or any(
        tok in blob for tok in ("usb", "jack", "rj45", "rj12", "connector", "header", "socket", "terminal", "barrel", "sd", "sim", "hdmi", "sma", "bnc")
    ):
        return "Connector/port/holder (likely intentional edge overhang)"
    if any(tok in blob for tok in ("pot", "trim", "encoder", "led", "display", "oled", "lcd", "sensor", "ir", "mic", "buzzer")):
        return "UI/sensor/mechanical part (verify if edge-aligned)"
    if item["overhang_mm"] <= 0.5:
        return "Minor courtyard/edge overhang (<=0.5 mm; verify visually)"
    return "Review visually (possible edge-mounted part or courtyard protrusion)"


def audit_single_board(
    board_dir: Path,
    work_root: Path,
    jar_path: Path,
    max_passes: int,
    timeout_sec: int,
    fr_postroute_threads: int,
    high_fanout_threshold: int,
    resume: bool,
    candidate_tiers: Dict[str, str],
) -> Dict[str, Any]:
    board_id = board_dir.name
    src_pcb = board_dir / "processed.kicad_pcb"

    bwork = work_root / board_id
    prep_dir = bwork / "prep"
    dir_orig = bwork / "human_orig"
    dir_fr = bwork / "human_fr"

    print(f"\n{'=' * 76}")
    print(f"[AUDIT] {board_id}")
    print(f"{'=' * 76}")

    # 1. Convert KiCad -> JSON (reuse kicad_to_json.py)
    conn_path = prep_dir / "connect.json"
    cfg_path = prep_dir / "config.json"
    meta_path = prep_dir / "meta.json"
    if resume and _is_valid_json_file(conn_path) and _is_valid_json_file(cfg_path) and _is_valid_json_file(meta_path):
        print(f"  [PREP] Reusing cached JSONs in {prep_dir}")
    else:
        t0 = time.perf_counter()
        conn_path, cfg_path, meta_path = convert_kicad_to_json(
            input_pcb=src_pcb,
            out_dir=prep_dir,
            high_fanout_threshold=high_fanout_threshold,
        )
        print(f"  [PREP] Converted in {time.perf_counter() - t0:.2f}s -> {prep_dir}")

    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    conn = json.loads(conn_path.read_text(encoding="utf-8"))
    ref_values = _extract_footprint_values_from_pcb(src_pcb)

    ec = meta["edge_cuts_mm"]
    width_mm = float(ec["width"])
    height_mm = float(ec["height"])
    area_mm2 = width_mm * height_mm
    layers = int(meta["copper_layers"])

    total_comps = len(conn["components"])
    fixed_comps = int(conn["metadata"]["fixed_count"])
    movable_comps = total_comps - fixed_comps
    skipped_comps = len(meta.get("skipped_footprints", []))
    net_count = len(conn["nets"])
    total_pins_in_nets = sum(len(n["connections"]) for n in conn["nets"])
    tier = _infer_tier(board_id, total_comps + skipped_comps, candidate_tiers)

    high_fanout_nets = sorted(
        [
            {
                "net_id": n["net_id"],
                "pin_count": len(n["connections"]),
                "pin_share_pct": round(100.0 * len(n["connections"]) / max(1, total_pins_in_nets), 2),
            }
            for n in conn["nets"]
            if len(n["connections"]) > high_fanout_threshold
        ],
        key=lambda x: (-x["pin_count"], x["net_id"]),
    )

    print(
        f"  [INFO] Tier={tier} | {layers}L | {width_mm:.2f}x{height_mm:.2f} mm ({area_mm2:.1f} mm^2) | "
        f"comps={total_comps} (fix={fixed_comps}, mov={movable_comps}, skip={skipped_comps}) | "
        f"nets={net_count} | high_fanout(>{high_fanout_threshold}p)={len(high_fanout_nets)}"
    )

    # 2. Human-Orig (--skip-routing)
    orig_metrics_path = dir_orig / "metrics.json"
    metrics_orig = _load_complete_metrics(orig_metrics_path) if resume else None
    if metrics_orig is not None:
        print(f"  [ORIG] Reusing cached metrics.json (status={metrics_orig['status']})")
    else:
        metrics_orig = evaluate_kicad_board(
            pcb_path=src_pcb,
            out_dir=dir_orig,
            timeout_sec=timeout_sec,
            max_passes=max_passes,
            freerouting_jar=jar_path,
            skip_routing=True,
        )
        print(
            f"  [ORIG] status={metrics_orig['status']} | comp={metrics_orig.get('completion_rate', 0)*100:.2f}% "
            f"(unconn={metrics_orig.get('unconnected_items', '?')}/{metrics_orig.get('total_ratsnest_edges', '?')}) | "
            f"wire={metrics_orig.get('total_wire_length_mm', 0):.2f}mm | vias={metrics_orig.get('via_count', 0)} | "
            f"DRC={metrics_orig.get('drc_errors', '?')}/{metrics_orig.get('routing_drc_errors', '?')}"
        )

    # 3. Human-FR (strip tracks -> FreeRouting -mt 0 -> KiCad DRC)
    fr_metrics_path = dir_fr / "metrics.json"
    metrics_fr = (
        _load_complete_metrics(fr_metrics_path, expected_max_passes=max_passes, expected_timeout_sec=timeout_sec)
        if resume
        else None
    )
    if metrics_fr is not None:
        print(f"  [FR]   Reusing cached metrics.json (status={metrics_fr['status']})")
    else:
        placed_human_pcb = dir_fr / "placed_human.kicad_pcb"
        write_layout_to_kicad(src_pcb, meta_path, conn_path, placed_human_pcb)
        metrics_fr = evaluate_kicad_board(
            pcb_path=placed_human_pcb,
            out_dir=dir_fr,
            timeout_sec=timeout_sec,
            max_passes=max_passes,
            freerouting_jar=jar_path,
            skip_routing=False,
            fr_postroute_threads=fr_postroute_threads,
        )
        fr_t = metrics_fr.get("timings_sec", {}).get("freerouting", 0.0)
        if metrics_fr.get("status") == "ok":
            print(
                f"  [FR]   status=ok | comp={metrics_fr['completion_rate']*100:.2f}% "
                f"(unconn={metrics_fr['unconnected_items']}/{metrics_fr['total_ratsnest_edges']}) | "
                f"wire={metrics_fr['total_wire_length_mm']:.2f}mm | vias={metrics_fr['via_count']} | "
                f"DRC={metrics_fr['drc_errors']}/{metrics_fr['routing_drc_errors']} | fr_time={fr_t:.2f}s"
            )
        else:
            print(
                f"  [FR]   status={metrics_fr.get('status')} | fr_time={fr_t:.2f}s | "
                f"msg={metrics_fr.get('message', '')}"
            )

    # 4. Movable OOB check in Human-Orig
    movable_oob, fixed_oob = _extract_movable_oob_in_orig(metrics_orig, meta, ref_values)
    if movable_oob:
        print(f"  [OOB]  {len(movable_oob)} non-auto-fixed component(s) overhanging Edge.Cuts in Human-Orig:")
        for item in movable_oob:
            print(
                f"         - {item['ref']} | fpid={item['fpid']} | value={item['value'] or '-'} | "
                f"overhang=+{item['overhang_mm']:.2f} mm ({item['bbox_source']})"
            )
    else:
        print(f"  [OOB]  0 non-auto-fixed overhanging components in Human-Orig (fixed OOB: {len(fixed_oob)}).")

    return {
        "board_id": board_id,
        "tier": tier,
        "layers": layers,
        "width_mm": round(width_mm, 2),
        "height_mm": round(height_mm, 2),
        "area_mm2": round(area_mm2, 1),
        "total_comps": total_comps,
        "fixed_comps": fixed_comps,
        "movable_comps": movable_comps,
        "skipped_comps": skipped_comps,
        "skipped_footprints": meta.get("skipped_footprints", []),
        "net_count": net_count,
        "total_pins_in_nets": total_pins_in_nets,
        "high_fanout_nets": high_fanout_nets,
        "movable_oob_orig": movable_oob,
        "fixed_oob_orig": fixed_oob,
        "human_orig": metrics_orig,
        "human_fr": metrics_fr,
    }


def _fmt_metric_row(m: Dict[str, Any], is_fr: bool) -> Tuple[str, str, str, str, str, str, str]:
    st = str(m.get("status", "error"))
    ok = st == "ok"
    comp = f"{m['completion_rate'] * 100:.2f}%" if ok else "—"
    unconn = f"{m['unconnected_items']} / {m['total_ratsnest_edges']}" if ok else "—"
    wlen = f"{m['total_wire_length_mm']:.2f}" if ok else "—"
    vias = str(m["via_count"]) if ok else "—"
    drc = f"{m['drc_errors']} / {m['routing_drc_errors']}" if ok else "—"
    fr_t = f"{m.get('timings_sec', {}).get('freerouting', 0.0):.2f}" if is_fr else "—"
    return st, comp, unconn, wlen, vias, drc, fr_t


def build_board_manifest(records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Build board_manifest.json entries; keep extra_fixed/ignore_nets empty for manual confirmation."""
    manifest: List[Dict[str, Any]] = []
    for r in records:
        note_parts: List[str] = []

        mov_oob = r["movable_oob_orig"]
        if mov_oob:
            oob_desc = "; ".join(
                f"{x['ref']} ({x['fpid'] or 'unknown_fp'}"
                + (f", val={x['value']}" if x["value"] else "")
                + f", +{x['overhang_mm']:.2f}mm)"
                for x in mov_oob
            )
            note_parts.append(f"Human-Orig movable OOB (review for extra_fixed): {oob_desc}")

        hf = r["high_fanout_nets"]
        if hf:
            hf_desc = ", ".join(f"{x['net_id']}({x['pin_count']}p)" for x in hf)
            note_parts.append(f"High-fanout nets (>25p, review for ignore_nets): {hf_desc}")

        fr = r["human_fr"]
        if fr.get("status") != "ok":
            note_parts.append(f"RISK: Human-FR status={fr.get('status')} ({fr.get('message', '')})")
        elif float(fr.get("completion_rate", 0.0)) < 0.90:
            note_parts.append(
                f"RISK: Human-FR completion={fr['completion_rate']*100:.2f}% "
                f"({fr['unconnected_items']}/{fr['total_ratsnest_edges']} unconn)"
            )

        orig = r["human_orig"]
        if orig.get("status") != "ok":
            note_parts.append(f"RISK: Human-Orig status={orig.get('status')}")
        elif float(orig.get("completion_rate", 0.0)) < 0.999:
            note_parts.append(
                f"Human-Orig incomplete: {orig['completion_rate']*100:.2f}% "
                f"({orig['unconnected_items']}/{orig['total_ratsnest_edges']} unconn)"
            )

        manifest.append(
            {
                "board_id": r["board_id"],
                "tier": r["tier"],
                "layers": r["layers"],
                "enabled": True,
                "extra_fixed": [],
                "ignore_nets": [],
                "notes": " | ".join(note_parts),
            }
        )
    return manifest


def build_audit_summary_md(
    records: List[Dict[str, Any]],
    jar_path: Path,
    max_passes: int,
    timeout_sec: int,
    fr_postroute_threads: int,
    high_fanout_threshold: int,
) -> str:
    lines: List[str] = []
    lines.append("# Phase 7.1 Real PCB Benchmark Full Audit Summary")
    lines.append("")
    lines.append(f"- **Boards Audited**: `{len(records)}` (auto-discovered under `benchmarks/real/*/processed.kicad_pcb`)")
    lines.append(
        f"- **FreeRouting Config**: `{jar_path.name}` (`-mt {fr_postroute_threads}`, `--max-passes {max_passes}`, `--timeout {timeout_sec}s`)"
    )
    lines.append("- **KiCad DRC**: KiCad 10.0 `kicad-cli pcb drc --format json --refill-zones --severity-all`")
    lines.append(f"- **High-Fanout Threshold**: `>{high_fanout_threshold}` pins | **OOB Tolerance**: `>0.05 mm` outside `Edge.Cuts`")
    lines.append("- **Manifest Generated**: `benchmarks/real/board_manifest.json` (`extra_fixed: []`, `ignore_nets: []`, pending manual review)")
    lines.append("")

    # Section 1: Board Inventory
    lines.append("## 1. Board Structural Inventory (All 10 Boards)")
    lines.append("")
    lines.append(
        "| Board | Tier | Layers | Size (mm) | Area (mm²) | Comps (Tot / Fix / Mov / Skip) | Nets | High-Fanout Nets (>25p) | Orig OOB (Fix / Mov) |"
    )
    lines.append(
        "| --- | :---: | :---: | :---: | ---: | :---: | ---: | --- | :---: |"
    )
    for r in records:
        hf_str = (
            ", ".join(f"`{x['net_id']}` ({x['pin_count']}p)" for x in r["high_fanout_nets"])
            if r["high_fanout_nets"]
            else "—"
        )
        oob_str = f"{len(r['fixed_oob_orig'])} / **{len(r['movable_oob_orig'])}**" if r["movable_oob_orig"] else f"{len(r['fixed_oob_orig'])} / 0"
        lines.append(
            f"| `{r['board_id']}` | {r['tier']} | {r['layers']}L | "
            f"{r['width_mm']:.2f} × {r['height_mm']:.2f} | {r['area_mm2']:.1f} | "
            f"{r['total_comps']} ({r['fixed_comps']} / {r['movable_comps']} / {r['skipped_comps']}) | "
            f"{r['net_count']} | {hf_str} | {oob_str} |"
        )
    lines.append("")

    # Section 2: Full Human-Orig vs Human-FR Comparison Table
    lines.append("## 2. Full Baseline Comparison (`Human-Orig` vs `Human-FR`)")
    lines.append("")
    lines.append(
        "| Board | Tier | Layers | Path | Status | Completion | Unconnected | Wire Len (mm) | Vias | Total / Routing DRC | FR Time (s) |"
    )
    lines.append(
        "| --- | :---: | :---: | --- | :---: | ---: | :---: | ---: | ---: | :---: | ---: |"
    )
    for r in records:
        for pname, key, is_fr in (("Human-Orig", "human_orig", False), ("Human-FR", "human_fr", True)):
            st, comp, unconn, wlen, vias, drc, fr_t = _fmt_metric_row(r[key], is_fr=is_fr)
            lines.append(
                f"| `{r['board_id']}` | {r['tier']} | {r['layers']}L | **{pname}** | `{st}` | "
                f"{comp} | {unconn} | {wlen} | {vias} | {drc} | {fr_t} |"
            )
    lines.append("")

    # Section 3: Movable OOB in Human-Orig
    lines.append("## 3. Non-Auto-Fixed Components Overhanging `Edge.Cuts` in `Human-Orig`")
    lines.append("")
    lines.append(
        "Lists all components NOT auto-locked by `J*` / `H*` / `^P\\d+` that protrude beyond `Edge.Cuts` (`>0.05 mm`) "
        "in the designer's original placement. These are recorded in `board_manifest.json` `notes` (not added to `extra_fixed`) "
        "for manual confirmation."
    )
    lines.append("")
    all_mov_oob = [(r["board_id"], r["tier"], item) for r in records for item in r["movable_oob_orig"]]
    if all_mov_oob:
        lines.append("| Board | Tier | Ref | Footprint (`fpid`) | Value | Max Overhang (mm) | BBox Source | Review Hint |")
        lines.append("| --- | :---: | :---: | --- | --- | ---: | :---: | --- |")
        for bid, tier, item in all_mov_oob:
            fpid_s = f"`{item['fpid']}`" if item["fpid"] else "—"
            val_s = f"`{item['value']}`" if item["value"] else "—"
            hint = _classify_oob_hint(item)
            lines.append(
                f"| `{bid}` | {tier} | `{item['ref']}` | {fpid_s} | {val_s} | "
                f"+{item['overhang_mm']:.2f} | `{item['bbox_source'] or '—'}` | {hint} |"
            )
    else:
        lines.append("_No non-auto-fixed overhanging components were detected across all audited boards._")
    lines.append("")

    # Section 4: High-Fanout Nets
    lines.append(f"## 4. High-Fanout Nets (`>{high_fanout_threshold}` Pins)")
    lines.append("")
    all_hf = [(r["board_id"], r["tier"], r["layers"], x) for r in records for x in r["high_fanout_nets"]]
    if all_hf:
        lines.append("| Board | Tier | Layers | Net Name | Pin Count | Share of Board Pins |")
        lines.append("| --- | :---: | :---: | --- | ---: | ---: |")
        for bid, tier, layers, x in all_hf:
            lines.append(
                f"| `{bid}` | {tier} | {layers}L | `{x['net_id']}` | {x['pin_count']} | {x['pin_share_pct']:.1f}% |"
            )
    else:
        lines.append(f"_No nets with >{high_fanout_threshold} pins were detected._")
    lines.append("")

    # Section 5: Anomalies & Risk Flags
    lines.append("## 5. Anomalies & Risk Flags")
    lines.append("")
    risks: List[str] = []

    for r in records:
        bid = r["board_id"]
        orig = r["human_orig"]
        fr = r["human_fr"]

        if orig.get("status") != "ok":
            risks.append(f"- **[CRITICAL] `{bid}` `Human-Orig` failed**: `status={orig.get('status')}` — {orig.get('message', '')}")
        elif float(orig.get("completion_rate", 0.0)) < 0.999:
            risks.append(
                f"- **[WARN] `{bid}` `Human-Orig` < 100% routed**: `{orig['completion_rate']*100:.2f}%` "
                f"(`{orig['unconnected_items']}/{orig['total_ratsnest_edges']}` unconnected in original KiCad file)."
            )

        if fr.get("status") != "ok":
            risks.append(
                f"- **[HIGH RISK] `{bid}` `Human-FR` failed/timed out**: `status={fr.get('status')}` "
                f"(`fr_time={fr.get('timings_sec', {}).get('freerouting', 0.0):.2f}s`) — {fr.get('message', '')}"
            )
        else:
            cr = float(fr.get("completion_rate", 0.0))
            if cr < 0.90:
                risks.append(
                    f"- **[HIGH RISK] `{bid}` `Human-FR` completion < 90%**: `{cr*100:.2f}%` "
                    f"(`{fr['unconnected_items']}/{fr['total_ratsnest_edges']}` unconnected, "
                    f"routing DRC=`{fr['routing_drc_errors']}`, fr_time=`{fr['timings_sec']['freerouting']:.2f}s`)."
                )
            elif cr < 0.95:
                risks.append(
                    f"- **[WARN] `{bid}` `Human-FR` completion 90%–95%**: `{cr*100:.2f}%` "
                    f"(`{fr['unconnected_items']}/{fr['total_ratsnest_edges']}` unconnected)."
                )

        if orig.get("status") == "ok" and int(orig.get("routing_drc_errors", 0)) >= 10:
            risks.append(
                f"- **[INFO] `{bid}` high baseline `Human-Orig` routing DRC**: `{orig['routing_drc_errors']}` errors "
                f"(`{orig.get('routing_drc_breakdown', {})}`); use ΔDRC vs `Human-Orig` when evaluating placements."
            )

    if risks:
        lines.extend(risks)
    else:
        lines.append("- No critical routing failures, timeouts, or `<90%` `Human-FR` completion anomalies detected.")
    lines.append("")

    # Section 6: Per-board Routing DRC Breakdown & Fixed OOB reference
    lines.append("## 6. Per-Board Routing DRC Breakdown Reference")
    lines.append("")
    for r in records:
        bid = r["board_id"]
        orig = r["human_orig"]
        fr = r["human_fr"]
        orig_bd = orig.get("routing_drc_breakdown", {}) if orig.get("status") == "ok" else orig.get("status")
        fr_bd = fr.get("routing_drc_breakdown", {}) if fr.get("status") == "ok" else fr.get("status")
        fix_oob_str = (
            ", ".join(f"`{x['ref']}` (+{x['overhang_mm']:.2f}mm)" for x in r["fixed_oob_orig"])
            if r["fixed_oob_orig"]
            else "none"
        )
        lines.append(
            f"- **`{bid}`**: `Human-Orig` routing DRC = `{orig_bd}` | `Human-FR` routing DRC = `{fr_bd}` | "
            f"auto-fixed OOB ({len(r['fixed_oob_orig'])}) = {fix_oob_str}"
        )
    lines.append("")

    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Phase 7.1 full benchmark audit across benchmarks/real/*/.")
    parser.add_argument("--real-dir", type=Path, default=DEFAULT_REAL_DIR, help="Root directory of real PCB benchmarks.")
    parser.add_argument("--work-dir", type=Path, default=DEFAULT_WORK_DIR, help="Temporary staging directory (gitignored).")
    parser.add_argument("--summary-md", type=Path, default=DEFAULT_SUMMARY_MD, help="Output audit Markdown path.")
    parser.add_argument("--manifest-json", type=Path, default=DEFAULT_MANIFEST_JSON, help="Output board_manifest.json path.")
    parser.add_argument("--candidates-csv", type=Path, default=DEFAULT_CANDIDATES_CSV, help="Optional candidates.csv for tier lookup.")
    parser.add_argument("--freerouting-jar", type=Path, default=None, help="Path to FreeRouting JAR (defaults to tools/bin/freerouting-1.7.0.jar).")
    parser.add_argument("--max-passes", type=int, default=50, help="FreeRouting max autorouter passes (default: 50).")
    parser.add_argument("--timeout", type=int, default=300, help="FreeRouting timeout per board in seconds (default: 300).")
    parser.add_argument("--fr-postroute-threads", type=int, default=0, help="FreeRouting -mt thread count (default: 0).")
    parser.add_argument("--high-fanout-threshold", type=int, default=25, help="High-fanout pin threshold (default: 25).")
    parser.add_argument("--resume", action="store_true", help="Skip prep/Human-Orig/Human-FR stages that already have complete outputs.")
    parser.add_argument("--boards", type=str, default="", help="Optional comma-separated subset of board IDs to audit.")
    args = parser.parse_args()

    jar_path: Optional[Path] = args.freerouting_jar
    if jar_path is None and DEFAULT_FR_JAR.is_file():
        jar_path = DEFAULT_FR_JAR
    if jar_path is None:
        jar_path = resolve_freerouting_jar(None)
    if jar_path is None or not jar_path.is_file():
        print(
            f"[ERROR] FreeRouting JAR not found. Expected {DEFAULT_FR_JAR} or pass --freerouting-jar.",
            file=sys.stderr,
        )
        return 1

    board_dirs = _discover_boards(args.real_dir)
    if args.boards.strip():
        wanted = {b.strip() for b in args.boards.split(",") if b.strip()}
        board_dirs = [d for d in board_dirs if d.name in wanted]

    if not board_dirs:
        print(f"[ERROR] No boards with processed.kicad_pcb found under {args.real_dir}", file=sys.stderr)
        return 1

    candidate_tiers = _load_candidate_tiers(args.candidates_csv)
    print(f"[INFO] Discovered {len(board_dirs)} board(s) under {args.real_dir}")
    print(f"[INFO] FreeRouting JAR : {jar_path} (-mt {args.fr_postroute_threads}, -mp {args.max_passes}, timeout={args.timeout}s)")
    print(f"[INFO] Temp Work Dir   : {args.work_dir} (resume={args.resume})")

    t_all = time.perf_counter()
    records: List[Dict[str, Any]] = []
    for bdir in board_dirs:
        rec = audit_single_board(
            board_dir=bdir,
            work_root=args.work_dir,
            jar_path=jar_path,
            max_passes=args.max_passes,
            timeout_sec=args.timeout,
            fr_postroute_threads=args.fr_postroute_threads,
            high_fanout_threshold=args.high_fanout_threshold,
            resume=args.resume,
            candidate_tiers=candidate_tiers,
        )
        records.append(rec)

    # Sort consistently: Tier (Small -> Medium -> Large), then total_comps, then board_id
    records.sort(key=lambda r: (TIER_ORDER.get(r["tier"], 99), r["total_comps"], r["board_id"].lower()))

    manifest = build_board_manifest(records)
    args.manifest_json.parent.mkdir(parents=True, exist_ok=True)
    args.manifest_json.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    summary_md = build_audit_summary_md(
        records=records,
        jar_path=jar_path,
        max_passes=args.max_passes,
        timeout_sec=args.timeout,
        fr_postroute_threads=args.fr_postroute_threads,
        high_fanout_threshold=args.high_fanout_threshold,
    )
    args.summary_md.parent.mkdir(parents=True, exist_ok=True)
    args.summary_md.write_text(summary_md, encoding="utf-8")

    # Also save raw structured audit payload in tmp work dir for debugging
    args.work_dir.mkdir(parents=True, exist_ok=True)
    (args.work_dir / "audit_records.json").write_text(
        json.dumps(records, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )

    elapsed_all = time.perf_counter() - t_all
    print(f"\n{'=' * 76}")
    print(f"[OK] Audit completed for {len(records)} board(s) in {elapsed_all:.1f}s")
    print(f"     Summary  : {args.summary_md}")
    print(f"     Manifest : {args.manifest_json}")
    print(f"{'=' * 76}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
