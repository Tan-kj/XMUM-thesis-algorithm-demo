#!/usr/bin/env python3
"""Automated external routing (FreeRouting) + KiCad 10 DRC & physical metrics evaluator.

All KiCad `pcbnew` operations are executed via subprocess using KiCad 10.0's bundled `python.exe`
(discovered via `tools/check_env.py`), never by importing `pcbnew` in the host Python interpreter.

Usage:
  # Evaluate an already-routed board (e.g. human baseline)
  python tools/eval_kicad_external.py --pcb benchmarks/real/<id>/processed.kicad_pcb \\
      --out-dir benchmarks/real/tmp/eval_human --skip-routing

  # Run full DSN -> FreeRouting -> SES -> KiCad DRC pipeline
  python tools/eval_kicad_external.py --pcb benchmarks/real/tmp/<id>/placed.kicad_pcb \\
      --out-dir benchmarks/real/tmp/eval_ga --timeout 180 --max-passes 20
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

TOOLS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TOOLS_DIR.parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from check_env import find_kicad_bin  # noqa: E402


def _version_key(name: str) -> Tuple[int, ...]:
    nums = [int(x) for x in re.findall(r"\d+", name)]
    return tuple(nums) if nums else (0,)


def find_kicad_tools() -> Tuple[Path, Path]:
    """Return (kicad_python_exe, kicad_cli_exe)."""
    kicad_bin = find_kicad_bin()
    if kicad_bin is None:
        raise RuntimeError(
            "KiCad bin directory not found. Set KICAD_BIN or install KiCad under C:\\Program Files\\KiCad\\*\\bin."
        )
    py_exe = kicad_bin / "python.exe"
    if not py_exe.is_file():
        py_exe = kicad_bin / "python"
    cli_exe = kicad_bin / "kicad-cli.exe"
    if not cli_exe.is_file():
        cli_exe = kicad_bin / "kicad-cli"

    if not py_exe.is_file():
        raise RuntimeError(f"KiCad python executable not found in {kicad_bin}")
    if not cli_exe.is_file():
        raise RuntimeError(f"kicad-cli executable not found in {kicad_bin}")
    return py_exe, cli_exe


def resolve_freerouting_jar(cli_jar: Optional[Path]) -> Optional[Path]:
    """Locate FreeRouting JAR: --freerouting-jar -> FREEROUTING_JAR env -> tools/bin/*.jar."""
    if cli_jar is not None:
        return cli_jar if cli_jar.is_file() else None

    env_jar = os.environ.get("FREEROUTING_JAR", "").strip()
    if env_jar:
        p = Path(env_jar)
        if p.is_file():
            return p

    tools_bin = REPO_ROOT / "tools" / "bin"
    if tools_bin.is_dir():
        jars = sorted(tools_bin.glob("*.jar"), key=lambda p: _version_key(p.name), reverse=True)
        if jars:
            return jars[0]
    return None


def _is_freerouting_v2(jar_path: Path) -> bool:
    nums = _version_key(jar_path.name)
    return bool(nums and nums[0] >= 2)


def _is_freerouting_v1_7(jar_path: Path) -> bool:
    nums = _version_key(jar_path.name)
    return len(nums) >= 2 and nums[0] == 1 and nums[1] == 7


def _copy_companion_files(src_pcb: Path, out_dir: Path, target_stem: Optional[str] = None) -> List[str]:
    """Copy .kicad_pro and .kicad_dru from source dir into out_dir if present."""
    copied: List[str] = []
    src_dir = src_pcb.parent
    for ext in (".kicad_pro", ".kicad_dru"):
        exact = src_dir / f"{src_pcb.stem}{ext}"
        if exact.is_file():
            dst_name = f"{target_stem}{ext}" if target_stem else exact.name
            shutil.copy2(exact, out_dir / dst_name)
            copied.append(dst_name)
        else:
            matches = sorted(src_dir.glob(f"*{ext}"))
            for m in matches:
                dst_name = f"{target_stem}{ext}" if (target_stem and len(matches) == 1) else m.name
                shutil.copy2(m, out_dir / dst_name)
                copied.append(dst_name)
    return copied


def _kicad_worker(action: str, req_json_path: Path, res_json_path: Path) -> int:
    """Worker executed inside KiCad 10.0's bundled python.exe."""
    import pcbnew  # type: ignore

    req = json.loads(req_json_path.read_text(encoding="utf-8"))

    if action == "export_dsn":
        board = pcbnew.LoadBoard(req["pcb_path"])
        ok = bool(pcbnew.ExportSpecctraDSN(board, req["dsn_path"]))
        del board
        res_json_path.write_text(json.dumps({"ok": ok}), encoding="utf-8")
        return 0 if ok else 1

    if action == "import_ses":
        board = pcbnew.LoadBoard(req["pcb_path"])
        ok = bool(pcbnew.ImportSpecctraSES(board, req["ses_path"]))
        saved = False
        if ok:
            pcbnew.SaveBoard(req["routed_pcb_path"], board)
            saved = Path(req["routed_pcb_path"]).is_file()
        del board
        res_json_path.write_text(json.dumps({"ok": ok and saved, "imported": ok, "saved": saved}), encoding="utf-8")
        return 0 if (ok and saved) else 1

    if action == "extract_metrics":
        board = pcbnew.LoadBoard(req["pcb_path"])
        copper_layers = int(board.GetCopperLayerCount())

        # 1. Wire length, vias, and per-layer breakdown
        total_wire_len_mm = 0.0
        via_count = 0
        track_segment_count = 0
        layer_len_mm: Dict[str, float] = {}

        for item in board.GetTracks():
            cls = item.GetClass() if hasattr(item, "GetClass") else type(item).__name__
            if cls == "PCB_VIA" or isinstance(item, pcbnew.PCB_VIA):
                via_count += 1
            else:
                seg_len = float(pcbnew.ToMM(item.GetLength()))
                layer_name = item.GetLayerName()
                total_wire_len_mm += seg_len
                layer_len_mm[layer_name] = layer_len_mm.get(layer_name, 0.0) + seg_len
                track_segment_count += 1

        layer_wire_length_mm = {k: round(v, 4) for k, v in sorted(layer_len_mm.items())}
        layer_wire_ratio = (
            {k: round(v / total_wire_len_mm, 6) for k, v in sorted(layer_len_mm.items())}
            if total_wire_len_mm > 1e-9
            else {}
        )

        # 2. Ratsnest total edges = sum(max(0, k - 1)) over real nets (>=2 pads)
        net_pad_counts: Dict[int, int] = {}
        for fp in board.GetFootprints():
            for pad in fp.Pads():
                nc = int(pad.GetNetCode())
                nn = pad.GetNetname().strip()
                if nc != 0 and nn and not nn.lower().startswith("unconnected-"):
                    net_pad_counts[nc] = net_pad_counts.get(nc, 0) + 1
        total_ratsnest_edges = sum(max(0, cnt - 1) for cnt in net_pad_counts.values())
        routable_net_count = sum(1 for cnt in net_pad_counts.values() if cnt >= 2)

        # 3. Out-of-bounds components (footprint bbox exceeding Edge.Cuts bbox)
        eb = board.GetBoardEdgesBoundingBox()
        ex1 = pcbnew.ToMM(eb.GetLeft())
        ey1 = pcbnew.ToMM(eb.GetTop())
        ex2 = pcbnew.ToMM(eb.GetRight())
        ey2 = pcbnew.ToMM(eb.GetBottom())
        has_edge_cuts = (ex2 - ex1) > 1e-3 and (ey2 - ey1) > 1e-3

        oob_tol_mm = 0.05
        oob_components: List[Dict[str, Any]] = []
        evaluated_comp_count = 0

        if has_edge_cuts:
            for fp in sorted(list(board.GetFootprints()), key=lambda f: f.GetReference()):
                ref = fp.GetReference().strip()
                fpid = fp.GetFPIDAsString() if hasattr(fp, "GetFPIDAsString") else ""
                pads = list(fp.Pads())
                # Skip pure silkscreen/logo/fiducials (keep H* mounting holes)
                if not ref.upper().startswith("H"):
                    if ref.upper().startswith("FID") or "fiducial" in fpid.lower() or len(pads) == 0:
                        continue
                evaluated_comp_count += 1

                # Consistent bbox priority: F.CrtYd/F.Courtyard -> Pads + F.Fab -> GetBoundingBox(False, False)
                graphical = list(fp.GraphicalItems())
                items = [
                    g for g in graphical
                    if g.GetLayer() == pcbnew.F_CrtYd or g.GetLayerName() in ("F.CrtYd", "F.Courtyard")
                ]
                if not items:
                    items = pads + [
                        g for g in graphical
                        if g.GetLayer() == pcbnew.F_Fab or g.GetLayerName() == "F.Fab"
                    ]

                if items:
                    x1 = min(pcbnew.ToMM(i.GetBoundingBox().GetLeft()) for i in items)
                    y1 = min(pcbnew.ToMM(i.GetBoundingBox().GetTop()) for i in items)
                    x2 = max(pcbnew.ToMM(i.GetBoundingBox().GetRight()) for i in items)
                    y2 = max(pcbnew.ToMM(i.GetBoundingBox().GetBottom()) for i in items)
                else:
                    bb = fp.GetBoundingBox(False, False)
                    x1, y1 = pcbnew.ToMM(bb.GetLeft()), pcbnew.ToMM(bb.GetTop())
                    x2, y2 = pcbnew.ToMM(bb.GetRight()), pcbnew.ToMM(bb.GetBottom())

                overhang = max(ex1 - x1, ey1 - y1, x2 - ex2, y2 - ey2)
                if overhang > oob_tol_mm:
                    oob_components.append({"reference": ref, "overhang_mm": round(overhang, 4)})

        res = {
            "copper_layers": copper_layers,
            "edge_cuts_mm": {
                "xmin": round(ex1, 4),
                "ymin": round(ey1, 4),
                "xmax": round(ex2, 4),
                "ymax": round(ey2, 4),
                "width": round(ex2 - ex1, 4),
                "height": round(ey2 - ey1, 4),
            },
            "total_wire_length_mm": round(total_wire_len_mm, 4),
            "track_segment_count": track_segment_count,
            "via_count": via_count,
            "layer_wire_length_mm": layer_wire_length_mm,
            "layer_wire_ratio": layer_wire_ratio,
            "routable_net_count": routable_net_count,
            "total_ratsnest_edges": total_ratsnest_edges,
            "evaluated_comp_count": evaluated_comp_count,
            "oob_comp_count": len(oob_components),
            "oob_components": oob_components,
        }
        del board
        res_json_path.write_text(json.dumps(res, indent=2), encoding="utf-8")
        return 0

    raise ValueError(f"Unknown worker action: {action}")


def _run_kicad_worker(kicad_py: Path, action: str, req_payload: Dict[str, Any], timeout: int = 120) -> Dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix=f"kicad_{action}_") as tmpdir:
        req_p = Path(tmpdir) / "req.json"
        res_p = Path(tmpdir) / "res.json"
        req_p.write_text(json.dumps(req_payload), encoding="utf-8")
        cmd = [
            str(kicad_py),
            "-W",
            "ignore",
            str(Path(__file__).resolve()),
            "--_kicad-worker",
            action,
            str(req_p),
            str(res_p),
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, encoding="utf-8", errors="replace")
        if proc.returncode != 0 or not res_p.is_file():
            raise RuntimeError(
                f"KiCad worker '{action}' failed (rc={proc.returncode}):\n{proc.stderr or proc.stdout}"
            )
        return json.loads(res_p.read_text(encoding="utf-8"))


def _run_freerouting(
    jar_path: Path,
    dsn_path: Path,
    ses_path: Path,
    max_passes: int,
    timeout_sec: int,
    log_path: Path,
    postroute_threads: Optional[int] = None,
) -> Tuple[str, float, str]:
    """Run FreeRouting JAR with timeout kill and 1.7 / 1.9 / 2.1 compatibility.

    Returns (status, elapsed_sec, message), where status is 'ok', 'timeout', or 'routing_failed'.
    """
    is_v2 = _is_freerouting_v2(jar_path)
    eff_mt = postroute_threads
    if eff_mt is None and _is_freerouting_v1_7(jar_path):
        eff_mt = 0

    base_cmd = ["java", "-jar", str(jar_path), "-de", str(dsn_path), "-do", str(ses_path), "-mp", str(max_passes)]
    if eff_mt is not None and eff_mt >= 0:
        base_cmd.extend(["-mt", str(eff_mt)])

    attempts: List[List[str]] = [base_cmd]
    if is_v2:
        attempts.append(base_cmd + ["--gui.enabled=false"])

    total_elapsed = 0.0
    combined_logs: List[str] = []

    for idx, cmd in enumerate(attempts):
        if ses_path.exists():
            ses_path.unlink()

        t0 = time.perf_counter()
        popen_kwargs: Dict[str, Any] = {
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "cwd": str(dsn_path.parent),
        }
        if sys.platform == "win32":
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startupinfo.wShowWindow = 7  # SW_SHOWMINNOACTIVE: minimized without stealing focus
            popen_kwargs["startupinfo"] = startupinfo

        proc = subprocess.Popen(cmd, **popen_kwargs)
        try:
            stdout, stderr = proc.communicate(timeout=timeout_sec)
            elapsed = time.perf_counter() - t0
            total_elapsed += elapsed
            combined_logs.append(
                f"=== Attempt {idx + 1}: {' '.join(cmd)} (rc={proc.returncode}, {elapsed:.2f}s) ===\n"
                f"{stdout}\n{stderr}\n"
            )
        except subprocess.TimeoutExpired:
            proc.kill()
            try:
                stdout, stderr = proc.communicate(timeout=10)
            except Exception:  # noqa: BLE001
                stdout, stderr = "", ""
            elapsed = time.perf_counter() - t0
            total_elapsed += elapsed
            combined_logs.append(
                f"=== Attempt {idx + 1}: {' '.join(cmd)} (TIMEOUT after {timeout_sec}s; killed) ===\n"
                f"{stdout}\n{stderr}\n"
            )
            log_path.write_text("\n".join(combined_logs), encoding="utf-8")
            return "timeout", total_elapsed, f"FreeRouting timed out after {timeout_sec}s and was terminated."

        if ses_path.is_file() and ses_path.stat().st_size > 0:
            log_path.write_text("\n".join(combined_logs), encoding="utf-8")
            return "ok", total_elapsed, f"FreeRouting completed in {total_elapsed:.2f}s."

    hint = ""
    if is_v2:
        hint = (
            " FreeRouting 2.x did not write a .ses file; "
            "consider switching to FreeRouting 1.9.0 (freerouting-1.9.0.jar) for reliable headless CLI .ses export."
        )
        combined_logs.append(f"[HINT]{hint}\n")
    log_path.write_text("\n".join(combined_logs), encoding="utf-8")
    return "routing_failed", total_elapsed, f"FreeRouting exited without producing {ses_path.name}.{hint}"


NON_ROUTING_DRC_EXACT = {
    "solder_mask_bridge",
    "malformed_courtyard",
    "missing_courtyard",
    "extra_footprint",
    "missing_footprint",
    "duplicate_footprints",
    "unresolved_variable",
    "text_height",
    "text_thickness",
}
NON_ROUTING_DRC_PREFIXES = (
    "silk_",
    "lib_footprint_",
    "footprint_",
    "solder_mask_",
    "schematic_",
)


def _is_routing_or_placement_drc_type(vtype: str) -> bool:
    t = vtype.strip().lower()
    if t in NON_ROUTING_DRC_EXACT:
        return False
    return not any(t.startswith(prefix) for prefix in NON_ROUTING_DRC_PREFIXES)


def _parse_drc_json(drc_path: Path, total_ratsnest_edges: int) -> Dict[str, Any]:
    data = json.loads(drc_path.read_text(encoding="utf-8"))
    violations = data.get("violations", [])
    unconnected = data.get("unconnected_items", [])

    sev_counts = Counter(str(v.get("severity", "unknown")).lower() for v in violations)
    type_counts = Counter(str(v.get("type", "unknown")) for v in violations)

    routing_type_counts = Counter(
        str(v.get("type", "unknown"))
        for v in violations
        if str(v.get("severity", "")).lower() == "error"
        and _is_routing_or_placement_drc_type(str(v.get("type", "")))
    )
    routing_drc_errors = sum(routing_type_counts.values())

    unconnected_count = len(unconnected)
    if total_ratsnest_edges <= 0:
        completion_rate = 1.0 if unconnected_count == 0 else 0.0
    else:
        completion_rate = max(0.0, 1.0 - (unconnected_count / float(total_ratsnest_edges)))

    return {
        "drc_errors": int(sev_counts.get("error", 0)),
        "routing_drc_errors": int(routing_drc_errors),
        "routing_drc_breakdown": dict(sorted(routing_type_counts.items())),
        "drc_warnings": int(sev_counts.get("warning", 0)),
        "drc_exclusions": int(sev_counts.get("exclusion", 0)),
        "drc_total_violations": len(violations),
        "drc_violation_breakdown": dict(sorted(type_counts.items())),
        "unconnected_items": unconnected_count,
        "completion_rate": round(completion_rate, 6),
        "kicad_version": data.get("kicad_version", ""),
    }


def evaluate_kicad_board(
    pcb_path: Path,
    out_dir: Path,
    timeout_sec: int = 180,
    max_passes: int = 20,
    freerouting_jar: Optional[Path] = None,
    skip_routing: bool = False,
    fr_postroute_threads: Optional[int] = None,
) -> Dict[str, Any]:
    if not pcb_path.is_file():
        raise FileNotFoundError(f"Input PCB not found: {pcb_path}")

    t_start = time.perf_counter()
    out_dir.mkdir(parents=True, exist_ok=True)
    kicad_py, kicad_cli = find_kicad_tools()

    timings: Dict[str, float] = {
        "dsn_export": 0.0,
        "freerouting": 0.0,
        "ses_import": 0.0,
        "drc": 0.0,
        "metrics_extract": 0.0,
        "total": 0.0,
    }

    metrics: Dict[str, Any] = {
        "status": "ok",
        "message": "",
        "input_pcb": str(pcb_path.resolve()),
        "target_pcb": "",
        "skip_routing": skip_routing,
        "max_passes": max_passes,
        "timeout_sec": timeout_sec,
        "freerouting_jar": None,
        "copied_companion_files": [],
        "timings_sec": timings,
    }

    # Copy .kicad_pro / .kicad_dru if present
    target_stem = "routed" if not skip_routing else pcb_path.stem
    metrics["copied_companion_files"] = _copy_companion_files(pcb_path, out_dir, target_stem=target_stem)

    if skip_routing:
        # Stage a working copy inside out_dir so kicad-cli does not drop .kicad_prl/.kicad_pro into source dir
        staged_pcb = (out_dir / pcb_path.name).resolve()
        if staged_pcb != pcb_path.resolve():
            shutil.copy2(pcb_path, staged_pcb)
        target_pcb = staged_pcb
    else:
        target_pcb = pcb_path.resolve()

    if not skip_routing:
        jar_path = resolve_freerouting_jar(freerouting_jar)
        if jar_path is None:
            metrics["status"] = "error"
            metrics["message"] = (
                "FreeRouting JAR not found. Pass --freerouting-jar, set FREEROUTING_JAR, "
                "or place freerouting-*.jar in tools/bin/."
            )
            timings["total"] = round(time.perf_counter() - t_start, 4)
            (out_dir / "metrics.json").write_text(json.dumps(metrics, indent=2), encoding="utf-8")
            return metrics

        metrics["freerouting_jar"] = str(jar_path.resolve())
        eff_mt = fr_postroute_threads
        if eff_mt is None and _is_freerouting_v1_7(jar_path):
            eff_mt = 0
        metrics["fr_postroute_threads"] = eff_mt if (eff_mt is not None and eff_mt >= 0) else None
        dsn_path = out_dir / "board.dsn"
        ses_path = out_dir / "board.ses"
        routed_pcb = out_dir / "routed.kicad_pcb"
        fr_log_path = out_dir / "freerouting.log"

        # 2a. Export Specctra DSN
        t0 = time.perf_counter()
        try:
            dsn_res = _run_kicad_worker(
                kicad_py,
                "export_dsn",
                {"pcb_path": str(pcb_path.resolve()), "dsn_path": str(dsn_path.resolve())},
            )
        except Exception as exc:  # noqa: BLE001
            timings["dsn_export"] = round(time.perf_counter() - t0, 4)
            timings["total"] = round(time.perf_counter() - t_start, 4)
            metrics["status"] = "dsn_export_failed"
            metrics["message"] = str(exc)
            (out_dir / "metrics.json").write_text(json.dumps(metrics, indent=2), encoding="utf-8")
            return metrics
        timings["dsn_export"] = round(time.perf_counter() - t0, 4)

        if not dsn_res.get("ok") or not dsn_path.is_file():
            timings["total"] = round(time.perf_counter() - t_start, 4)
            metrics["status"] = "dsn_export_failed"
            metrics["message"] = "pcbnew.ExportSpecctraDSN returned False or did not produce board.dsn."
            (out_dir / "metrics.json").write_text(json.dumps(metrics, indent=2), encoding="utf-8")
            return metrics

        # 2b. Run FreeRouting
        fr_status, fr_elapsed, fr_msg = _run_freerouting(
            jar_path=jar_path,
            dsn_path=dsn_path.resolve(),
            ses_path=ses_path.resolve(),
            max_passes=max_passes,
            timeout_sec=timeout_sec,
            log_path=fr_log_path,
            postroute_threads=fr_postroute_threads,
        )
        timings["freerouting"] = round(fr_elapsed, 4)

        if fr_status != "ok":
            timings["total"] = round(time.perf_counter() - t_start, 4)
            metrics["status"] = fr_status
            metrics["message"] = fr_msg
            (out_dir / "metrics.json").write_text(json.dumps(metrics, indent=2), encoding="utf-8")
            return metrics

        # 2c. Import Specctra SES
        t0 = time.perf_counter()
        try:
            ses_res = _run_kicad_worker(
                kicad_py,
                "import_ses",
                {
                    "pcb_path": str(pcb_path.resolve()),
                    "ses_path": str(ses_path.resolve()),
                    "routed_pcb_path": str(routed_pcb.resolve()),
                },
            )
        except Exception as exc:  # noqa: BLE001
            timings["ses_import"] = round(time.perf_counter() - t0, 4)
            timings["total"] = round(time.perf_counter() - t_start, 4)
            metrics["status"] = "ses_import_failed"
            metrics["message"] = str(exc)
            (out_dir / "metrics.json").write_text(json.dumps(metrics, indent=2), encoding="utf-8")
            return metrics
        timings["ses_import"] = round(time.perf_counter() - t0, 4)

        if not ses_res.get("ok") or not routed_pcb.is_file():
            timings["total"] = round(time.perf_counter() - t_start, 4)
            metrics["status"] = "ses_import_failed"
            metrics["message"] = "pcbnew.ImportSpecctraSES failed to import board.ses."
            (out_dir / "metrics.json").write_text(json.dumps(metrics, indent=2), encoding="utf-8")
            return metrics

        target_pcb = routed_pcb.resolve()

    metrics["target_pcb"] = str(target_pcb)

    # 3. Run KiCad 10.0 DRC
    drc_json_path = out_dir / "drc.json"
    t0 = time.perf_counter()
    drc_cmd = [
        str(kicad_cli),
        "pcb",
        "drc",
        "--format",
        "json",
        "--refill-zones",
        "--severity-all",
        "--output",
        str(drc_json_path.resolve()),
        str(target_pcb),
    ]
    drc_proc = subprocess.run(drc_cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    timings["drc"] = round(time.perf_counter() - t0, 4)

    if drc_proc.returncode != 0 or not drc_json_path.is_file():
        timings["total"] = round(time.perf_counter() - t_start, 4)
        metrics["status"] = "drc_failed"
        metrics["message"] = f"kicad-cli pcb drc failed (rc={drc_proc.returncode}): {drc_proc.stderr or drc_proc.stdout}"
        (out_dir / "metrics.json").write_text(json.dumps(metrics, indent=2), encoding="utf-8")
        return metrics

    # 4. Extract physical PCB metrics via KiCad pcbnew
    t0 = time.perf_counter()
    phys = _run_kicad_worker(kicad_py, "extract_metrics", {"pcb_path": str(target_pcb)})
    timings["metrics_extract"] = round(time.perf_counter() - t0, 4)

    # 5. Parse DRC JSON & compute completion rate
    drc_stats = _parse_drc_json(drc_json_path, total_ratsnest_edges=int(phys["total_ratsnest_edges"]))

    metrics.update(phys)
    metrics.update(drc_stats)
    metrics["message"] = "Evaluation completed successfully."
    timings["total"] = round(time.perf_counter() - t_start, 4)

    (out_dir / "metrics.json").write_text(json.dumps(metrics, indent=2, ensure_ascii=False), encoding="utf-8")
    return metrics


def main() -> int:
    parser = argparse.ArgumentParser(description="External FreeRouting + KiCad 10 DRC evaluator for a .kicad_pcb.")
    parser.add_argument("--pcb", type=Path, help="Input .kicad_pcb file path.")
    parser.add_argument("--out-dir", "-o", type=Path, help="Output directory for DSN/SES/DRC/metrics.json.")
    parser.add_argument("--timeout", type=int, default=180, help="FreeRouting timeout in seconds (default: 180).")
    parser.add_argument("--max-passes", type=int, default=20, help="FreeRouting max autorouter passes (default: 20).")
    parser.add_argument(
        "--freerouting-jar",
        type=Path,
        default=None,
        help="Optional path to FreeRouting JAR (overrides FREEROUTING_JAR and tools/bin/).",
    )
    parser.add_argument(
        "--fr-postroute-threads",
        type=int,
        default=None,
        help="FreeRouting route optimization thread count (-mt). Defaults to 0 for FreeRouting 1.7.x; pass -1 to omit -mt.",
    )
    parser.add_argument(
        "--skip-routing",
        action="store_true",
        help="Skip DSN/FreeRouting/SES and directly run DRC & metrics on the input PCB.",
    )
    parser.add_argument(
        "--_kicad-worker",
        nargs=3,
        metavar=("ACTION", "REQ_JSON", "RES_JSON"),
        default=None,
        help=argparse.SUPPRESS,
    )
    args = parser.parse_args()

    if args._kicad_worker is not None:
        return _kicad_worker(args._kicad_worker[0], Path(args._kicad_worker[1]), Path(args._kicad_worker[2]))

    if not (args.pcb and args.out_dir):
        parser.error("--pcb and --out-dir are required.")

    metrics = evaluate_kicad_board(
        pcb_path=args.pcb,
        out_dir=args.out_dir,
        timeout_sec=args.timeout,
        max_passes=args.max_passes,
        freerouting_jar=args.freerouting_jar,
        skip_routing=args.skip_routing,
        fr_postroute_threads=args.fr_postroute_threads,
    )

    print(json.dumps(metrics, indent=2, ensure_ascii=False))
    return 0 if metrics["status"] == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
