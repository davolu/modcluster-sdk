"""Parser for the compact app-plan format the spec planner and spec extractor emit."""
from __future__ import annotations

import re

from .spec import TYPES, pascal

def wl(s): return re.findall(r"[a-z0-9]+", s.lower().replace("_", " "))

def title_words(ws): return " ".join(w.capitalize() for w in ws)

def field_from(label, typ, required=True, options=None):
    ws = wl(label)
    if not ws or ws[0][0].isdigit() or typ not in TYPES: return None
    f = {"name": ws[0] + "".join(w.capitalize() for w in ws[1:]), "label": title_words(ws), "type": typ, "required": bool(required) if typ not in ("boolean", "enum") else True}
    if typ == "enum":
        opts = list(dict.fromkeys(re.sub(r"[^a-z0-9_]", "", "_".join(wl(o))) for o in (options or []) if isinstance(o, str)))
        opts = [o for o in opts if o and not o[0].isdigit()]
        if len(opts) < 2: return None
        f["options"] = opts[:6]
    return f

def from_dsl(text):
    """DSL -> raw v2 (deterministic). Returns None if unusable."""
    title, auth, ents, cur = None, False, [], None
    for line in text.split("\n"):
        line = line.strip()
        if line.startswith("title:"): title = title_words(wl(line[6:]))
        elif line.startswith("auth:"): auth = "yes" in line[5:]
        elif line.startswith("entity:"):
            ws = wl(line[7:])
            if ws:
                nm = pascal(" ".join(ws)); prev = [e for e in ents if e["entity"] == nm]
                if prev: cur = prev[0]
                else: cur = {"entity": nm, "words": " ".join(ws), "fields": [], "parents": []}; ents.append(cur)
        elif line.startswith("- ") and cur is not None and ":" in line:
            lab, rest = line[2:].split(":", 1); rest = rest.strip(); opt = rest.endswith(" optional")
            if opt: rest = rest[:-9].strip()
            if rest.startswith("ref "):
                cur["parents"].append({"to": pascal(rest[4:]), "required": not opt}); continue
            typ = rest.split(" ", 1)[0]
            options = [o.strip() for o in rest.split(" ", 1)[1].split(",")] if typ == "enum" and " " in rest else None
            f = field_from(lab, typ, not opt, options)
            if f and f["name"] not in [x["name"] for x in cur["fields"]]: cur["fields"].append(f)
    ents = [e for e in ents if e["fields"]]
    known = {e["entity"] for e in ents}
    for e in ents:
        seen = set(); e["parents"] = [p for p in e["parents"] if p["to"] in known and p["to"] != e["entity"] and not (p["to"] in seen or seen.add(p["to"]))]
    if not title or not ents: return None
    return {"title": title, "auth": auth, "entities": ents}
