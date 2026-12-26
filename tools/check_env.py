#!/usr/bin/env python3
"""Environment checker for Phase 6.1 (Real PCB Benchmark & External Validation Pipeline).

Checks:
1. KiCad installation (`KICAD_BIN` env var or `C:\\Program Files\\KiCad\\*\\bin`, highest version first)
   and `kicad-cli --version`.
2. KiCad bundled `python.exe` + `pcbnew` SWIG bindings (`pcbnew.Version()`).
3. `java -version` availability and FreeRouting JARs in `FREEROUTING_JAR` or `tools/bin/`.
4. `.gitignore` rules covering `tools/bin/` and `benchmarks/real/tmp/`.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path
from typing import List, Optional, Tuple


REPO_ROOT = Path(__file__).resolve().parent.parent


def _version_key(name: str) -> Tuple[int, ...]:
    nums = [int(x) for x in re.findall(r"\d+", name)]
    return tuple(nums) if nums else (0,)


def find_kicad_bin() -> Optional[Path]:
    """Locate KiCad bin directory.

    Priority:
    1. Environment variable `KICAD_BIN`
    2. Highest version directory matching `C:\\Program Files\\KiCad\\*\\bin`
    """
    env_bin = os.environ.get("KICAD_BIN", "").strip()
    if env_bin:
        p = Path(env_bin)
        if p.is_dir():
            return p

    base = Path(r"C:\Program Files\KiCad")
    if base.is_dir():
        candidates: List[Tuple[Tuple[int, ...], Path]] = []
        for child in base.iterdir():
            bin_dir = child / "bin"
            if child.is_dir() and bin_dir.is_dir():
                candidates.append((_version_key(child.name), bin_dir))
        if candidates:
            candidates.sort(key=lambda item: item[0], reverse=True)
            return candidates[0][1]

    return None


def _run_cmd(cmd: List[str], timeout: int = 30) -> Tuple[int, str, str]:
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            encoding="utf-8",
            errors="replace",
        )
        return proc.returncode, proc.stdout.strip(), proc.stderr.strip()
    except FileNotFoundError as exc:
        return 127, "", str(exc)
    except subprocess.TimeoutExpired as exc:
        return 124, "", f"Timeout after {timeout}s: {exc}"


def check_kicad(kicad_bin: Optional[Path]) -> bool:
    print("=== 1. KiCad CLI & pcbnew SWIG ===")
    if kicad_bin is None:
        print("[FAIL] KiCad bin directory not found (checked KICAD_BIN and C:\\Program Files\\KiCad\\*\\bin).")
        return False

    print(f"[OK]   KiCad bin directory: {kicad_bin}")
    cli_exe = kicad_bin / "kicad-cli.exe"
    if not cli_exe.exists():
        cli_exe = kicad_bin / "kicad-cli"

    ok = True
    if not cli_exe.exists():
        print(f"[FAIL] kicad-cli not found in {kicad_bin}")
        ok = False
    else:
        rc, out, err = _run_cmd([str(cli_exe), "--version"])
        if rc == 0:
            print(f"[OK]   kicad-cli --version: {out}")
        else:
            print(f"[FAIL] kicad-cli --version failed (rc={rc}): {err or out}")
            ok = False

    py_exe = kicad_bin / "python.exe"
    if not py_exe.exists():
        py_exe = kicad_bin / "python"

    if not py_exe.exists():
        print(f"[FAIL] KiCad bundled python not found in {kicad_bin}")
        ok = False
    else:
        rc, out, err = _run_cmd(
            [str(py_exe), "-W", "ignore", "-c", "import pcbnew; print(pcbnew.Version())"]
        )
        if rc == 0 and out:
            last_line = out.splitlines()[-1].strip()
            print(f"[OK]   KiCad python pcbnew.Version(): {last_line} ({py_exe})")
        else:
            print(f"[FAIL] KiCad python pcbnew check failed (rc={rc}): {err or out}")
            ok = False

    return ok


def check_java_and_freerouting() -> bool:
    print("\n=== 2. Java & FreeRouting JAR ===")
    ok = True
    rc, out, err = _run_cmd(["java", "-version"])
    # `java -version` typically prints to stderr
    version_text = err or out
    if rc == 0 and version_text:
        first_line = version_text.splitlines()[0].strip()
        print(f"[OK]   java -version: {first_line}")
    else:
        print(f"[FAIL] java -version unavailable (rc={rc}): {version_text}")
        ok = False

    jars: List[Path] = []
    env_jar = os.environ.get("FREEROUTING_JAR", "").strip()
    if env_jar:
        p = Path(env_jar)
        if p.is_file():
            jars.append(p)
            print(f"[OK]   FREEROUTING_JAR env: {p}")
        else:
            print(f"[WARN] FREEROUTING_JAR env is set but file not found: {p}")

    tools_bin = REPO_ROOT / "tools" / "bin"
    if tools_bin.is_dir():
        found_in_bin = sorted(tools_bin.glob("*.jar"))
        for j in found_in_bin:
            if j not in jars:
                jars.append(j)
    else:
        print(f"[INFO] tools/bin/ does not exist yet: {tools_bin}")

    if jars:
        print(f"[OK]   FreeRouting JAR(s) found ({len(jars)}):")
        for j in jars:
            size_mb = j.stat().st_size / (1024 * 1024)
            print(f"       - {j} ({size_mb:.2f} MB)")
    else:
        print("[WARN] No FreeRouting JAR found in FREEROUTING_JAR or tools/bin/.")
        print("       (Place freerouting-*.jar in tools/bin/ or set FREEROUTING_JAR before routing verification.)")

    return ok


def check_gitignore() -> bool:
    print("\n=== 3. .gitignore Rules ===")
    gitignore_path = REPO_ROOT / ".gitignore"
    required = ["tools/bin/", "benchmarks/real/tmp/"]

    if not gitignore_path.is_file():
        print(f"[FAIL] .gitignore not found at {gitignore_path}")
        return False

    lines = [
        line.strip()
        for line in gitignore_path.read_text(encoding="utf-8", errors="replace").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    normalized = {line.lstrip("/") for line in lines}

    ok = True
    for rule in required:
        variants = {rule, rule.rstrip("/")}
        if normalized & variants:
            print(f"[OK]   .gitignore covers: {rule}")
        else:
            print(f"[FAIL] .gitignore missing rule: {rule}")
            ok = False

    return ok


def main() -> int:
    kicad_bin = find_kicad_bin()
    ok_kicad = check_kicad(kicad_bin)
    ok_java = check_java_and_freerouting()
    ok_gitignore = check_gitignore()

    print("\n=== Summary ===")
    all_ok = ok_kicad and ok_java and ok_gitignore
    print(f"KiCad + pcbnew : {'PASS' if ok_kicad else 'FAIL'}")
    print(f"Java           : {'PASS' if ok_java else 'FAIL'}")
    print(f".gitignore     : {'PASS' if ok_gitignore else 'FAIL'}")
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
