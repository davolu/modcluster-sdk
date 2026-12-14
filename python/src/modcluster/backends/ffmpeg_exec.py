"""ModCluster video/ffmpeg-scripts safe executor (the same rules as the executor published with the open weights).

Runs a script produced by the FFmpeg specialist WITHOUT executing it as Python. The script is parsed with ast and only
this subset is accepted:
  import subprocess | def run(cmd): ... (the standard helper, ignored) | NAME = <safe arithmetic / string / f-string>
  run([<str | number | NAME | f-string>, ...]) | print(...)  (the final "Done: <path>" print names the output)
Each run([...]) list is validated (ffmpeg/ffprobe only, no shell metacharacters, no URLs/protocols, no absolute paths or
'..', inputs must exist, outputs land in the output folder) and executed with subprocess (no shell), in order, with a
per-step timeout, stopping at the first error. The final output is verified with ffprobe.
"""
import ast, json, math, os, re, shutil, subprocess, sys, time

ALLOWED_BIN = {"ffmpeg", "ffprobe"}
FLAG_OPTS = {"-y", "-n", "-an", "-vn", "-sn", "-dn", "-shortest", "-hide_banner", "-nostdin", "-stats", "-nostats",
             "-copyts", "-re", "-accurate_seek", "-noaccurate_seek", "-ignore_unknown", "-autorotate", "-noautorotate"}
FILTER_OPTS = {"-vf", "-af", "-filter_complex", "-lavfi", "-filter:v", "-filter:a"}
BANNED_OPTS = {"-dump_attachment", "-attach", "-filter_script", "-filter_complex_script", "-progress", "-vstats_file",
               "-report", "-protocol_whitelist", "-safe", "-f_strict", "-init_hw_device", "-filter_hw_device"}
PATH_OPTS = {"-passlogfile"}   # option values that are paths (validated like outputs)
PROTO = re.compile(r"^(https?|rtmps?|rtsp|rtp|srt|ftp|sftp|tcp|udp|tls|file|pipe|concat|concatf|subfile|data|crypto|async|cache|"
                   r"tee|unix|gopher|ipfs|ipns|hls|httpproxy|mmsh|mmst|icecast|zmq|fd|bluray|smb|prompeg|libssh|librist|sctp):", re.I)
META = set("`$|&<>\n\r\x00")
FILTER_FILE_KEYS = re.compile(r"(?:^|[,;:\[\]=\s])(?:subtitles|ass|movie|amovie)=('?)([^:,;'\]]+)\1|(?:fontfile|textfile|filename|f)=('?)([^:,;'\]]+)\3")
SAFE_FUNCS = {"int": int, "float": float, "round": round, "max": max, "min": min, "abs": abs, "str": str, "math.ceil": math.ceil,
              "math.floor": math.floor}


class ScriptRejected(Exception):
    pass


def _eval(node, env):
    """Evaluate a tiny, side-effect-free expression language (numbers, strings, + - * / // % **, safe calls, f-strings)."""
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float, str)) and not isinstance(node.value, bool):
        return node.value
    if isinstance(node, ast.Name):
        if node.id not in env: raise ScriptRejected(f"unknown name {node.id!r}")
        return env[node.id]
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        v = _eval(node.operand, env)
        if not isinstance(v, (int, float)): raise ScriptRejected("unary op on non-number")
        return -v if isinstance(node.op, ast.USub) else v
    if isinstance(node, ast.BinOp):
        a, b = _eval(node.left, env), _eval(node.right, env)
        if isinstance(node.op, ast.Add) and isinstance(a, str) and isinstance(b, str): return a + b
        if not all(isinstance(v, (int, float)) for v in (a, b)): raise ScriptRejected("arithmetic on non-numbers")
        ops = {ast.Add: lambda: a + b, ast.Sub: lambda: a - b, ast.Mult: lambda: a * b, ast.Div: lambda: a / b,
               ast.FloorDiv: lambda: a // b, ast.Mod: lambda: a % b, ast.Pow: lambda: a ** b if abs(b) <= 8 else None}
        f = ops.get(type(node.op))
        if f is None: raise ScriptRejected("operator not allowed")
        r = f()
        if r is None or (isinstance(r, (int, float)) and abs(r) > 1e12): raise ScriptRejected("number out of range")
        return r
    if isinstance(node, ast.Call) and not node.keywords:
        fn = node.func
        name = fn.id if isinstance(fn, ast.Name) else (f"{fn.value.id}.{fn.attr}" if isinstance(fn, ast.Attribute) and isinstance(fn.value, ast.Name) else None)
        if name not in SAFE_FUNCS: raise ScriptRejected(f"call to {name!r} not allowed")
        args = [_eval(a, env) for a in node.args]
        if len(args) > 3: raise ScriptRejected("too many args")
        return SAFE_FUNCS[name](*args)
    if isinstance(node, ast.JoinedStr):
        out = []
        for v in node.values:
            if isinstance(v, ast.Constant): out.append(str(v.value))
            elif isinstance(v, ast.FormattedValue):
                val = _eval(v.value, env)
                spec = _eval(v.format_spec, env) if v.format_spec is not None else ""
                if v.conversion not in (-1,): raise ScriptRejected("f-string conversion not allowed")
                out.append(format(val, spec))
            else: raise ScriptRejected("bad f-string")
        return "".join(out)
    raise ScriptRejected(f"expression not allowed: {ast.dump(node)[:80]}")


def parse_script(script):
    """Return (commands, final_output) from a generated script, or raise ScriptRejected."""
    try: tree = ast.parse(script)
    except SyntaxError as e: raise ScriptRejected(f"syntax error: {e}")
    env, cmds, final = {}, [], None
    for st in tree.body:
        if isinstance(st, ast.Import) and all(a.name in ("subprocess", "math") for a in st.names): continue
        if isinstance(st, ast.FunctionDef) and st.name == "run": continue
        if isinstance(st, ast.Assign) and len(st.targets) == 1 and isinstance(st.targets[0], ast.Name):
            n = st.targets[0].id
            if n in ("run", "print", "subprocess") or n.startswith("_"): raise ScriptRejected(f"cannot assign {n}")
            env[n] = _eval(st.value, env); continue
        if isinstance(st, ast.Expr) and isinstance(st.value, ast.Call) and isinstance(st.value.func, ast.Name):
            c = st.value
            if c.func.id == "run" and len(c.args) == 1 and not c.keywords and isinstance(c.args[0], ast.List):
                cmd = []
                for el in c.args[0].elts:
                    v = _eval(el, env)
                    cmd.append(str(v))
                cmds.append(cmd); continue
            if c.func.id == "print":
                for a in c.args:
                    try: s = _eval(a, env)
                    except ScriptRejected: continue
                    if isinstance(s, str) and s.startswith("Done:"): final = s[5:].strip()
                continue
        raise ScriptRejected(f"statement not allowed at line {getattr(st, 'lineno', '?')}: {ast.dump(st)[:80]}")
    if not cmds: raise ScriptRejected("no run([...]) commands found")
    return cmds, final


def _check_rel_path(p, what):
    if not p or p.startswith(("/", "~", "\\")) or re.match(r"^[A-Za-z]:[\\/]", p): raise ScriptRejected(f"{what} path not allowed (absolute): {p!r}")
    if ".." in re.split(r"[\\/]", p): raise ScriptRejected(f"{what} path not allowed (parent dir): {p!r}")
    if PROTO.match(p) or "://" in p: raise ScriptRejected(f"{what} looks like a URL/protocol: {p!r}")


def _pattern_exists(path):
    if "%" not in path: return os.path.exists(path)
    rx = re.compile("^" + re.sub(r"%0?(\d*)d", lambda m: r"\d{%s}" % m.group(1) if m.group(1) else r"\d+", re.escape(path).replace("\\%", "%")) + "$")
    d = os.path.dirname(path) or "."
    return os.path.isdir(d) and any(rx.match(os.path.join(os.path.dirname(path), f) if os.path.dirname(path) else f) for f in os.listdir(d))


def plan_commands(cmds, workdir, outdir, which=shutil.which):
    """Validate and resolve every command. Returns list of dicts with argv (resolved), inputs, outputs."""
    workdir, outdir = os.path.abspath(workdir), os.path.abspath(outdir)
    produced, plans = set(), []
    for si, cmd in enumerate(cmds, 1):
        if not cmd or cmd[0] not in ALLOWED_BIN: raise ScriptRejected(f"step {si}: only ffmpeg/ffprobe may run, got {cmd[:1]}")
        exe = which(cmd[0])
        if not exe: raise ScriptRejected(f"{cmd[0]} is not installed")
        argv, ins, outs, i, prev_f_null = [exe, "-nostdin", "-hide_banner"] if cmd[0] == "ffmpeg" else [exe, "-hide_banner"], [], [], 1, False
        while i < len(cmd):
            a = cmd[i]
            if any(ch in META for ch in a): raise ScriptRejected(f"step {si}: shell metacharacter in {a!r}")
            if PROTO.match(a) or "://" in a: raise ScriptRejected(f"step {si}: URLs/protocols are not allowed: {a!r}")
            if ";" in a: raise ScriptRejected(f"step {si}: ';' only allowed inside filter graphs: {a!r}")
            if a.startswith("-") and a != "-":
                opt = a.split(":")[0] if a.startswith(("-c:", "-b:", "-q:", "-filter:", "-codec:", "-disposition:", "-metadata:")) else a
                if a in BANNED_OPTS or opt in BANNED_OPTS: raise ScriptRejected(f"step {si}: option {a} not allowed")
                if a in FLAG_OPTS: argv.append(a); i += 1; continue
                if i + 1 >= len(cmd): raise ScriptRejected(f"step {si}: option {a} has no value")
                v = cmd[i + 1]
                if any(ch in META for ch in v): raise ScriptRejected(f"step {si}: shell metacharacter in {v!r}")
                if PROTO.match(v) or "://" in v: raise ScriptRejected(f"step {si}: URLs/protocols are not allowed: {v!r}")
                if ";" in v and a not in FILTER_OPTS: raise ScriptRejected(f"step {si}: ';' only allowed inside filter graphs")
                if a == "-f" and v == "lavfi": raise ScriptRejected(f"step {si}: lavfi input devices are not allowed")
                if a in FILTER_OPTS:
                    for m in FILTER_FILE_KEYS.finditer(v):
                        fp = m.group(2) or m.group(4)
                        if m.group(4) is not None and not re.search(r"(fontfile|textfile|filename)=", m.group(0)): continue
                        _check_rel_path(fp, "filter file")
                        if not (os.path.exists(os.path.join(outdir, fp)) or os.path.exists(os.path.join(workdir, fp))):
                            raise ScriptRejected(f"step {si}: file used in filter not found: {fp}")
                    if re.search(r"(^|[,;\]])\s*a?movie=", v): raise ScriptRejected(f"step {si}: movie/amovie sources not allowed")
                if a == "-i":
                    _check_rel_path(v, "input")
                    if v in produced: argv += [a, os.path.join(outdir, v)]
                    elif _pattern_exists(os.path.join(workdir, v)): argv += [a, os.path.join(workdir, v)]
                    elif _pattern_exists(os.path.join(outdir, v)): argv += [a, os.path.join(outdir, v)]
                    else: raise ScriptRejected(f"step {si}: input file not found: {v}")
                    ins.append(v)
                elif a in PATH_OPTS:
                    _check_rel_path(v, "log"); argv += [a, os.path.join(outdir, v)]
                else: argv += [a, v]
                prev_f_null = (a == "-f" and v == "null")
                i += 2; continue
            if a == "-":
                if not prev_f_null: raise ScriptRejected(f"step {si}: '-' output only allowed with -f null")
                argv.append(a); outs.append(None); i += 1; continue
            _check_rel_path(a, "output")
            if cmd[0] == "ffprobe":
                if not (os.path.exists(os.path.join(outdir, a)) or os.path.exists(os.path.join(workdir, a))): raise ScriptRejected(f"step {si}: file not found: {a}")
                argv.append(os.path.join(outdir, a) if os.path.exists(os.path.join(outdir, a)) else os.path.join(workdir, a)); i += 1; continue
            dst = os.path.join(outdir, a)
            if os.path.abspath(dst) == os.path.abspath(os.path.join(workdir, a)) and os.path.exists(dst) and a not in produced:
                raise ScriptRejected(f"step {si}: refusing to overwrite an existing input file: {a}")
            if a in ins: raise ScriptRejected(f"step {si}: output is the same as an input: {a}")
            argv.append(dst); outs.append(a); produced.add(a); i += 1
        if cmd[0] == "ffmpeg" and not [o for o in outs if o is not None] and None not in outs: raise ScriptRejected(f"step {si}: no output file")
        plans.append({"step": si, "cmd": cmd, "argv": argv, "inputs": ins, "outputs": [o for o in outs if o]})
    return plans


def probe(path):
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", path], capture_output=True, text=True, timeout=60)
        j = json.loads(r.stdout or "{}")
    except Exception: return None
    if "format" not in j: return None
    v = next((s for s in j.get("streams", []) if s.get("codec_type") == "video"), None)
    a = next((s for s in j.get("streams", []) if s.get("codec_type") == "audio"), None)
    def fr(x):
        try: n, d = x.split("/"); return round(float(n) / float(d), 3) if float(d) else None
        except Exception: return None
    dur = j["format"].get("duration")
    return {"duration": round(float(dur), 3) if dur not in (None, "N/A") else None, "size_bytes": int(j["format"].get("size", 0) or os.path.getsize(path)),
            "format": j["format"].get("format_name"), "width": v and v.get("width"), "height": v and v.get("height"),
            "vcodec": v and v.get("codec_name"), "fps": v and fr(v.get("avg_frame_rate", "0/0")), "acodec": a and a.get("codec_name"),
            "has_audio": a is not None, "has_video": v is not None, "nb_frames": v and v.get("nb_frames")}


def run_ffmpeg_script(script, workdir=".", outdir=None, dry_run=False, keep_intermediates=False, timeout=600, log=print):
    """Validate and run a generated FFmpeg script. Returns a result dict (never raises for script errors)."""
    outdir = outdir or workdir
    res = {"ok": False, "dry_run": dry_run, "steps": [], "output": None, "probe": None, "error": None}
    try:
        cmds, final = parse_script(script)
        os.makedirs(outdir, exist_ok=True)
        plans = plan_commands(cmds, workdir, outdir) if not dry_run else None
    except ScriptRejected as e:
        res["error"] = f"rejected: {e}"; log(f"Rejected: {e}"); return res
    if dry_run:
        try:
            # validate against a scratch view: inputs must exist in workdir (or be produced by an earlier step)
            plans = plan_commands(cmds, workdir, outdir)
        except ScriptRejected as e:
            res["error"] = f"rejected: {e}"; log(f"Rejected: {e}"); return res
        for p in plans:
            log(f"[step {p['step']}/{len(plans)}] " + " ".join(p["cmd"])); res["steps"].append({"step": p["step"], "cmd": p["cmd"], "status": "planned"})
        res["ok"] = True; res["output"] = final or (plans[-1]["outputs"][-1] if plans[-1]["outputs"] else None); return res
    t_all = time.time()
    for p in plans:
        os.makedirs(outdir, exist_ok=True)
        for o in p["outputs"]:
            d = os.path.dirname(os.path.join(outdir, o)); os.makedirs(d, exist_ok=True)
        log(f"[step {p['step']}/{len(plans)}] Running: " + " ".join(p["cmd"]))
        t0 = time.time()
        try:
            r = subprocess.run(p["argv"], cwd=outdir, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            res["steps"].append({"step": p["step"], "cmd": p["cmd"], "status": "timeout", "seconds": round(time.time() - t0, 2)})
            res["error"] = f"step {p['step']} timed out after {timeout}s"; log(res["error"]); return res
        st = {"step": p["step"], "cmd": p["cmd"], "status": "ok" if r.returncode == 0 else "failed", "seconds": round(time.time() - t0, 2), "returncode": r.returncode}
        if r.returncode != 0:
            st["stderr_tail"] = r.stderr[-1500:]; res["steps"].append(st)
            res["error"] = f"step {p['step']} failed (exit {r.returncode})"; log(res["error"] + "\n" + r.stderr[-600:]); return res
        res["steps"].append(st); log(f"[step {p['step']}/{len(plans)}] done in {st['seconds']}s")
    out = final if final else (plans[-1]["outputs"][-1] if plans[-1]["outputs"] else None)
    res["output"] = out
    outp = os.path.join(outdir, out) if out else None
    if outp and "%" not in out:
        res["probe"] = probe(outp)
        if res["probe"] is None: res["error"] = f"final output {out} missing or unreadable"; log(res["error"]); return res
        pr = res["probe"]
        log(f"Output {out}: duration {pr['duration']}s, " + (f"{pr['width']}x{pr['height']}, " if pr['width'] else "") + f"{pr['size_bytes'] / 1e6:.2f} MB")
    elif outp:
        n = sum(1 for _ in os.listdir(os.path.dirname(outp) or outdir) if _pattern_exists(outp))
        res["probe"] = {"pattern": out}
    if not keep_intermediates:
        keep = {out}
        for p in plans:
            for o in p["outputs"]:
                b = os.path.basename(o)
                if o not in keep and re.match(r"^step\d+_", b) and os.path.exists(os.path.join(outdir, o)): os.remove(os.path.join(outdir, o))
        for f in os.listdir(outdir):
            if re.match(r"^(ffmpeg2pass|step\d+_pass).*\.(log|log\.mbtree|log\.temp|log\.cutree)$", f): os.remove(os.path.join(outdir, f))
    res["ok"] = True; res["seconds"] = round(time.time() - t_all, 2); return res


