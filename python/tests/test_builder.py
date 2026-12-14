"""Tests for the Next.js App Builder runner (modcluster.builder). The full build is opt-in:
set MODCLUSTER_BUILDER_E2E=1 (and MODCLUSTER_API_KEY, or MODCLUSTER_LOCAL_MODELS with the 9 nextjs models)."""
import json
import os
import subprocess
import sys

import pytest

import modcluster as mc
from modcluster.builder import BUILDER_MODELS, BuildError
from modcluster.builder import assemble as A
from modcluster.builder import fix as F
from modcluster.builder import project as P
from modcluster.builder import runtime as RT
from modcluster.builder import spec as S
from modcluster.builder.dsl import from_dsl
from modcluster.builder.router import Router

PLAN = """title: gym workout log
auth: no
entity: workout
- name: string
- date: date
- notes: text optional
entity: exercise
- name: string
- muscle group: enum chest, back, legs
- weight: float
- workout: ref workout
"""


def _spec():
    raw = from_dsl(PLAN)
    return S.normalize({"title": raw["title"], "auth": raw["auth"],
                        "entities": [{"entity": e["entity"], "fields": e["fields"], "parents": e["parents"]} for e in raw["entities"]]})


def test_registry_has_the_nine_builder_models_with_files_and_sha256():
    reg = mc.Registry.load()
    assert len(BUILDER_MODELS) == 9
    for mid in BUILDER_MODELS:
        spec = reg.get(mid)
        assert spec["suite"] == "nextjs"
        assert spec["files"][0].endswith("_int4g64.cr4g")
        assert "tokenizer.json" in spec["files"] and "ident_mask.u8" in spec["files"]
        assert set(spec["files"]) == set(spec["sha256"])
        assert all(len(h) == 64 for h in spec["sha256"].values())
    assert "router.json" in reg.get("nextjs/spec-planner")["files"]


def test_plan_parses_normalises_and_validates():
    spec = _spec()
    assert S.validate(spec) == []
    assert [e["model"] for e in spec["entities"]] == ["Workout", "Exercise"]
    ex = spec["entities"][1]
    assert ex["parents"][0]["fk"] == "workoutId"
    assert next(f for f in ex["fields"] if f["name"] == "muscleGroup")["const"] == "EXERCISE_MUSCLE_GROUP_OPTIONS"
    assert from_dsl("nothing useful here") is None


def test_units_and_prompts_cover_every_file():
    spec = _spec()
    units = S.units(spec)
    paths = {u["path"] for u in units}
    assert {"prisma/schema.prisma", "src/app/api/workouts/route.ts", "src/app/page.tsx", "src/components/ExerciseForm.tsx"} <= paths
    assert {u["specialist"] for u in units} == {"data", "api", "pages", "ui"}
    p = S.unit_prompt(spec, next(u for u in units if u["kind"] == "route"))
    assert p.startswith("// spec: ") and "// names: " in p and p.endswith("// file: src/app/api/workouts/route.ts\n")


def test_assemble_joins_blocks_and_adds_seed_and_config():
    spec = _spec()
    outs = {(u["path"], u.get("part")): "// %s %s\n" % (u["path"], u.get("part") or "") for u in S.units(spec)}
    files = A.assemble(spec, outs)
    assert files["prisma/schema.prisma"].startswith("generator client")
    assert "EXERCISE_MUSCLE_GROUP_OPTIONS" in files["src/lib/validators.ts"]
    assert "prisma.workout.create" in files["prisma/seed.mjs"]
    assert '"Gym Workout Log"' in files["src/lib/app-config.ts"]


def test_canon_consts_fixes_misspelt_enum_constants():
    out, fixed = S.canon_consts("x = EXERCISE_MUSCLEGROUP_OPTIONS", ["EXERCISE_MUSCLE_GROUP_OPTIONS"])
    assert out == "x = EXERCISE_MUSCLE_GROUP_OPTIONS" and fixed


def test_fixer_error_parsing_window_and_quickfix():
    log = "src/app/page.tsx(12,5): error TS2552: Cannot find name 'workuot'. Did you mean 'workout'?\n"
    err = F.first_error(log, "tsc")
    assert err["file"] == "src/app/page.tsx" and err["line"] == 12 and err["code"] == "TS2552"
    lines = ["l%d" % i for i in range(1, 40)]
    assert F.window(lines, err) == (4, 20)
    assert F.fixer_prompt("// names: x\n", "a.ts", err, lines, 4, 6).endswith("l4\nl5\nl6\n// fixed:\n")
    files = {"src/app/page.tsx": "\n" * 11 + "    workuot.id\n"}
    done = F.quickfix_did_you_mean(log, files)
    assert done and files["src/app/page.tsx"].split("\n")[11] == "    workout.id"
    perr = F.first_error("Error validating\n  -->  prisma/schema.prisma:14\nerror: Type X is unknown", "prisma")
    assert perr["file"] == "prisma/schema.prisma" and perr["line"] == 14


def test_router_scores_like_the_trained_classifier():
    data = {"format": "modcluster-router-v1", "ngram_range": [2, 4], "intercept": -1.0,
            "ngrams": [" a", "ap", "app", " (", "(f", "flo"], "idf": [1.0] * 6, "coef": [0.0, 0.0, 0.0, 3.0, 3.0, 3.0]}
    r = Router(data)
    assert r.route("an app")[0] == "planner"
    assert r.route("amount (float)")[0] == "extractor"
    path = os.environ.get("MODCLUSTER_ROUTER_JSON")
    if path:
        real = Router.load(path)
        assert real.route("A todo app")[0] == "planner"
        assert real.route("An invoice tracker with clients and invoices. Each invoice has amount (float), status (draft, sent, paid) "
                          "and a due date. Clients have name and email. Require login.")[0] == "extractor"


def test_missing_node_fails_with_a_clear_message(monkeypatch, tmp_path):
    monkeypatch.setattr(P.shutil, "which", lambda name: None)
    with pytest.raises(BuildError, match="needs Node.js 18.18"):
        mc.ModCluster(cache_dir=str(tmp_path), mode="local").build_app("A todo app", str(tmp_path / "app"))


def test_offline_without_cached_weights_fails_before_building(monkeypatch, tmp_path):
    monkeypatch.setattr(P, "check_toolchain", lambda: {"node": "node", "npm": "npm", "node_version": "v20.0.0"})
    monkeypatch.delenv("MODCLUSTER_LOCAL_MODELS", raising=False)
    client = mc.ModCluster(cache_dir=str(tmp_path), mode="local", offline=True, api_key="mc_test")
    events = []
    with pytest.raises(mc.ModelNotAvailableError, match="offline=True"):
        client.build_app("A todo app", str(tmp_path / "app"), on_event=events.append)
    assert events[0]["type"] == "start" and events[-1]["step"] == "download"


def test_make_app_refuses_a_non_empty_folder(tmp_path):
    tpl = tmp_path / "tpl"
    out = tmp_path / "out"
    out.mkdir()
    (out / "keep.txt").write_text("mine")
    with pytest.raises(BuildError, match="not empty"):
        P.make_app(str(out), str(tpl), {})


@pytest.mark.skipif(not RT._compilers(), reason="no C compiler")
def test_cr4gen_runtime_compiles(tmp_path, monkeypatch):
    monkeypatch.delenv("MODCLUSTER_CR4GEN", raising=False)
    monkeypatch.setenv("MODCLUSTER_CR4GEN_NO_BUNDLED", "1")      # exercise the compile-from-source fallback
    exe, compiled = RT.ensure_runtime(str(tmp_path))
    assert compiled and os.access(exe, os.X_OK)
    assert RT.ensure_runtime(str(tmp_path)) == (exe, False)
    r = subprocess.run([exe], capture_output=True, text=True)
    assert "usage: cr4gen" in r.stderr


def test_cli_build_is_registered():
    from modcluster.cli import build_parser
    args = build_parser().parse_args(["build", "A todo app", "--out", "./todo", "--json"])
    assert args.cmd == "build" and args.out == "./todo" and args.json


@pytest.mark.skipif(os.environ.get("MODCLUSTER_BUILDER_E2E") != "1", reason="set MODCLUSTER_BUILDER_E2E=1 to run a real build")
def test_end_to_end_build(tmp_path):
    out = tmp_path / "todo"
    r = subprocess.run([sys.executable, "-m", "modcluster", "build", "A todo app", "--out", str(out), "--json"],
                       capture_output=True, text=True, timeout=3600)
    events = [json.loads(l) for l in r.stdout.splitlines() if l.startswith("{")]
    report = events[-1]["report"]
    assert r.returncode == 0, r.stderr[-2000:]
    assert report["ok"] and (out / ".next").is_dir()
    assert any(e.get("step") == "verify" and e.get("name") == "next_build" and e.get("status") == "done" for e in events)


# ---- prebuilt runtime -------------------------------------------------------------------------------------------------------------

def _fake_bundle(tmp_path, monkeypatch, variants):
    """A fake runtime/bin with a manifest and shell-script binaries; `variants` is [(name, requires, body)]."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    entries = []
    for name, requires, ok in variants:
        f = bin_dir / ("cr4gen-" + name)
        f.write_text("#!/bin/sh\n" + ('echo "cr4gen-probe ok %s"\n' % name if ok else "exit 7\n"))
        f.chmod(0o755)
        entries.append({"name": name, "file": f.name, "requires": requires, "openmp": False})
    (bin_dir / "manifest.json").write_text(json.dumps({"variants": entries}))
    monkeypatch.setattr(RT, "BIN_DIR", str(bin_dir))
    monkeypatch.setattr(RT, "_PROBES", {})
    monkeypatch.delenv("MODCLUSTER_CR4GEN", raising=False)
    monkeypatch.delenv("MODCLUSTER_CR4GEN_VARIANT", raising=False)
    monkeypatch.delenv("MODCLUSTER_CR4GEN_NO_BUNDLED", raising=False)
    return bin_dir


@pytest.mark.skipif(sys.platform == "win32", reason="uses shell-script stand-ins for the binaries")
def test_bundled_runtime_is_used_without_any_compiler(tmp_path, monkeypatch):
    bin_dir = _fake_bundle(tmp_path, monkeypatch, [("avx512", ["avx512f"], True), ("generic", [], True)])
    monkeypatch.setattr(RT, "cpu_flags", lambda: {"avx512f", "avx2"})
    monkeypatch.setattr(RT, "_is_x86", lambda: True)
    monkeypatch.setattr(RT, "_compilers", lambda: [])          # no gcc or clang on this machine
    monkeypatch.setattr(RT.subprocess, "run", RT.subprocess.run)  # the probe really runs the binary
    exe, compiled = RT.ensure_runtime(str(tmp_path / "cache"))
    assert (exe, compiled) == (str(bin_dir / "cr4gen-avx512"), False)
    assert RT.LAST == {"source": "bundled", "variant": "avx512"}


@pytest.mark.skipif(sys.platform == "win32", reason="uses shell-script stand-ins for the binaries")
def test_bundled_variant_follows_cpu_features_and_probe(tmp_path, monkeypatch):
    bin_dir = _fake_bundle(tmp_path, monkeypatch, [("avx512", ["avx512f"], True), ("avx2", ["avx2"], False), ("generic", [], True)])
    monkeypatch.setattr(RT, "_is_x86", lambda: True)
    cache = str(tmp_path / "cache")
    monkeypatch.setattr(RT, "cpu_flags", lambda: {"avx2"})      # no AVX-512 -> skip it
    assert RT.find_bundled(cache) == (str(bin_dir / "cr4gen-generic"), "generic")  # avx2 binary fails its probe -> generic
    monkeypatch.setattr(RT, "cpu_flags", lambda: set())
    assert RT.find_bundled(cache)[1] == "generic"
    monkeypatch.setenv("MODCLUSTER_CR4GEN_VARIANT", "avx2")
    assert RT.find_bundled(cache) is None                         # forced variant that does not run -> nothing bundled fits
    monkeypatch.setenv("MODCLUSTER_CR4GEN_VARIANT", "nope")
    with pytest.raises(BuildError, match="only bundles"):
        RT.find_bundled(cache)


@pytest.mark.skipif(sys.platform == "win32", reason="uses shell-script stand-ins for the binaries")
def test_bundled_binary_without_exec_bit_is_still_used(tmp_path, monkeypatch):
    bin_dir = _fake_bundle(tmp_path, monkeypatch, [("generic", [], True)])
    monkeypatch.setattr(RT, "cpu_flags", lambda: set())
    f = bin_dir / "cr4gen-generic"
    f.chmod(0o644)
    real_access, real_chmod = os.access, os.chmod

    def chmod(path, *a, **k):
        if str(path) == str(f):
            raise PermissionError("read-only install")
        return real_chmod(path, *a, **k)

    monkeypatch.setattr(RT.os, "chmod", chmod)
    # a read-only install: the SDK copies the binary into the cache and runs the copy
    exe = RT._runnable(str(f), str(tmp_path / "cache"), "generic")
    assert exe != str(f) and real_access(exe, os.X_OK) and "_runtime" in exe


def test_without_a_bundled_binary_it_falls_back_to_compiling_from_source(tmp_path, monkeypatch):
    if not RT._compilers():
        pytest.skip("no C compiler")
    _fake_bundle(tmp_path, monkeypatch, [])                       # empty bundle = sdist or unusual platform
    exe, compiled = RT.ensure_runtime(str(tmp_path / "cache"))
    assert compiled and os.access(exe, os.X_OK) and RT.LAST["source"] == "compiled"
    assert RT.ensure_runtime(str(tmp_path / "cache")) == (exe, False) and RT.LAST["source"] == "cache"


def test_no_bundled_binary_and_no_compiler_gives_a_clear_error(tmp_path, monkeypatch):
    _fake_bundle(tmp_path, monkeypatch, [])
    monkeypatch.setattr(RT, "_compilers", lambda: [])
    with pytest.raises(BuildError) as e:
        RT.ensure_runtime(str(tmp_path / "cache"))
    msg = str(e.value)
    assert "No prebuilt App Builder runtime fits this platform" in msg and "gcc or clang" in msg and "MODCLUSTER_CR4GEN" in msg


def test_env_override_beats_the_bundled_binary(tmp_path, monkeypatch):
    _fake_bundle(tmp_path, monkeypatch, [("generic", [], True)])
    mine = tmp_path / "mine"
    mine.write_text("x")
    monkeypatch.setenv("MODCLUSTER_CR4GEN", str(mine))
    assert RT.ensure_runtime(str(tmp_path)) == (str(mine), False) and RT.LAST["source"] == "env"
    monkeypatch.setenv("MODCLUSTER_CR4GEN", str(tmp_path / "missing"))
    with pytest.raises(BuildError, match="does not exist"):
        RT.ensure_runtime(str(tmp_path))
