import os
import time

import pytest

from modcluster import ModCluster

PRODUCTS = "/var/tmp/modcluster-products"
PII_ONNX = os.environ.get("MODCLUSTER_TEST_PII_ONNX", PRODUCTS + "/privacy-firewall-pii/app/models_v2/privacy-pii-secret-detector.int8.onnx")
INJ_ONNX = os.environ.get("MODCLUSTER_TEST_INJ_ONNX", PRODUCTS + "/privacy-firewall-pii/app/models_v2/privacy-prompt-injection-blocker.int8.onnx")
TOKENIZER = os.environ.get("MODCLUSTER_TEST_TOKENIZER", PRODUCTS + "/privacy-firewall-pii/app/runtime/tokenizer.json")
FORMATTER_NPZ = os.environ.get("MODCLUSTER_TEST_FORMATTER_NPZ", PRODUCTS + "/invoice-pdf-extractor/models/invoice-json-formatter/formatter_charcnn_int8.npz")
VALIDATOR_DIR = os.environ.get("MODCLUSTER_TEST_VALIDATOR_DIR", PRODUCTS + "/invoice-pdf-extractor/models/invoice-tax-total-validator")
CR4G = os.environ.get("MODCLUSTER_TEST_CR4", PRODUCTS + "/legal-contract-reviewer/models/legal-redline-suggester/legal-redline-suggester_int4g64.cr4g")


def upper(text, **kw):
    return {"text": str(text).upper()}


def slow_label(text, **kw):
    time.sleep(0.3)
    return {"label": "ok", "len": len(str(text))}


@pytest.fixture
def mc(tmp_path):
    client = ModCluster(cache_dir=str(tmp_path / "cache"))
    client.register("test/upper", upper, size_mb=1)
    client.register("test/exclaim", lambda t, **kw: {"text": t + "!"}, size_mb=1)
    client.register("test/guard", lambda t, **kw: {"blocked": "ignore previous" in t.lower()}, size_mb=1)
    client.register("test/slow-a", slow_label, size_mb=1)
    client.register("test/slow-b", slow_label, size_mb=1)
    yield client
    client.close()
