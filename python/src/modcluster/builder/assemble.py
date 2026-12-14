"""Deterministic assembly of generated units into a full Next.js + Prisma + SQLite project:
joins the per-record schema, type and validator blocks, and adds headers, seed data, app config and styles."""
from __future__ import annotations

from .spec import q

SCHEMA_HEAD = 'generator client {\n  provider = "prisma-client-js"\n  output   = "../src/generated/prisma"\n}\n\ndatasource db {\n  provider = "sqlite"\n  url      = env("DATABASE_URL")\n}\n'

def assemble_schema(spec, blocks):
    return SCHEMA_HEAD + ("\n" + blocks["User"] if spec["auth"] else "") + "".join("\n" + blocks[e["model"]] for e in spec["entities"])

def assemble_types(spec, blocks): return "\n".join(blocks[e["model"]] for e in spec["entities"])

def assemble_validators(spec, blocks):
    consts = [f["const"] for e in spec["entities"] for f in e["fields"] if f["type"] == "enum"]
    head = 'import { z } from "zod";\n' + ('import { ' + ", ".join(consts) + ' } from "./types";\n' if consts else "")
    return head + "".join("\n" + blocks[e["model"]] for e in spec["entities"])

THEME_TOGGLE = '''"use client";

import { useEffect, useState } from "react";

export default function ThemeToggle() {
  const [dark, setDark] = useState(false);

  useEffect(() => {
    const saved = localStorage.getItem("theme") === "dark";
    setDark(saved);
    document.documentElement.classList.toggle("dark", saved);
  }, []);

  function toggle() {
    const next = !dark;
    setDark(next);
    document.documentElement.classList.toggle("dark", next);
    localStorage.setItem("theme", next ? "dark" : "light");
  }

  return (
    <button onClick={toggle} className="w-full rounded border px-3 py-2 text-left text-sm hover:bg-slate-100">
      {dark ? "Light mode" : "Dark mode"}
    </button>
  );
}
'''

GLOBALS = '@import "tailwindcss";\n\nbody {\n  @apply bg-slate-50 text-slate-900;\n}\n'

GLOBALS_DARK = GLOBALS + '\n@custom-variant dark (&:where(.dark, .dark *));\n\n.dark body {\n  @apply bg-slate-900 text-slate-100;\n}\n\n.dark .bg-white {\n  @apply bg-slate-800;\n}\n\n.dark .bg-slate-100 {\n  @apply bg-slate-700;\n}\n\n.dark input,\n.dark select,\n.dark textarea {\n  @apply bg-slate-900 text-slate-100;\n}\n'

def seed_value(f):
    t = f["type"]
    if t in ("string", "text"): return q(f["label"] + " ") + " + i"
    if t == "int": return "i * 3"
    if t == "float": return "i * 12.5"
    if t == "boolean": return "i % 2 === 1"
    if t == "date": return "new Date(2026, 0, i * 3)"
    if t == "enum": return q(f["options"]) + "[(i - 1) % " + str(len(f["options"])) + "]"

def seed_mjs(spec):
    A = spec["auth"]
    L = ['import prismaPkg from "../src/generated/prisma/index.js";']
    if A: L.append('import { randomBytes, scryptSync } from "node:crypto";')
    L += ['', 'const { PrismaClient } = prismaPkg;', 'const prisma = new PrismaClient();', '']
    if A: L += ['function hashPassword(password) {', '  const salt = randomBytes(16).toString("hex");', '  return salt + ":" + scryptSync(password, salt, 64).toString("hex");', '}', '']
    L.append('async function main() {')
    if A: L += ['  const user = await prisma.user.upsert({', '    where: { email: "demo@example.com" },', '    update: {},',
                '    create: { email: "demo@example.com", name: "Demo User", passwordHash: hashPassword("demo12345") },', '  });']
    for e in spec["entities"]:
        L += [f'  const {e["pluralVar"]} = [];', '  for (let i = 1; i <= 3; i += 1) {', f'    {e["pluralVar"]}.push(', f'      await prisma.{e["var"]}.create({{', '        data: {']
        for f in e["fields"]: L.append(f'          {f["name"]}: {seed_value(f)},')
        for p in e["parents"]:
            pe = next(x for x in spec["entities"] if x["model"] == p["model"])
            L.append(f'          {p["fk"]}: {pe["pluralVar"]}[i - 1].id,')
        if A: L.append('          userId: user.id,')
        L += ['        },', '      }),', '    );', '  }']
    L += ['}', '', 'main()', '  .then(() => prisma.$disconnect())', '  .catch(async (error) => {', '    console.error(error);', '    await prisma.$disconnect();', '    process.exit(1);', '  });']
    return "\n".join(L) + "\n"

def app_config_ts(spec):
    return "export const appConfig = {\n  title: " + q(spec["title"]) + ",\n  description: " + q(spec["description"]) + ",\n  auth: " + ("true" if spec["auth"] else "false") + ",\n};\n"

def assemble(spec, outs):
    """outs: {(path, part or None): text} -> full file map (deterministic joins + headers + seed + config + feature files)."""
    files = {}
    blocks = lambda path: {pt: t for (p, pt), t in outs.items() if p == path}
    files["prisma/schema.prisma"] = assemble_schema(spec, blocks("prisma/schema.prisma"))
    files["src/lib/types.ts"] = assemble_types(spec, blocks("src/lib/types.ts"))
    files["src/lib/validators.ts"] = assemble_validators(spec, blocks("src/lib/validators.ts"))
    for (p, pt), t in outs.items():
        if pt is None: files[p] = t
    files["prisma/seed.mjs"] = seed_mjs(spec)
    files["src/lib/app-config.ts"] = app_config_ts(spec)
    files["src/app/globals.css"] = GLOBALS_DARK if spec["features"]["darkMode"] else GLOBALS
    if spec["features"]["darkMode"]: files["src/components/ThemeToggle.tsx"] = THEME_TOGGLE
    return files
