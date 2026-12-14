"""Static dependency check for a generated project: cross-file imports, exported names, Prisma model accessors and
API routes. Runs in milliseconds before the compiler chain."""
from __future__ import annotations

import re

IMP = re.compile(r'^import\s+(type\s+)?(?:(\w+)\s*,?\s*)?(?:\{([^}]*)\})?\s*from\s+"(@/[^"]+|\./[^"]+)";', re.M)


def resolve(spec_from, src_path, files):
    if spec_from.startswith("@/"): base = "src/" + spec_from[2:]
    else: base = "/".join(src_path.split("/")[:-1]) + "/" + spec_from[2:]
    for ext in (".ts", ".tsx", "/index.ts"):
        if base + ext in files: return base + ext
    return None


def exports_of(text):
    names = set(re.findall(r"^export\s+(?:const|function|interface|type|async function|class)\s+(\w+)", text, re.M))
    return names, bool(re.search(r"^export default", text, re.M))


TEMPLATE = {"src/lib/db.ts": "export const prisma = null;"}


def check(spec, files):
    files = dict(TEMPLATE, **files); issues = []; models = {e["var"] for e in spec["entities"]} | ({"user"} if spec["auth"] else set())
    slugs = {e["slug"] for e in spec["entities"]} | ({"auth"} if spec["auth"] else set())
    for path, text in files.items():
        if not path.endswith((".ts", ".tsx")): continue
        for m in IMP.finditer(text):
            tgt = m.group(4)
            if tgt.startswith("@/generated"): continue
            r = resolve(tgt, path, files)
            if r is None: issues.append(f"{path}: import from missing module {tgt}"); continue
            ex, has_default = exports_of(files[r])
            if m.group(2) and not has_default: issues.append(f"{path}: {r} has no default export")
            for n in [x.strip().split(" as ")[0].replace("type ", "").strip() for x in (m.group(3) or "").split(",") if x.strip()]:
                if n not in ex: issues.append(f"{path}: {r} does not export {n}")
        for acc in set(re.findall(r"\bprisma\.(\w+)\.", text)):
            if acc not in models: issues.append(f"{path}: unknown Prisma model accessor prisma.{acc}")
        for s in set(re.findall(r"/api/([a-z0-9-]+)", text)):
            if s not in slugs: issues.append(f"{path}: fetch to missing API route /api/{s}")
    return {"ok": not issues, "issues": issues[:20]}
