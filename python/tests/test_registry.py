import json
import os
import re

import pytest

import modcluster
from modcluster import Registry, UnknownModelError
from modcluster.registry import BACKENDS, STATUSES

CORE_REGISTRY = os.path.join(os.path.dirname(__file__), "..", "..", "core", "registry", "models.json")


def test_registry_loads_and_is_well_formed():
    reg = Registry.load()
    assert len(reg) >= 30
    for spec in reg.list():
        assert re.fullmatch(r"[a-z0-9-]+/[a-z0-9-]+", spec["id"]), spec["id"]
        assert spec["status"] in STATUSES
        assert spec["backend"] in BACKENDS
        assert spec["architecture"]
        assert "\u2014" not in json.dumps(spec)
        if spec["status"] == "ready":
            assert spec["hf"] and spec["hf"]["repo"] and spec["files"]


def test_expected_suites_and_models_present():
    reg = Registry.load()
    for mid in ["privacy/pii-detector", "privacy/pii-redactor", "privacy/prompt-injection", "privacy/dlp-classifier",
                "legal/clause-classifier", "legal/risk-flagger", "legal/redline-suggester", "code-review/js-injection-eval",
                "support/intent", "iac/terraform-security", "secops/alert-deduplicator", "invoice/json-formatter", "audio/offline-asr"]:
        assert mid in reg
    assert {"privacy", "legal", "code-review", "support", "iac", "secops", "invoice", "audio"} <= set(reg.suites())


def test_unknown_model_suggests_close_ids():
    with pytest.raises(UnknownModelError) as e:
        Registry.load().get("privacy/pii-detectr")
    assert "privacy/pii-detector" in str(e.value)


def test_filtering(mc):
    privacy = mc.list_models(suite="privacy")
    assert privacy and all(m["suite"] == "privacy" for m in privacy)
    assert all(m["status"] == "private" for m in mc.list_models(status="private"))
    assert any(m["id"] == "test/upper" for m in mc.list_models(suite="test"))


@pytest.mark.skipif(not os.path.isfile(CORE_REGISTRY), reason="not running inside the monorepo")
def test_packaged_registry_matches_core():
    with open(CORE_REGISTRY) as a, open(os.path.join(os.path.dirname(modcluster.__file__), "data", "models.json")) as b:
        assert json.load(a) == json.load(b)


def test_every_model_documents_input_and_examples():
    for spec in Registry.load().list():
        assert spec["input_format"], spec["id"]
        assert "example_input" in spec and "example_output" in spec and spec["output_format"], spec["id"]
        if spec["status"] == "in-progress":
            assert spec["example_output"] is None and spec["output_format"].startswith("planned"), spec["id"]


def test_info_returns_metadata(mc):
    info = mc.info("privacy/prompt-injection")
    for key in ("architecture", "size_mb", "input_format", "example_input", "output_format", "example_output", "status"):
        assert key in info
    assert info["example_output"]["label"] == "INJECTION"
    assert mc.info("invoice/json-formatter")["example_output"] == {"dayfirst": True, "thousands3": False, "currency": "EUR"}
