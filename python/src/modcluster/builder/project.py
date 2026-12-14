"""The Next.js + Prisma + SQLite project template, its one-time npm install, and the verification chain
(prisma validate, prisma generate, db push, seed, tsc, next build)."""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from .errors import BuildError

TEMPLATE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "template")
TEMPLATE_FILES = ["package.json", "package-lock.json", "tsconfig.json", "next-env.d.ts", "next.config.ts", "postcss.config.mjs", "src/lib/db.ts"]
EXTRA_FILES = {".env": 'DATABASE_URL="file:./dev.db"\n', ".gitignore": "node_modules\n.next\nprisma/dev.db*\nsrc/generated\n"}
ENV = dict(os.environ, PRISMA_HIDE_UPDATE_MESSAGE="1", NEXT_TELEMETRY_DISABLED="1", CHECKPOINT_DISABLE="1",
           PRISMA_SKIP_POSTINSTALL_GENERATE="1", NO_UPDATE_NOTIFIER="1")
STEPS = [("prisma_validate", ["prisma", "validate"], "prisma"), ("prisma_generate", ["prisma", "generate", "--no-hints"], "prisma"),
         ("db_push", ["prisma", "db", "push", "--skip-generate"], "prisma"), ("seed", ["node", "prisma/seed.mjs"], "seed"),
         ("tsc", ["tsc", "--noEmit", "-p", "."], "tsc"), ("next_build", ["next", "build"], "next")]
MIN_NODE = (18, 18)


def check_toolchain() -> Dict[str, str]:
    """Node.js 18.18+ and npm are required to verify and run the generated app."""
    node, npm = shutil.which("node"), shutil.which("npm")
    if not node or not npm:
        missing = " and ".join(n for n, p in (("node", node), ("npm", npm)) if not p)
        raise BuildError("The App Builder needs Node.js 18.18+ and npm to compile and run the generated Next.js app, but %s "
                         "was not found on PATH. Install Node.js from https://nodejs.org (npm comes with it) and try again." % missing)
    out = subprocess.run([node, "--version"], capture_output=True, text=True).stdout.strip()
    m = re.match(r"v(\d+)\.(\d+)", out)
    if not m or (int(m.group(1)), int(m.group(2))) < MIN_NODE:
        raise BuildError("The App Builder needs Node.js 18.18 or newer, found %s. Upgrade from https://nodejs.org" % (out or "unknown"))
    return {"node": node, "npm": npm, "node_version": out}


def _template_hash() -> str:
    h = hashlib.sha256()
    for p in TEMPLATE_FILES:
        with open(os.path.join(TEMPLATE_DIR, p), "rb") as f:
            h.update(p.encode() + b"\0" + f.read())
    return h.hexdigest()[:12]


def _lock(path: str) -> Any:
    fh = open(path, "a+")
    try:
        import fcntl  # type: ignore
        fcntl.flock(fh, fcntl.LOCK_EX)
    except ImportError:  # Windows: best effort
        pass
    return fh


def ensure_template(cache_dir: str, npm: str, log: Optional[Callable[[str], None]] = None) -> Tuple[str, bool]:
    """Copy the template into the cache and npm install it once. Returns (template dir, installed now)."""
    root = os.path.join(cache_dir, "nextjs", "_template-" + _template_hash())
    marker = os.path.join(root, ".modcluster-installed")
    if os.path.isfile(marker):
        return root, False
    os.makedirs(os.path.dirname(root), exist_ok=True)
    with _lock(root + ".lock"):
        if os.path.isfile(marker):
            return root, False
        os.makedirs(root, exist_ok=True)
        for p in TEMPLATE_FILES:
            dest = os.path.join(root, p)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            shutil.copyfile(os.path.join(TEMPLATE_DIR, p), dest)
        for p, text in EXTRA_FILES.items():
            with open(os.path.join(root, p), "w") as f:
                f.write(text)
        r = subprocess.run([npm, "ci", "--no-audit", "--no-fund", "--loglevel=error"], cwd=root, capture_output=True, text=True, env=ENV)
        if r.returncode != 0:
            raise BuildError("npm install for the Next.js template failed (needs internet the first time):\n" + (r.stdout + r.stderr)[-1500:])
        with open(marker, "w") as f:
            f.write(time.strftime("%Y-%m-%dT%H:%M:%S"))
    return root, True


def bin_path(tpl: str, name: str) -> str:
    if name == "node":
        return shutil.which("node") or "node"
    base = os.path.join(tpl, "node_modules", ".bin", name)
    if sys.platform == "win32" and os.path.isfile(base + ".cmd"):
        return base + ".cmd"
    return base


def _link_node_modules(tpl: str, d: str) -> None:
    src, dst = os.path.join(tpl, "node_modules"), os.path.join(d, "node_modules")
    try:
        os.symlink(src, dst, target_is_directory=True)
    except OSError:
        if sys.platform == "win32":
            r = subprocess.run(["cmd", "/c", "mklink", "/J", dst, src], capture_output=True)
            if r.returncode == 0:
                return
        raise BuildError("Could not link node_modules into %s" % d)


def make_app(d: str, tpl: str, files: Dict[str, str], overwrite: bool = False) -> None:
    if os.path.exists(d):
        if os.listdir(d) and not overwrite and not os.path.isfile(os.path.join(d, ".modcluster-app")):
            raise BuildError("%s is not empty. Pick a new folder or pass overwrite=True (CLI: --force)." % d)
        shutil.rmtree(d)
    os.makedirs(d)
    for p in TEMPLATE_FILES + list(EXTRA_FILES):
        if p == "package-lock.json":
            continue
        dest = os.path.join(d, p)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        shutil.copyfile(os.path.join(tpl, p), dest)
    with open(os.path.join(d, ".modcluster-app"), "w") as f:
        f.write("Generated by the ModCluster App Builder\n")
    _link_node_modules(tpl, d)
    write_files(d, files)


def write_files(d: str, files: Dict[str, str]) -> None:
    for p, c in files.items():
        fp = os.path.join(d, p)
        os.makedirs(os.path.dirname(fp), exist_ok=True)
        with open(fp, "w", encoding="utf-8") as fh:
            fh.write(c)


def run(argv: List[str], d: str, timeout: int = 900) -> Tuple[int, str, float]:
    t = time.time()
    try:
        r = subprocess.run(argv, cwd=d, capture_output=True, text=True, env=ENV, timeout=timeout)
        return r.returncode, (r.stdout + "\n" + r.stderr), time.time() - t
    except subprocess.TimeoutExpired:
        return 124, "timeout", time.time() - t


def verify(d: str, tpl: str, log: List[Dict[str, Any]], emit: Callable[..., None]) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    """Run the chain; returns (failed step or None, error kind, output)."""
    for name, argv, kind in STEPS:
        emit(type="step", step="verify", name=name, status="start")
        rc, out, dt = run([bin_path(tpl, argv[0])] + argv[1:], d)
        log.append({"step": name, "ok": rc == 0, "sec": round(dt, 2)})
        emit(type="step", step="verify", name=name, status="done" if rc == 0 else "error", ms=int(dt * 1000),
             **({} if rc == 0 else {"error": out[-700:]}))
        if rc:
            return name, kind, out
    return None, None, None
