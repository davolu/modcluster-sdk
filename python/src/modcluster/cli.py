"""The modcluster command line: models, info, pull, run, build, serve, cache-clear."""
from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any, Dict, List, Optional

from . import __version__
from .auth import credentials_path, remove_credentials, save_credentials
from .client import ModCluster
from .errors import ModClusterError


def _client(args: argparse.Namespace) -> ModCluster:
    if getattr(args, "local_models", None):
        os.environ["MODCLUSTER_LOCAL_MODELS"] = args.local_models
    local: Dict[str, str] = {}
    for item in getattr(args, "local", None) or []:
        if "=" not in item:
            raise SystemExit("--local expects MODEL_ID=PATH, got %r" % item)
        k, v = item.split("=", 1)
        local[k] = v
    mode = getattr(args, "mode", "auto")
    if args.cmd in ("serve", "build"):
        # The local server and the App Builder run models on this machine. They do not proxy calls to the hosted API.
        mode = "local"
    return ModCluster(cache_dir=args.cache_dir, max_memory_mb=args.max_memory_mb, offline=args.offline, local_paths=local,
                      api_key=getattr(args, "api_key", None), base_url=getattr(args, "base_url", None), mode=mode)


def _read_input(value: str, as_json: bool) -> Any:
    if value == "-":
        text = sys.stdin.read()
    elif os.path.isfile(value):
        with open(value, "r", encoding="utf-8") as f:
            text = f.read()
    else:
        text = value
    return json.loads(text) if as_json else text


def _print(obj: Any) -> None:
    print(json.dumps(obj, indent=2, ensure_ascii=False))


def _cmd_models(mc: ModCluster, args: argparse.Namespace) -> int:
    models = mc.list_models(suite=args.suite, status=args.status)
    if args.json:
        _print(models)
        return 0
    print("%-38s %-12s %-9s %-8s %s" % ("MODEL", "STATUS", "BACKEND", "SIZE_MB", "ARCHITECTURE"))
    for m in models:
        size = "-" if m.get("size_mb") is None else "%.2f" % m["size_mb"]
        print("%-38s %-12s %-9s %-8s %s" % (m["id"], m["status"], m["backend"], size, m.get("architecture", "")))
    print("\n%d models. Status: ready = public weights download on first use, private = hosted API or a local path, in-progress = not runnable yet." % len(models))
    return 0


def _fmt(value: Any) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False)


def _cmd_info(mc: ModCluster, args: argparse.Namespace) -> int:
    m = mc.info(args.model_id)
    if args.json:
        _print(m)
        return 0
    size = "unknown yet" if m.get("size_mb") is None else "%.2f MB" % m["size_mb"]
    rows = [
        ("Model", m["id"]),
        ("Status", m.get("status", "")),
        ("Task", m.get("task", "")),
        ("Architecture", m.get("architecture", "")),
        ("Backend", "%s (%s)" % (m.get("backend", ""), m.get("format", ""))),
        ("Size", size),
        ("Input format", m.get("input_format") or "not documented"),
        ("Example input", _fmt(m["example_input"]) if m.get("example_input") is not None else "none"),
        ("Output format", m.get("output_format") or "not documented"),
        ("Example output", _fmt(m["example_output"]) if m.get("example_output") is not None
         else "not available until the weights are released (status: %s)" % m.get("status")),
        ("Notes", m.get("notes", "")),
    ]
    for k, v in rows:
        print("%-15s %s" % (k + ":", v))
    if m.get("example_input") is not None:
        print("\nPython:  mc.run(%r, %r)" % (m["id"], m["example_input"]))
    return 0


def _cmd_run(mc: ModCluster, args: argparse.Namespace) -> int:
    pos: List[str] = args.args
    if args.models:
        ids = [m.strip() for m in args.models.split(",") if m.strip()]
        if len(pos) != 1:
            raise SystemExit("usage: modcluster run --models m1,m2 <input_or_file>")
        data = _read_input(pos[0], args.json_input)
        if args.pipeline:
            _print(mc.pipeline(ids)(data))
        else:
            _print(mc.run_many(ids, data))
        return 0
    if len(pos) != 2:
        raise SystemExit("usage: modcluster run <model_id> <input_or_file>")
    _print(mc.run(pos[0], _read_input(pos[1], args.json_input)))
    return 0


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--cache-dir", default=os.environ.get("MODCLUSTER_CACHE", "~/.cache/modcluster"))
    common.add_argument("--max-memory-mb", type=float, default=None, help="LRU memory budget for loaded models")
    common.add_argument("--offline", action="store_true", help="never download, use the cache or local paths only")
    common.add_argument("--local-models", default=None, help="directory with local weights (MODCLUSTER_LOCAL_MODELS)")
    common.add_argument("--local", action="append", metavar="MODEL_ID=PATH", help="weights path for one model (repeatable)")
    common.add_argument("--api-key", default=None, help="ModCluster API key (else MODCLUSTER_API_KEY, else ~/.modcluster/credentials.json)")
    common.add_argument("--base-url", default=None, help="API base URL (else MODCLUSTER_BASE_URL, else https://modcluster.com)")

    p = argparse.ArgumentParser(prog="modcluster", description="Run ModCluster specialist AI models via the hosted API or a local runtime.")
    p.add_argument("--version", action="version", version="modcluster " + __version__)
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("models", parents=[common], help="list models in the registry")
    s.add_argument("--suite")
    s.add_argument("--status", choices=["ready", "private", "in-progress"])
    s.add_argument("--json", action="store_true")

    s = sub.add_parser("info", parents=[common], help="show a model's architecture, size, input format and examples")
    s.add_argument("model_id")
    s.add_argument("--json", action="store_true")

    s = sub.add_parser("pull", parents=[common], help="download a model's weights into the cache")
    s.add_argument("model_id")

    s = sub.add_parser("run", parents=[common], help="run one model, or several with --models")
    s.add_argument("args", nargs="+", metavar="ARG", help="<model_id> <input> or, with --models, <input>. Input may be text, a file path, or - for stdin")
    s.add_argument("--models", help="comma-separated model ids to run in parallel on the same input")
    s.add_argument("--pipeline", action="store_true", help="with --models: chain them in order instead of running in parallel")
    s.add_argument("--json-input", action="store_true", help="parse the input as JSON")
    s.add_argument("--mode", choices=["auto", "hosted", "local"], default="auto",
                   help="auto: local weights, else hosted API, else a public download. hosted: always call the API. local: always run on CPU")

    s = sub.add_parser("login", help="save an API key to ~/.modcluster/credentials.json")
    s.add_argument("--api-key", default=None, help="API key. If omitted, read from the prompt or stdin")

    sub.add_parser("logout", help="remove the saved API key")

    s = sub.add_parser("serve", parents=[common], help="serve models over local HTTP")
    s.add_argument("--models", help="comma-separated model ids to allow (default: all)")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8080)
    s.add_argument("--preload", action="store_true")

    sub.add_parser("cache-clear", parents=[common], help="delete the local weight cache")

    s = sub.add_parser("build", parents=[common], help="build a Next.js app from a plain-English prompt with the App Builder (runs locally)")
    s.add_argument("prompt", help='what to build, e.g. "A gym workout log with exercises and sets"')
    s.add_argument("--out", required=True, help="output folder for the generated app")
    s.add_argument("--json", action="store_true", help="print progress events as JSON lines and a final report line")
    s.add_argument("--threads", type=int, default=None, help="CPU threads per specialist (default: up to 8)")
    s.add_argument("--max-fix", type=int, default=4, help="build-fixer attempts (default 4)")
    s.add_argument("--force", action="store_true", help="replace --out if it already has files")
    return p


def _fmt_event(ev: Dict[str, Any]) -> Optional[str]:
    t, step, status = ev.get("type"), ev.get("step"), ev.get("status")
    ms = ev.get("ms")
    took = (" %.1fs" % (ms / 1000.0)) if isinstance(ms, (int, float)) and ms else ""
    if t == "start":
        return "Building: %s" % ev.get("prompt")
    if t == "step" and step == "download":
        if status == "start":
            return None
        return "  %-26s %s%s" % (ev.get("model"), "cached" if status == "cached" else "downloaded", took)
    if t == "step" and status in ("done", "cached", "error"):
        name = ev.get("name") or ev.get("label") or step
        model = (" [%s]" % ev["model"]) if ev.get("model") else ""
        files = (" (%d files)" % len(ev["files"])) if ev.get("files") and step != "assemble" else ""
        mark = "x" if status == "error" else "ok"
        return "  %-2s %s%s%s%s" % (mark, name, model, files, took)
    if t == "file" and status == "done":
        return "       %s%s%s" % (ev.get("path"), (" #" + ev["part"]) if ev.get("part") else "", took)
    if t == "done":
        return ("Done: %s" % ev.get("out_dir")) if ev.get("ok") else ("Build failed at %s" % ev.get("stage"))
    return None


def _cmd_build(mc: ModCluster, args: argparse.Namespace) -> int:
    def on_event(ev: Dict[str, Any]) -> None:
        if args.json:
            print(json.dumps(ev, ensure_ascii=False, default=str), flush=True)
        else:
            line = _fmt_event(ev)
            if line:
                print(line, flush=True)
    report = mc.build_app(args.prompt, args.out, on_event=on_event, threads=args.threads, max_fix=args.max_fix, overwrite=args.force)
    if args.json:
        slim = {k: v for k, v in report.items() if k not in ("spec",)}
        print(json.dumps({"type": "report", "report": slim}, ensure_ascii=False, default=str), flush=True)
    else:
        print("Run it: cd %s && npx next start  (or npx next dev)" % report["out_dir"] if report.get("ok") else
              "See the error above. The project is in %s" % report.get("out_dir"))
    return 0 if report.get("ok") else 1


def _read_api_key(args: argparse.Namespace) -> str:
    if args.api_key:
        return args.api_key.strip()
    if sys.stdin.isatty():
        import getpass
        return getpass.getpass("ModCluster API key: ").strip()
    return sys.stdin.read().strip()


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    if args.cmd == "login":
        try:
            key = _read_api_key(args)
            if not key:
                print("error: an API key is required. Get one at https://modcluster.com/dashboard", file=sys.stderr)
                return 2
            path = save_credentials(key)
        except ModClusterError as e:
            print("error: %s" % e, file=sys.stderr)
            return 2
        print("Saved API key to " + path)
        return 0
    if args.cmd == "logout":
        path = credentials_path()
        if remove_credentials(path):
            print("Removed " + path)
        else:
            print("No saved API key at " + path)
        return 0
    mc = _client(args)
    try:
        if args.cmd == "models":
            return _cmd_models(mc, args)
        if args.cmd == "info":
            return _cmd_info(mc, args)
        if args.cmd == "build":
            return _cmd_build(mc, args)
        if args.cmd == "pull":
            _print({"model": args.model_id, "paths": mc.pull(args.model_id)})
            return 0
        if args.cmd == "run":
            return _cmd_run(mc, args)
        if args.cmd == "serve":
            from .server import serve

            ids = [m.strip() for m in args.models.split(",")] if args.models else None
            serve(mc, ids, args.host, args.port, args.preload)
            return 0
        if args.cmd == "cache-clear":
            mc.clear_cache()
            print("cleared " + mc.cache.cache_dir)
            return 0
    except ModClusterError as e:
        print("error: %s" % e, file=sys.stderr)
        return 2
    finally:
        mc.close()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
