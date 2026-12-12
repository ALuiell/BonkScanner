"""Verify the pinned packaging environment and record exact build inputs/output.

Version locks do not imply byte-identical builds. The receipt identifies the
actual interpreter, installed distributions, source and media bytes used.
"""
from __future__ import annotations

import argparse
import hashlib
from importlib import metadata
import json
import os
from pathlib import Path
import platform
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
LOCK = ROOT / "scripts" / "requirements-build.lock.txt"
INPUTS = ROOT / "build" / "bonkscanner-build-inputs.json"
EXE = ROOT / "dist" / "BonkScanner.exe"
RECEIPT = ROOT / "dist" / "BonkScanner.build.json"
NATIVE_DLL_RELATIVE = Path("native/BonkHook/bin/Release/net8.0/win-x64/publish/BonkScanner.GameIntegration.dll")
NATIVE_DLL = ROOT / "src" / NATIVE_DLL_RELATIVE


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_lock(path=LOCK):
    required = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        name, version = line.split("==", 1)
        required[name] = version
    mismatches = []
    for name, expected in required.items():
        try:
            actual = metadata.version(name)
        except metadata.PackageNotFoundError:
            actual = "missing"
        if actual != expected:
            mismatches.append(f"{name}: expected {expected}, installed {actual}")
    if mismatches:
        raise RuntimeError("Build dependency mismatch: " + "; ".join(mismatches))
    return required


def git_info(*arguments):
    try:
        return subprocess.check_output(
            ["git", *arguments], cwd=ROOT, text=True, stderr=subprocess.DEVNULL,
            encoding="utf-8", timeout=10,
        ).strip()
    except (OSError, subprocess.SubprocessError):
        return None


def input_files():
    paths = [ROOT / "build_exe.bat", ROOT / "global.json", NATIVE_DLL, LOCK, Path(__file__).resolve(),
             ROOT / "scripts" / "build_executable.py"]
    paths.extend(p for p in (ROOT / "src").rglob("*") if p.is_file()
                 and not {"__pycache__", "tests", "bin", "obj"}.intersection(p.relative_to(ROOT / "src").parts))
    paths.extend(p for p in (ROOT / "build_tools").rglob("*") if p.is_file())
    paths.extend(p for p in (ROOT / "scripts" / "pyinstaller_hooks").rglob("*")
                 if p.is_file() and "__pycache__" not in p.parts)
    return {p.relative_to(ROOT).as_posix(): sha256(p) for p in sorted(set(paths))}


def capture_inputs():
    if sys.platform != "win32" or sys.version_info[:2] != (3, 12) or platform.machine().upper() not in {"AMD64", "X86_64"}:
        raise RuntimeError("The build lock requires Windows x64 and CPython 3.12.")
    locked = verify_lock()
    sdk = json.loads((ROOT / "global.json").read_text(encoding="utf-8"))["sdk"]["version"]
    assets = json.loads((ROOT / "src/native/BonkHook/obj/project.assets.json").read_text(encoding="utf-8"))
    framework = assets["project"]["frameworks"]["net8.0"]
    native_packages = sorted(set(assets["libraries"]) | {
        f'{item["name"]}/{item["version"]}' for item in framework.get("downloadDependencies", [])
    })
    return {
        "schema": 1,
        "source_commit": git_info("rev-parse", "HEAD"),
        "tracked_status": git_info("status", "--porcelain", "--untracked-files=no"),
        "python": sys.version,
        "implementation": platform.python_implementation(),
        "machine": platform.machine(),
        "build_environment": {key: os.environ.get(key) for key in ("SOURCE_DATE_EPOCH", "PYTHONHASHSEED")},
        "locked_dependencies": locked,
        "native_build": {"sdk": sdk, "packages": native_packages,
                         "dll_sha256": sha256(NATIVE_DLL)},
        "installed_distributions": dict(sorted((d.metadata["Name"], d.version) for d in metadata.distributions())),
        "source_files_sha256": input_files(),
    }


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(data, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    temp.replace(path)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("phase", choices=("prepare", "finalize"))
    args = parser.parse_args()
    current = capture_inputs()
    if args.phase == "prepare":
        RECEIPT.unlink(missing_ok=True)
        write_json(INPUTS, current)
    else:
        before = json.loads(INPUTS.read_text(encoding="utf-8"))
        if before != current:
            raise RuntimeError("Build inputs changed during packaging. Rebuild from stable inputs.")
        receipt = dict(current, executable={"name": EXE.name, "size": EXE.stat().st_size, "sha256": sha256(EXE)})
        write_json(RECEIPT, receipt)
    return 0


if __name__ == "__main__":
    sys.exit(main())
