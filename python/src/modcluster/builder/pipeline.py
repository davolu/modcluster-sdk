"""ModCluster.build_app(): plain-English prompt -> verified Next.js + Prisma + SQLite app, on your own machine.

Pipeline (one specialist resident at a time):
  router                    -> spec planner (short request) or spec extractor (detailed request) -> app plan
  data, api, auth, pages, ui builders -> one code unit per prompt, assembled into the project
  verify: prisma validate, prisma generate, db push, seed, tsc, next build
  build fixer               -> patches the failing lines from the real compiler error, then verify again"""
from __future__ import annotations

import os
import time
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional

from . import assemble as A
from . import fix as F
from . import project as P
from . import spec as S
from . import verifier as V
from .dsl import from_dsl
from .errors import BuildError
from .router import Router
from .runtime import LAST as RT_LAST
from .runtime import Specialist, ensure_runtime, load_tokenizer

if TYPE_CHECKING:
    from ..client import ModCluster

Event = Dict[str, Any]
OnEvent = Callable[[Event], None]

BUILDER_MODELS = ["nextjs/spec-planner", "nextjs/spec-extractor", "nextjs/data-builder", "nextjs/api-builder", "nextjs/auth-builder",
                  "nextjs/pages-builder", "nextjs/ui-builder", "nextjs/build-fixer", "nextjs/diff-patcher"]
UNIT_MODELS = {"data": "nextjs/data-builder", "api": "nextjs/api-builder", "auth": "nextjs/auth-builder",
               "pages": "nextjs/pages-builder", "ui": "nextjs/ui-builder"}
ORDER = ("data", "api", "auth", "pages", "ui")
STEP_LABELS = {"plan": "Planning the app", "data": "Writing schema and types", "api": "Writing API routes", "auth": "Adding login and sessions",
               "pages": "Building pages and dashboard", "ui": "Building tables and forms", "verify": "Compiling and checking", "fix": "Fixing build errors"}


class _Weights:
    def __init__(self, paths: List[str]):
        self.model = next((p for p in paths if p.endswith(".cr4g")), None)
        self.tokenizer = next((p for p in paths if os.path.basename(p) == "tokenizer.json"), None)
        self.ident = next((p for p in paths if p.endswith(".u8")), None)
        self.router = next((p for p in paths if os.path.basename(p) == "router.json"), None)


def build_app(client: "ModCluster", prompt: str, out_dir: str, on_event: Optional[OnEvent] = None, *, threads: Optional[int] = None,
              max_fix: int = 4, overwrite: bool = False) -> Dict[str, Any]:
    """Build a Next.js app from a prompt into out_dir. Returns a report dict with ok, out_dir, files and timings.

    on_event receives progress dicts such as
      {"type": "step", "step": "api", "model": "nextjs/api-builder", "status": "done", "ms": 8123, "files": [...]}
    """
    if not prompt or not prompt.strip():
        raise ValueError("prompt is empty")
    out_dir = os.path.abspath(os.path.expanduser(out_dir))
    threads = int(threads or client.threads or min(8, os.cpu_count() or 4))
    T = time.time()
    rep: Dict[str, Any] = {"prompt": prompt, "out_dir": out_dir, "threads": threads, "models": {}, "verify_log": [], "steps": {}}

    def emit(**ev: Any) -> None:
        ev.setdefault("t_ms", int((time.time() - T) * 1000))
        if ev.get("type") == "step" and ev.get("step") in STEP_LABELS:
            ev.setdefault("label", STEP_LABELS[ev["step"]])
        if on_event is not None:
            on_event(ev)

    emit(type="start", prompt=prompt, out_dir=out_dir)

    # 1. toolchain (fail fast before any download)
    tools = P.check_toolchain()
    emit(type="step", step="toolchain", status="done", ms=0, node=tools["node_version"])

    # 2. weights: the 9 specialists, through the normal WeightCache (sha256 checked, offline aware)
    weights: Dict[str, _Weights] = {}
    for mid in BUILDER_MODELS:
        spec = client.registry.get(mid)
        hit = client.cache.cached(spec) is not None
        t = time.time()
        emit(type="step", step="download", model=mid, status="start", cached=hit)
        weights[mid] = _Weights(client.pull(mid))
        emit(type="step", step="download", model=mid, status="cached" if hit else "done", ms=int((time.time() - t) * 1000))
    for mid, w in weights.items():
        if not (w.model and w.tokenizer and w.ident):
            raise BuildError("%s weights are incomplete in %s" % (mid, client.cache.model_dir(client.registry.get(mid))))
    tok = load_tokenizer(weights["nextjs/spec-planner"].tokenizer)
    ident = weights["nextjs/spec-planner"].ident

    # 3. native runtime (bundled in the platform wheel; compiled once from source only on an unusual platform) and the Next.js template (npm install once)
    t = time.time()
    emit(type="step", step="runtime", status="start")
    runtime, compiled = ensure_runtime(client.cache.cache_dir)
    emit(type="step", step="runtime", status="done" if compiled else "cached", ms=int((time.time() - t) * 1000),
         source=RT_LAST.get("source"), variant=RT_LAST.get("variant"))
    t = time.time()
    emit(type="step", step="install", status="start")
    tpl, installed = P.ensure_template(client.cache.cache_dir, tools["npm"])
    emit(type="step", step="install", status="done" if installed else "cached", ms=int((time.time() - t) * 1000))

    def specialist(mid: str) -> Specialist:
        return Specialist(mid, runtime, weights[mid].model, ident, tok, threads)

    # 4. plan
    t = time.time()
    router_path = weights["nextjs/spec-planner"].router
    if router_path:
        which, p = Router.load(router_path).route(prompt)
    else:
        which, p = ("extractor" if len(prompt.split()) > 25 else "planner"), None
    order = ["nextjs/spec-planner", "nextjs/spec-extractor"] if which == "planner" else ["nextjs/spec-extractor", "nextjs/spec-planner"]
    rep["router"] = {"choice": order[0], "p_detailed": p}
    spec_v2 = None
    for mid in order:
        emit(type="step", step="plan", model=mid, status="start")
        t1 = time.time()
        sp = specialist(mid)
        head = "// plan: " if mid == "nextjs/spec-planner" else "// request: "
        dsl, _ = sp.gen(head + prompt.strip() + "\n// spec:\n", 900)
        rep["models"][mid] = sp.close()
        raw = from_dsl(dsl)
        errs: List[str] = ["no usable plan"]
        if raw is not None:
            try:
                cand = S.normalize({"title": raw["title"], "auth": raw["auth"],
                                    "entities": [{"entity": e["entity"], "fields": e["fields"], "parents": e["parents"]} for e in raw["entities"]]})
                errs = S.validate(cand)
            except Exception as ex:  # malformed plan: fall through to the other planner
                cand, errs = None, [repr(ex)]
            if not errs:
                spec_v2 = cand
        emit(type="step", step="plan", model=mid, status="done" if spec_v2 else "error", ms=int((time.time() - t1) * 1000),
             **({"plan": dsl} if spec_v2 else {"error": "; ".join(errs)[:300]}))
        if spec_v2:
            rep["planner_used"] = mid
            break
    if spec_v2 is None:
        rep.update(ok=False, stage="plan", wall_s=round(time.time() - T, 2))
        emit(type="done", ok=False, stage="plan", ms=int((time.time() - T) * 1000))
        return rep
    rep["spec"] = spec_v2
    rep["plan_s"] = round(time.time() - t, 2)
    emit(type="spec", spec={"title": spec_v2["title"], "auth": spec_v2["auth"],
                            "entities": [{"model": e["model"], "fields": [f["name"] for f in e["fields"]]} for e in spec_v2["entities"]]})

    # 5. generate code units, one specialist at a time
    outs: Dict[Any, str] = {}
    units = S.units(spec_v2)
    consts = S.known_consts(spec_v2)
    for spn in ORDER:
        us = [u for u in units if u["specialist"] == spn]
        if not us:
            continue
        mid = UNIT_MODELS[spn]
        t1 = time.time()
        emit(type="step", step=spn, model=mid, status="start", units=len(us))
        sp = specialist(mid)
        written: List[str] = []
        for u in us:
            t2 = time.time()
            emit(type="file", step=spn, model=mid, path=u["path"], part=u.get("part"), status="start")
            txt, _ = sp.gen(S.unit_prompt(spec_v2, u), 3600)
            txt, _fixed = S.canon_consts(txt, consts)
            outs[(u["path"], u.get("part"))] = txt
            if u["path"] not in written:
                written.append(u["path"])
            emit(type="file", step=spn, model=mid, path=u["path"], part=u.get("part"), status="done",
                 ms=int((time.time() - t2) * 1000), chars=len(txt))
        rep["models"][mid] = sp.close()
        emit(type="step", step=spn, model=mid, status="done", ms=int((time.time() - t1) * 1000), files=written)
    files = A.assemble(spec_v2, outs)
    rep["gen_s"] = round(time.time() - T, 2)

    # 6. write the project and verify, with the fixer loop
    rep["static_check"] = V.check(spec_v2, files)
    P.make_app(out_dir, tpl, files, overwrite=overwrite)
    emit(type="step", step="assemble", status="done", ms=0, files=sorted(files))
    tv = time.time()
    failed, kind, out = P.verify(out_dir, tpl, rep["verify_log"], emit)
    rep["first_try_ok"] = failed is None
    rep["fix_attempts"] = []
    fixer: Optional[Specialist] = None
    names = S.names_of({"entities": [S.compact_entity(e) for e in spec_v2["entities"]]})
    while failed and len(rep["fix_attempts"]) < max_fix:
        t1 = time.time()
        if kind == "tsc":
            qf = F.quickfix_did_you_mean(out or "", files)
            if qf:
                P.write_files(out_dir, {p: files[p] for p in {x["file"] for x in qf}})
                rep["fix_attempts"].append({"failed_step": failed, "quickfix": qf})
                emit(type="step", step="fix", model=None, status="done", kind="quickfix", ms=int((time.time() - t1) * 1000),
                     files=sorted({x["file"] for x in qf}))
                failed, kind, out = P.verify(out_dir, tpl, rep["verify_log"], emit)
                continue
        err = F.first_error(out or "", kind)
        att: Dict[str, Any] = {"failed_step": failed, "error": err["text"] if err else (out or "")[-500:]}
        rep["fix_attempts"].append(att)
        if not err or err["file"] not in files:
            att["result"] = "unparseable_error"
            break
        emit(type="step", step="fix", model="nextjs/build-fixer", status="start", path=err["file"], error=err["text"])
        lines = files[err["file"]].split("\n")
        a, b = F.window(lines, err)
        if fixer is None:
            fixer = specialist("nextjs/build-fixer")
        patch, _ = fixer.gen(F.fixer_prompt(names, err["file"], err, lines, a, b), 900)
        patch = patch.split("\n// end")[0]
        files[err["file"]] = "\n".join(lines[:a - 1] + patch.split("\n") + lines[b:])
        P.write_files(out_dir, {err["file"]: files[err["file"]]})
        att.update(file=err["file"], window=[a, b])
        emit(type="step", step="fix", model="nextjs/build-fixer", status="done", ms=int((time.time() - t1) * 1000), files=[err["file"]])
        failed, kind, out = P.verify(out_dir, tpl, rep["verify_log"], emit)
    if fixer is not None:
        rep["models"]["nextjs/build-fixer"] = fixer.close()
    rep["ok"] = failed is None
    rep["final_failed_step"] = failed
    if failed:
        rep["final_error_tail"] = (out or "")[-1500:]
    rep["verify_s"] = round(time.time() - tv, 2)
    rep["files"] = sorted(files)
    rep["wall_s"] = round(time.time() - T, 2)
    emit(type="done", ok=rep["ok"], out_dir=out_dir, files=rep["files"], ms=int((time.time() - T) * 1000),
         **({} if rep["ok"] else {"stage": failed}))
    return rep
