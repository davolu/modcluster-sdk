"""Regenerates docs/MODELS.md from core/registry/models.json."""
import json
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
reg = json.load(open(os.path.join(ROOT, "core", "registry", "models.json")))


def code(v):
    return "`" + (v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)).replace("|", "\\|").replace("\n", " ") + "`"


lines = ["# ModCluster model catalog", "", "Generated from core/registry/models.json. Run `modcluster info <id>` for any model.", "",
         "| Model | Status | Architecture | Backend | Size (MB) |", "| --- | --- | --- | --- | --- |"]
for m in reg["models"]:
    size = "-" if m["size_mb"] is None else "%.2f" % m["size_mb"]
    lines.append("| `%s` | %s | %s | %s | %s |" % (m["id"], m["status"], m["architecture"], m["backend"], size))
lines.append("")
for m in reg["models"]:
    lines += ["## " + m["id"], "", m.get("task", ""), "", "- Input format: " + m["input_format"]]
    if m.get("example_input") is not None:
        lines.append("- Example input: " + code(m["example_input"]))
    lines.append("- Output format: " + m["output_format"])
    if m.get("example_output") is not None:
        lines.append("- Example output (real CPU run): " + code(m["example_output"]))
    lines += ["- Status: %s. %s" % (m["status"], m.get("notes", "")), ""]
open(os.path.join(ROOT, "docs", "MODELS.md"), "w").write("\n".join(lines))
print("wrote docs/MODELS.md with %d models" % len(reg["models"]))
