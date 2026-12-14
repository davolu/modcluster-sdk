"""App plan (spec) helpers for the Next.js App Builder: normalise and validate a plan, split it into generation units,
and build each specialist's prompt. Pure Python, no dependencies."""
from __future__ import annotations

import difflib
import json
import re

TYPES = ("string", "text", "int", "float", "boolean", "date", "enum")

IDENT = re.compile(r"^[a-z][A-Za-z0-9]*$")

MODEL = re.compile(r"^[A-Z][A-Za-z0-9]*$")

RESERVED = {"id", "createdAt", "updatedAt", "record", "records", "form", "error", "query", "params", "request", "data", "key", "user", "userId",
            "page", "pageSize", "items", "total", "q", "option", "item", "router", "pages", "parent", "value", "values", "where", "loading", "editing"}

FEATURES = ("darkMode", "csvExport", "pageSize")

def words(name): return re.findall(r"[A-Z]?[a-z0-9]+|[A-Z]+(?![a-z])", name)

def pascal(s): return "".join(w[:1].upper() + w[1:] for w in re.split(r"[^A-Za-z0-9]+", s) if w)

def camel(s): p = pascal(s); return p[:1].lower() + p[1:]

def snake_upper(name): return "_".join(w.upper() for w in words(name))

def cap(s): return s[:1].upper() + s[1:]

def q(s): return json.dumps(s)

def plural_word(w):
    lw = w.lower()
    if re.search(r"[^aeiou]y$", lw): return w[:-1] + "ies"
    if re.search(r"(s|x|z|ch|sh)$", lw): return w + "es"
    return w + "s"

def ent_meta(model):
    ws = words(model); pws = ws[:-1] + [plural_word(ws[-1])]
    return {"model": model, "var": model[:1].lower() + model[1:], "slug": "-".join(w.lower() for w in pws), "label": " ".join(w.lower() for w in ws),
            "labelPlural": " ".join(w.lower() for w in pws), "pluralVar": camel(" ".join(pws)), "pluralModel": pascal(" ".join(pws))}

def norm_field(model, f):
    t = f["type"]; g = {"name": f["name"], "label": f["label"], "type": t, "required": bool(f.get("required", True))}
    if t == "boolean": g["required"] = True; g["default"] = bool(f.get("default", False))
    if t == "enum":
        g["required"] = True; g["options"] = list(f["options"]); g["default"] = f.get("default", f["options"][0])
        g["const"] = snake_upper(model + pascal(f["name"])) + "_OPTIONS"; g["tsType"] = model + pascal(f["name"])
    return g

def to_v2(raw):
    if "entities" in raw: return raw
    return {"title": raw["title"], "description": raw.get("description"), "auth": False, "entities": [{"entity": raw["entity"], "fields": raw["fields"]}]}

JS_RESERVED = {"break", "case", "catch", "class", "const", "continue", "debugger", "default", "delete", "do", "else", "enum", "export", "extends", "false",
               "finally", "for", "function", "if", "import", "in", "instanceof", "new", "null", "return", "super", "switch", "this", "throw", "true", "try",
               "typeof", "var", "void", "while", "with", "yield", "let", "static", "implements", "interface", "package", "private", "protected", "public", "await"}

def normalize(raw):
    """raw v2: {title, description?, auth, features?, entities: [{entity, fields, parents: [{to, required}], filters?}]} (v1 single-entity raw accepted)."""
    raw = to_v2(raw)
    ents = [e for e in raw["entities"] if MODEL.match(e["entity"])]
    # JS/TS reserved words cannot be variable names (e.g. entity "Class" -> var "class"): rename the entity deterministically
    ren = {e["entity"]: e["entity"] + "Group" for e in ents if (e["entity"][:1].lower() + e["entity"][1:]) in JS_RESERVED}
    if ren:
        ents = [dict(e, entity=ren.get(e["entity"], e["entity"]), parents=[dict(p, to=ren.get(p["to"], p["to"])) for p in (e.get("parents") or [])]) for e in ents]
    names = [e["entity"] for e in ents]
    order, done = [], set()
    def visit(e, stack=()):
        if e["entity"] in done or e["entity"] in stack: return
        for p in e.get("parents") or []:
            pe = next((x for x in ents if x["entity"] == p["to"]), None)
            if pe and pe is not e: visit(pe, stack + (e["entity"],))
        done.add(e["entity"]); order.append(e)
    for e in ents: visit(e)
    out = []
    for e in order:
        m = ent_meta(e["entity"]); pos = order.index(e)
        parents = []
        for p in e.get("parents") or []:
            if p["to"] in names and p["to"] != e["entity"] and order.index(next(x for x in order if x["entity"] == p["to"])) < pos and p["to"] not in [x["model"] for x in parents]:
                pm = ent_meta(p["to"]); parents.append({"model": pm["model"], "var": pm["var"], "slug": pm["slug"], "label": pm["label"], "labelPlural": pm["labelPlural"],
                                                        "pluralVar": pm["pluralVar"], "fk": pm["var"] + "Id", "required": bool(p.get("required", True))})
        m["parents"] = parents; m["rawFields"] = e["fields"]; m["rawFilters"] = e.get("filters"); out.append(m)
    taken_rel = {}
    for m in out:
        bad = {"user", "userId"} | {p["var"] for p in m["parents"]} | {p["fk"] for p in m["parents"]}
        bad |= {c["pluralVar"] for c in out if any(p["model"] == m["model"] for p in c["parents"])}
        bad |= {x["var"] + "Id" for x in out} | {x["var"] for x in out} | {x["pluralVar"] for x in out}
        seen, fields = set(), []
        for f in m.pop("rawFields"):
            if f["name"] in bad or f["name"] in seen: continue
            seen.add(f["name"]); fields.append(norm_field(m["model"], f))
        m["fields"] = fields[:10]
        fl = {f["name"]: f for f in m["fields"]}
        m["list"] = [f["name"] for f in m["fields"] if f["type"] != "text"][:5] or [f["name"] for f in m["fields"]][:2]
        rf = m.pop("rawFilters")
        m["filters"] = [n for n in rf if n in fl and fl[n]["type"] in ("enum", "boolean")] if rf else [f["name"] for f in m["fields"] if f["type"] in ("enum", "boolean")][:2]
        m["search"] = next((f["name"] for f in m["fields"] if f["type"] == "string" and f["required"]), None) or next((f["name"] for f in m["fields"] if f["type"] == "string"), None)
        m["display"] = next((f["name"] for f in m["fields"] if f["type"] == "string" and f["required"]), None)
        m["chart"] = next((f["name"] for f in m["fields"] if f["type"] == "enum"), None)
        m["sum"] = next((f["name"] for f in m["fields"] if f["type"] == "float"), None)
    for m in out:
        for p in m["parents"]:
            pm = next(x for x in out if x["model"] == p["model"]); p["display"] = pm["display"]
        m["children"] = [{"model": c["model"], "var": c["var"], "slug": c["slug"], "labelPlural": c["labelPlural"], "pluralVar": c["pluralVar"], "pluralModel": c["pluralModel"],
                          "fk": m["var"] + "Id", "display": c["display"]} for c in out if any(p["model"] == m["model"] for p in c["parents"])]
    feats = {k: bool((raw.get("features") or {}).get(k, False)) for k in FEATURES}
    desc = raw.get("description") or ("Manage " + ", ".join(m["labelPlural"] for m in out) + " in one place.")
    return {"title": raw["title"], "description": desc, "auth": bool(raw.get("auth")), "features": feats, "entities": out}

def validate(spec):
    errs = []
    if not (1 <= len(spec["entities"]) <= 5): errs.append("entity count")
    ms = [e["model"] for e in spec["entities"]]
    if len(set(ms)) != len(ms) or len({e["slug"] for e in spec["entities"]}) != len(ms): errs.append("duplicate entity")
    for e in spec["entities"]:
        if not MODEL.match(e["model"]) or e["model"] in ("User", "Link", "Page", "Error", "Promise", "Date", "Record", "Number", "String", "Boolean", "Object", "Array", "Map", "Set"): errs.append("bad model " + e["model"])
        names = [f["name"] for f in e["fields"]]
        if not (1 <= len(names) <= 10): errs.append("field count " + e["model"])
        for f in e["fields"]:
            if not IDENT.match(f["name"]) or f["name"] in RESERVED: errs.append("bad field name " + f["name"])
            if f["type"] not in TYPES: errs.append("bad type " + f["type"])
            if f["type"] == "enum":
                if not f.get("options") or len(f["options"]) < 2 or len(set(f["options"])) != len(f["options"]): errs.append("enum needs options")
                elif any(not re.match(r"^[a-z0-9_]+$", o) for o in f["options"]): errs.append("bad enum option")
        if any(f["name"] in ms or f["name"] in [x["var"] for x in spec["entities"]] for f in e["fields"]): errs.append("field shadows entity " + e["model"])
    return errs

def dumps(x): return json.dumps(x, separators=(",", ":"), ensure_ascii=True)

def compact_entity(e):
    return {k: e[k] for k in ("model", "var", "slug", "label", "labelPlural", "pluralVar", "pluralModel", "fields", "parents", "children", "list", "filters", "search", "display", "chart", "sum")}

def unit_ctx(spec, u):
    sp, kind, ent = u["specialist"], u["kind"], u.get("entity")
    base = {"auth": spec["auth"]}
    if kind in ("layout", "dashboard", "schema_user"):
        base.update(title=spec["title"], features=spec["features"], entities=[{k: e[k] for k in ("model", "var", "slug", "labelPlural", "pluralVar", "chart", "sum")} | {
            "fields": [{k: f[k] for k in ("name", "label", "type") if k in f} | ({"const": f["const"]} if f["type"] == "enum" else {}) for f in e["fields"] if f["name"] in (e["chart"], e["sum"])]} for e in spec["entities"]])
        return base
    if kind in ("auth_lib", "auth_register", "auth_login", "auth_logout", "auth_me", "middleware", "logout_button", "login_page", "register_page"):
        return {"auth": True, "title": spec["title"]}
    e = next(x for x in spec["entities"] if x["model"] == ent)
    base["features"] = spec["features"]; base["entity"] = compact_entity(e)
    return base

def names_of(ctx):
    ids, labels = [], []
    def walk(x):
        if isinstance(x, dict):
            for k, v in x.items():
                if k in ("model", "var", "name", "const", "tsType", "fk", "pluralVar", "pluralModel", "display") and isinstance(v, str) and v not in ids: ids.append(v)
                elif k in ("label", "labelPlural") and isinstance(v, str) and v not in labels: labels.append(v)
                else: walk(v)
        elif isinstance(x, list):
            for v in x: walk(v)
    walk(ctx)
    return "// names: " + " ".join(ids) + "\n// labels: " + " | ".join(labels) + "\n"

def units(spec):
    U = []
    E = spec["entities"]
    if spec["auth"]: U.append({"specialist": "data", "kind": "schema_user", "path": "prisma/schema.prisma", "part": "User"})
    for e in E:
        for kind, path in (("schema", "prisma/schema.prisma"), ("types", "src/lib/types.ts"), ("validators", "src/lib/validators.ts")):
            U.append({"specialist": "data", "kind": kind, "path": path, "part": e["model"], "entity": e["model"]})
    for e in E:
        U.append({"specialist": "api", "kind": "route", "path": f'src/app/api/{e["slug"]}/route.ts', "entity": e["model"]})
        U.append({"specialist": "api", "kind": "id_route", "path": f'src/app/api/{e["slug"]}/[id]/route.ts', "entity": e["model"]})
    if spec["auth"]:
        for kind, path in (("auth_lib", "src/lib/auth.ts"), ("auth_register", "src/app/api/auth/register/route.ts"), ("auth_login", "src/app/api/auth/login/route.ts"),
                           ("auth_logout", "src/app/api/auth/logout/route.ts"), ("auth_me", "src/app/api/auth/me/route.ts"), ("middleware", "src/middleware.ts"),
                           ("logout_button", "src/components/LogoutButton.tsx"), ("login_page", "src/app/login/page.tsx"), ("register_page", "src/app/register/page.tsx")):
            U.append({"specialist": "auth", "kind": kind, "path": path})
    U.append({"specialist": "pages", "kind": "layout", "path": "src/app/layout.tsx"})
    U.append({"specialist": "pages", "kind": "dashboard", "path": "src/app/page.tsx"})
    for e in E:
        U.append({"specialist": "pages", "kind": "list_page", "path": f'src/app/{e["slug"]}/page.tsx', "entity": e["model"]})
        U.append({"specialist": "pages", "kind": "detail_page", "path": f'src/app/{e["slug"]}/[id]/page.tsx', "entity": e["model"]})
    for e in E:
        U.append({"specialist": "ui", "kind": "table", "path": f'src/components/{e["model"]}Table.tsx', "entity": e["model"]})
        U.append({"specialist": "ui", "kind": "form", "path": f'src/components/{e["model"]}Form.tsx', "entity": e["model"]})
    return U

def unit_prompt(spec, u):
    ctx = unit_ctx(spec, u)
    return "// spec: " + dumps(ctx) + "\n" + names_of(ctx) + "// file: " + u["path"] + ("\n// part: " + u["part"] if u.get("part") else "") + "\n"

CONST_RE = re.compile(r"\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)*_OPTIONS\b")

def known_consts(spec):
    """Every enum options constant the spec defines (e.g. GYM_INDUSTRY_OPTIONS)."""
    out = []
    def walk(x):
        if isinstance(x, dict):
            for k, v in x.items():
                if k == "const" and isinstance(v, str): out.append(v)
                else: walk(v)
        elif isinstance(x, list):
            for v in x: walk(v)
    walk([compact_entity(e) for e in spec["entities"]])
    return sorted(set(out))

def canon_consts(text, consts):
    """Deterministic identifier canonicaliser. Specialists sometimes misspell an enum options constant
    (GYP_INDUSTRY_OPTIONS, CLASSGROUP_TYPE_OPTIONS). Any *_OPTIONS identifier the spec does not define is mapped to the
    defined constant with the same letters ignoring underscores, else to the closest one by edit similarity (>= 0.8)."""
    if not consts: return text, []
    squash = {c.replace("_", ""): c for c in consts}; fixed = []
    def rep(m):
        w = m.group(0)
        if w in consts: return w
        c = squash.get(w.replace("_", ""))
        if c is None:
            best = max(consts, key=lambda k: difflib.SequenceMatcher(None, w, k).ratio())
            c = best if difflib.SequenceMatcher(None, w, best).ratio() >= 0.8 else None
        if c is None: return w
        fixed.append((w, c)); return c
    return CONST_RE.sub(rep, text), fixed
