"""Build the locked Windows executable and verify packaged inputs."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import subprocess
import sys

import build_manifest as manifest


def verify_archive(exe, source_media, native_dll=manifest.NATIVE_DLL):
    from PyInstaller.archive.readers import CArchiveReader

    archive = CArchiveReader(str(exe))
    files = {name.replace("\\", "/"): name for name in archive.toc}
    expected = {
        "media/" + path.relative_to(source_media).as_posix(): path
        for path in source_media.rglob("*") if path.is_file()
    }
    for name, path in expected.items():
        if name not in files:
            raise RuntimeError(f"Packaged asset missing: {name}")
        if hashlib.sha256(archive.extract(files[name])).hexdigest() != manifest.sha256(path):
            raise RuntimeError(f"Packaged asset differs: {name}")
    native_name = manifest.NATIVE_DLL_RELATIVE.as_posix()
    if native_name not in files:
        raise RuntimeError(f"Packaged native DLL missing: {native_name}")
    native_hash = hashlib.sha256(archive.extract(files[native_name])).hexdigest()
    if native_hash != manifest.sha256(native_dll):
        raise RuntimeError(f"Packaged native DLL differs: {native_name}")
    license_name = "native/BonkHook/MINHOOK_LICENSE.txt"
    license_path = manifest.ROOT / "src" / license_name
    if license_name not in files or hashlib.sha256(archive.extract(files[license_name])).hexdigest() != manifest.sha256(license_path):
        raise RuntimeError("Packaged MinHook license missing or differs")
    pyz_names = [name for name, entry in archive.toc.items() if entry[-1] == "z"]
    if len(pyz_names) != 1:
        raise RuntimeError("Expected exactly one Python module archive.")
    modules = archive.open_embedded_archive(pyz_names[0]).toc
    required = (
        "app.vod_capture", "app.prepared_recording", "core.append_history",
        "projections.live_recording", "projections.powerup_history",
        "infra.vod_storage", "ui.tabs.player_stats.recordings",
        "ui.tabs.compare_runs.timeline",
        "app.player_sample_worker", "infra.restartable_worker",
        "infra.recording_recovery", "infra.recording_disk",
        "infra.hook_loader", "infra.hook_run_control",
    )
    missing = [name for name in required if name not in modules]
    if missing:
        raise RuntimeError("Packaged module missing: " + ", ".join(missing))
    native_worker_support = tuple(name for name in files
                                  if name.rsplit("/", 1)[-1].lower() == "win32job.pyd")
    if not native_worker_support:
        raise RuntimeError("Packaged Windows job-object dependency is missing.")
    return {"media_files": len(expected), "required_modules": list(required),
            "python_archive_modules": len(modules),
            "native_worker_support": list(native_worker_support),
            "native_dll": {"path": native_name, "sha256": native_hash}}


def main():
    root = manifest.ROOT
    epoch = manifest.git_info("show", "-s", "--format=%ct", "HEAD")
    if epoch is None or not epoch.isdigit():
        raise RuntimeError("A Git commit timestamp is required for a reproducible build.")
    os.environ["SOURCE_DATE_EPOCH"] = epoch
    os.environ["PYTHONHASHSEED"] = "0"
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    os.environ["PYINSTALLER_CONFIG_DIR"] = str(root / "build" / ".pyinstaller-cache")
    manifest.RECEIPT.unlink(missing_ok=True)
    subprocess.run([os.environ.get("COMSPEC", "cmd.exe"), "/d", "/c",
                    str(root / "build_tools" / "build_native_hook.bat"), "--if-needed"],
                   cwd=root, check=True)
    before = manifest.capture_inputs()
    manifest.write_json(manifest.INPUTS, before)
    env = os.environ.copy()
    system_root = Path(env["SYSTEMROOT"])
    env["PATH"] = os.pathsep.join(map(str, (
        Path(sys.executable).parent, system_root / "System32",
        system_root, system_root / "System32" / "Wbem",
    )))
    # Ignore unrelated imports or Python paths inherited from a QA shell.
    env.pop("PYTHONPATH", None)
    env.pop("PYTHONHOME", None)
    command = [
        sys.executable, "-B", "-m", "PyInstaller",
        "--clean", "--noupx", "--noconfirm", "--noconsole", "--onefile",
        "--paths=src", "--additional-hooks-dir=scripts/pyinstaller_hooks",
        "--icon=src/media/bonkscanner_icon.ico", "--name=BonkScanner",
        "--hidden-import", "unicodedata", "--hidden-import", "win32cred",
        "--hidden-import", "win32timezone", "--hidden-import", "keyring",
        "--add-data", "src/media;media",
        "--add-data", f"{manifest.NATIVE_DLL};{manifest.NATIVE_DLL_RELATIVE.parent.as_posix()}",
        "--add-data", "src/native/BonkHook/MINHOOK_LICENSE.txt;native/BonkHook",
        "src/main.py",
    ]
    subprocess.run(command, cwd=root, env=env, check=True)
    after = manifest.capture_inputs()
    if before != after:
        raise RuntimeError("Build inputs changed during packaging.")
    checks = verify_archive(manifest.EXE, root / "src" / "media")
    receipt = dict(after, archive_checks=checks, executable={
        "name": manifest.EXE.name, "size": manifest.EXE.stat().st_size,
        "sha256": manifest.sha256(manifest.EXE)})
    manifest.write_json(manifest.RECEIPT, receipt)
    print("Verified build:", receipt["executable"]["sha256"])
    print("Media files verified:", checks["media_files"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
