"""The native runtime end to end: the bundled binaries (or, in a source checkout, freshly built ones) load a synthetic model
and every variant produces the same tokens. In CI this runs inside each built wheel on a machine with the compiler hidden."""
import os
import subprocess
import sys

import pytest

from modcluster.builder import runtime as RT

sys.path.insert(0, os.path.dirname(__file__))
import synth_model  # noqa: E402


def _variants(tmp_path):
    """(name, path) for each runnable bundled variant; in a source checkout, build them first when a compiler exists."""
    bin_dir = RT.BIN_DIR
    if not os.path.isfile(os.path.join(bin_dir, "manifest.json")):
        here = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        if not RT._compilers() or not os.path.isfile(os.path.join(here, "mc_build_runtime.py")):
            pytest.skip("no bundled runtime and no compiler to build one")
        sys.path.insert(0, here)
        import mc_build_runtime
        bin_dir = str(tmp_path / "bin")
        mc_build_runtime.build(bin_dir)
    import json
    with open(os.path.join(bin_dir, "manifest.json")) as f:
        vs = json.load(f)["variants"]
    flags = RT.cpu_flags() if RT._is_x86() else None
    out = []
    for v in vs:
        p = os.path.join(bin_dir, v["file"])
        if v.get("requires") and flags is not None and not set(v["requires"]) <= flags:
            continue
        if RT._probe(p):
            out.append((v["name"], p))
    assert out and out[-1][0] == "generic", "the generic variant must always run: %r" % out
    return out


def _generate(exe, model, ident, prompt, max_new=6):
    p = subprocess.run([exe, model, ident, "2"], input="G %d %d %s\nQ\n" % (max_new, len(prompt), " ".join(map(str, prompt))),
                       capture_output=True, text=True, timeout=300)
    assert p.returncode == 0, p.stderr[-500:]
    assert '"loaded": true' in p.stderr
    parts = p.stdout.split()
    assert parts[0] == "O"
    return [int(x) for x in parts[2:2 + int(parts[1])]]


def test_every_runtime_variant_loads_a_model_and_generates_the_same_tokens(tmp_path):
    variants = _variants(tmp_path)
    model, ident = str(tmp_path / "synthetic.cr4g"), str(tmp_path / "ident.u8")
    synth_model.write_model(model)
    synth_model.write_ident(ident)
    results = {name: _generate(path, model, ident, [11, 4096, 7, 20000, 123]) for name, path in variants}
    ref = results["generic"]
    # teacher-forced argmax over a longer sequence ("S" requests) must agree as well
    ids = [(i * 2654435761) % 32768 or 1 for i in range(1, 41)]
    for name, path in variants:
        p = subprocess.run([path, model, ident, "2"], input="S 8 %d %s\nQ\n" % (len(ids), " ".join(map(str, ids))), capture_output=True, text=True, timeout=300)
        assert p.returncode == 0 and p.stdout.startswith("A "), p.stderr[-300:]
        results.setdefault("S:" + name, p.stdout.split())
    forced = [k for k in results if k.startswith("S:")]
    assert len({tuple(results.pop(k)) for k in forced}) == 1, "teacher-forced outputs differ between variants"
    assert len(ref) >= 1
    for name, toks in results.items():
        assert toks == ref, "%s differs from generic: %r vs %r" % (name, toks, ref)
    print("variants tested:", sorted(results), "tokens:", ref)


def test_real_bundled_runtime_is_found_and_used_without_a_compiler(tmp_path, monkeypatch):
    """Runs in CI inside the built wheels (and locally after a MODCLUSTER_BUILD_RUNTIME=1 build): the shipped binary loads."""
    if not os.path.isfile(os.path.join(RT.BIN_DIR, "manifest.json")):
        pytest.skip("no bundled runtime in this install (pure-Python build)")
    monkeypatch.delenv("MODCLUSTER_CR4GEN", raising=False)
    monkeypatch.delenv("MODCLUSTER_CR4GEN_NO_BUNDLED", raising=False)
    monkeypatch.setattr(RT, "_compilers", lambda: [])
    exe, compiled = RT.ensure_runtime(str(tmp_path))
    assert not compiled and RT.LAST["source"] == "bundled"
    r = subprocess.run([exe], capture_output=True, text=True)
    assert "usage: cr4gen" in r.stderr
