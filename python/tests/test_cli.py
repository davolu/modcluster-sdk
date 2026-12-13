import json
import os
import subprocess
import sys

import pytest

from conftest import PII_ONNX


def cli(*args, **kw):
    return subprocess.run([sys.executable, "-m", "modcluster", *args], capture_output=True, text=True, timeout=120, **kw)


def test_models_table_and_json():
    r = cli("models", "--suite", "privacy")
    assert r.returncode == 0, r.stderr
    assert "privacy/pii-detector" in r.stdout and "legal/" not in r.stdout
    r = cli("models", "--json", "--status", "private")
    data = json.loads(r.stdout)
    assert data and all(m["status"] == "private" for m in data)


def test_info_human_readable():
    r = cli("info", "privacy/pii-detector")
    assert r.returncode == 0, r.stderr
    for field in ("Architecture:", "Size:", "Input format:", "Example input:", "Example output:", "2.58 MB", "BiLSTM", "[SSN_1]"):
        assert field in r.stdout, field
    r = cli("info", "legal/clause-classifier")
    assert r.returncode == 0 and "not available until the weights are released" in r.stdout


def test_info_json_and_unknown_model():
    r = cli("info", "legal/redline-suggester", "--json")
    data = json.loads(r.stdout)
    assert data["backend"] == "cr4" and data["input_format"] and "example_input" in data
    r = cli("run", "nope/model", "x")
    assert r.returncode == 2 and "Unknown model" in r.stderr


def test_run_in_progress_model_fails_cleanly(tmp_path):
    r = cli("run", "legal/clause-classifier", "x", "--cache-dir", str(tmp_path))
    assert r.returncode == 2 and "in-progress" in r.stderr


@pytest.mark.skipif(not os.path.isfile(PII_ONNX), reason="int8 PII detector weights not available")
def test_run_real_model_and_file_input(tmp_path):
    pytest.importorskip("onnxruntime")
    r = cli("run", "privacy/pii-detector", "My SSN is 123-45-6789", "--local", "privacy/pii-detector=" + PII_ONNX)
    assert r.returncode == 0, r.stderr
    assert any(e["type"] == "SSN" for e in json.loads(r.stdout)["entities"])
    f = tmp_path / "note.txt"
    f.write_text("Call me on 415-555-0192 about the invoice.")
    r = cli("run", "--models", "privacy/pii-detector", str(f), "--local", "privacy/pii-detector=" + PII_ONNX)
    assert r.returncode == 0, r.stderr
    assert "[PHONE_1]" in json.loads(r.stdout)["privacy/pii-detector"]["redacted_text"]
