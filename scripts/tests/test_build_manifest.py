import hashlib
import importlib.util
import json
from pathlib import Path
import sys
import pytest

SPEC = importlib.util.spec_from_file_location("build_manifest", Path(__file__).resolve().parents[1] / "build_manifest.py")
manifest = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(manifest)


def test_lock_rejects_version_drift(tmp_path, monkeypatch):
    lock = tmp_path / "lock.txt"
    lock.write_text("example==1.0\n", encoding="utf-8")
    monkeypatch.setattr(manifest.metadata, "version", lambda name: "2.0")
    with pytest.raises(RuntimeError, match="Build dependency mismatch"):
        manifest.verify_lock(lock)


def test_receipt_and_input_drift(tmp_path, monkeypatch):
    inputs = tmp_path / "inputs.json"
    receipt = tmp_path / "receipt.json"
    exe = tmp_path / "fixture.bin"
    payload = b"packaging test fixture"
    exe.write_bytes(payload)
    current = {"schema": 1, "source_commit": "fixture"}
    monkeypatch.setattr(manifest, "INPUTS", inputs)
    monkeypatch.setattr(manifest, "RECEIPT", receipt)
    monkeypatch.setattr(manifest, "EXE", exe)
    monkeypatch.setattr(manifest, "capture_inputs", lambda: dict(current))
    monkeypatch.setattr(sys, "argv", ["build_manifest", "prepare"])
    receipt.write_text("old receipt", encoding="utf-8")
    assert manifest.main() == 0
    assert not receipt.exists()
    monkeypatch.setattr(sys, "argv", ["build_manifest", "finalize"])
    current["source_commit"] = "changed"
    with pytest.raises(RuntimeError, match="Build inputs changed"):
        manifest.main()
    assert not receipt.exists()
    current["source_commit"] = "fixture"
    assert manifest.main() == 0
    result = json.loads(receipt.read_text(encoding="utf-8"))
    assert result["executable"]["sha256"] == hashlib.sha256(payload).hexdigest()
    assert result["executable"]["size"] == len(payload)
