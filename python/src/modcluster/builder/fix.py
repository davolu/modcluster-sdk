"""Compiler error parsing and the prompt format for the build fixer, plus a deterministic
'Did you mean X?' quick-fix taken straight from the TypeScript compiler's own suggestion."""
from __future__ import annotations

import difflib
import re

TSERR = re.compile(r"^(?P<file>[^\s(][^(]*)\((?P<line>\d+),(?P<col>\d+)\): error (?P<code>TS\d+): (?P<msg>.*)$", re.M)

PERR = re.compile(r"-->\s+(?P<file>prisma/schema\.prisma):(?P<line>\d+)")

IMPORT_CODES = ("TS2304", "TS2552", "TS2307", "TS2305", "TS2724", "TS2614", "TS2613")

def first_error(log, kind):
    if kind == "tsc":
        m = TSERR.search(log)
        if not m: return None
        return {"file": m["file"].strip(), "line": int(m["line"]), "code": m["code"], "text": m.group(0).strip()[:400]}
    if kind == "prisma":
        m = PERR.search(log)
        if not m: return None
        em = re.search(r"error: (.*)", log)
        return {"file": m["file"], "line": int(m["line"]), "code": "PRISMA", "text": ("error: " + em.group(1) if em else "prisma error")[:400]}
    m = re.search(r"\./(src/[^\s:]+\.tsx?)(?::(\d+):(\d+))?", log)
    if not m: return None
    em = re.search(r"(Type error: .*|Error: .*|error .*)", log)
    return {"file": m.group(1), "line": int(m.group(2) or 1), "code": "NEXT", "text": (em.group(1) if em else "next build error")[:400]}

def window(lines, err, radius=8):
    n = len(lines)
    if err["code"] in IMPORT_CODES and lines and lines[0].startswith(('"use client"', "import")):
        last = 0
        for i, l in enumerate(lines):
            if l.startswith("import ") or l.startswith('"use client"') or l == "": last = i
            else: break
        if err["line"] <= last + 1: return 1, max(1, last)
    return max(1, err["line"] - radius), min(n, err["line"] + radius)

def fixer_prompt(names, path, err, lines, a, b):
    return ("// fix: " + path + "\n// error: " + err["text"] + "\n" + names + "// lines " + str(a) + "-" + str(b) + ":\n" + "\n".join(lines[a - 1:b]) + "\n// fixed:\n")


DYM = re.compile(r"^(?P<file>[^\s(][^(]*)\((?P<line>\d+),(?P<col>\d+)\): error (?P<code>TS2552|TS2551): (?:Cannot find name|Property) '(?P<bad>[A-Za-z_$][\w$]*)'.*?Did you mean '(?P<good>[A-Za-z_$][\w$]*)'\?", re.M)

def quickfix_did_you_mean(log, files):
    """Deterministic compiler quick-fix: apply tsc's own 'Did you mean X?' suggestion for TS2552/TS2551 name typos,
    exactly at the reported line/column, only when the suggestion is a close spelling (similarity >= 0.75)."""
    done = []
    for m in DYM.finditer(log):
        f, ln, col, bad, good = m["file"].strip(), int(m["line"]), int(m["col"]), m["bad"], m["good"]
        if f not in files or difflib.SequenceMatcher(None, bad, good).ratio() < 0.75: continue
        ls = files[f].split("\n")
        if ln > len(ls): continue
        l = ls[ln - 1]; i = col - 1
        if l[i:i + len(bad)] != bad: continue
        ls[ln - 1] = l[:i] + good + l[i + len(bad):]; files[f] = "\n".join(ls)
        done.append({"file": f, "line": ln, "from": bad, "to": good})
    return done
