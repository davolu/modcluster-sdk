"""Local runtime for video/ffmpeg-scripts: a plain-English video/audio edit request in, a step-by-step FFmpeg script out.

The weights are the public int4 .cr4g file (116M Mamba + identifier Copy-Head) and run on the same native cr4gen runtime as
the App Builder specialists (bundled in the platform wheels). The script is never executed here: it is parsed and every
command is checked with the safe executor rules (ffmpeg/ffprobe only, no shell metacharacters, no URLs, no absolute paths).

Input (same as the hosted API):
    {"request": "...", "files": ["clip.mp4" | "/path/to/clip.mp4" | {"name", "kind", "duration_s", "width", "height", "fps",
     "has_audio", "size_mb"}], "previous": {"request": "...", "output": <file>}, "max_new_tokens": 900}
or just the request string. A file given as a path that exists is described with ffprobe when it is installed.
Output: {"model", "script", "commands", "output_file", "checks": {"safe", "error"}, "usage"}
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from ..errors import BackendUnavailableError
from . import ffmpeg_exec
from .base import Backend

MODEL_ID = "video/ffmpeg-scripts"
IMAGE_EXT = (".png", ".jpg", ".jpeg", ".bmp", ".webp")
AUDIO_EXT = (".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".opus")


def _num(x: Any) -> Optional[float]:
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _probe(path: str) -> Optional[Dict[str, Any]]:
    if not shutil.which("ffprobe"):
        return None
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", path],
                           capture_output=True, text=True, timeout=60)
        j = json.loads(r.stdout or "{}")
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    if "format" not in j:
        return None
    v = next((s for s in j.get("streams", []) if s.get("codec_type") == "video"), None)
    a = next((s for s in j.get("streams", []) if s.get("codec_type") == "audio"), None)
    fps = None
    if v:
        try:
            n, d = v.get("avg_frame_rate", "0/0").split("/")
            fps = float(n) / float(d) if float(d) else None
        except (ValueError, ZeroDivisionError):
            fps = None
    name = os.path.basename(path)
    dur = j["format"].get("duration")
    info: Dict[str, Any] = {"name": name, "duration_s": _num(dur) if dur not in (None, "N/A") else None,
                            "size_mb": os.path.getsize(path) / 1e6, "has_audio": a is not None}
    if v and not name.lower().endswith(IMAGE_EXT):
        info.update(kind="video", width=v.get("width"), height=v.get("height"), fps=fps)
    elif v:
        info.update(kind="image", width=v.get("width"), height=v.get("height"))
    elif a:
        info.update(kind="audio")
    return info


def fact_line(f: Any) -> Tuple[str, str]:
    """(file name, 'Files:' line) in the format the model was trained on."""
    if isinstance(f, str):
        f = (_probe(f) or {"name": f}) if os.path.isfile(f) else {"name": f}
    if not isinstance(f, dict) or not isinstance(f.get("name"), str) or not f["name"].strip():
        raise ValueError("each file needs a name")
    name = os.path.basename(f["name"].strip())
    kind = (f.get("kind") or "").lower()
    dur, w, h, fps, size = _num(f.get("duration_s")), f.get("width"), f.get("height"), _num(f.get("fps")), _num(f.get("size_mb"))
    if not kind:
        low = name.lower()
        kind = "image" if low.endswith(IMAGE_EXT) else ("audio" if low.endswith(AUDIO_EXT) else ("video" if dur is not None and w else ""))
    if kind == "video" and dur is not None and w and h:
        audio = "yes" if f.get("has_audio", True) else "no"
        return name, "- %s: video, %.1f s, %dx%d, %g fps, audio: %s, %.1f MB" % (name, dur, int(w), int(h), round(fps or 0, 2), audio, size or 0)
    if kind == "image" and w and h:
        return name, "- %s: image, %dx%d" % (name, int(w), int(h))
    if kind == "audio" and dur is not None:
        return name, "- %s: audio, %.1f s, %.1f MB" % (name, dur, size or 0)
    return name, "- %s" % name


def build_prompt(request: str, file_lines: List[str], prev: Optional[Tuple[str, str]] = None) -> str:
    s = '"""\n'
    if prev:
        s += "Previous request: %s\nPrevious output:\n%s\n" % prev
    s += "FFmpeg request: %s\n" % request
    if file_lines:
        s += "Files:\n" + "\n".join(file_lines) + "\n"
    return s + '"""\n'


def prepare(input_data: Any) -> Tuple[str, List[str], int]:
    """Validate the input; return (prompt, input file names, max_new_tokens)."""
    body = {"request": input_data} if isinstance(input_data, str) else input_data
    if not isinstance(body, dict):
        raise ValueError("input must be a request string or {request, files, previous}")
    req = body.get("request")
    if not isinstance(req, str) or not req.strip():
        raise ValueError("request must be a non-empty string")
    files = body.get("files") or []
    if not isinstance(files, list):
        raise ValueError("files must be a list")
    parsed = [fact_line(f) for f in files]
    prev = None
    p = body.get("previous")
    if p:
        if not isinstance(p, dict) or not isinstance(p.get("request"), str) or not p.get("output"):
            raise ValueError("previous needs {request, output}")
        pn, pl = fact_line(p["output"])
        prev = (p["request"].strip(), pl)
        parsed.append((pn, ""))
    max_new = max(32, min(int(body.get("max_new_tokens") or 900), 900))
    return build_prompt(req.strip(), [line for _, line in parsed if line], prev), [n for n, _ in parsed], max_new


def check_script(script: str, names: List[str]) -> Tuple[List[List[str]], Optional[str], Dict[str, Any]]:
    """Parse the script and check every command against placeholder files named like the inputs. Never runs anything."""
    try:
        commands, out = ffmpeg_exec.parse_script(script)
    except ffmpeg_exec.ScriptRejected as e:
        return [], None, {"safe": False, "error": str(e)}
    d = tempfile.mkdtemp(prefix="mcff-")
    try:
        for n in names:
            open(os.path.join(d, n), "wb").close()
        ffmpeg_exec.plan_commands(commands, d, d, which=lambda b: b)
        return commands, out, {"safe": True, "error": None}
    except ffmpeg_exec.ScriptRejected as e:
        return commands, out, {"safe": False, "error": str(e)}
    finally:
        shutil.rmtree(d, ignore_errors=True)


class FFmpegScriptsBackend(Backend):
    name = "ffmpeg-scripts"

    def __init__(self, spec: Dict[str, Any], paths: List[str], threads: Optional[int] = None):
        super().__init__(spec, paths, threads)
        try:
            self.model_path = next(p for p in paths if p.endswith(".cr4g"))
            self.mask_path = next(p for p in paths if p.endswith(".u8"))
            tok = next(p for p in paths if p.endswith("tokenizer.json"))
        except StopIteration:
            raise BackendUnavailableError("%s needs the .cr4g weights, ident_mask.u8 and tokenizer.json" % spec["id"]) from None
        try:
            from tokenizers import Tokenizer  # type: ignore
        except ImportError:
            raise BackendUnavailableError('%s runs locally with the tokenizers package: pip install "modcluster[tokenizers]"' % spec["id"]) from None
        self.tokenizer = Tokenizer.from_file(tok)
        self._proc: Optional[subprocess.Popen] = None
        self._lock = threading.Lock()

    def _start(self) -> subprocess.Popen:
        from ..builder.runtime import ensure_runtime

        cache = os.path.abspath(os.path.expanduser(os.environ.get("MODCLUSTER_CACHE") or "~/.cache/modcluster"))
        exe, _ = ensure_runtime(cache)
        threads = max(1, int(self.threads or 1))
        p = subprocess.Popen([exe, self.model_path, self.mask_path, str(threads)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, bufsize=1)
        assert p.stderr is not None
        line = p.stderr.readline()
        if not line.startswith("{"):
            p.kill()
            raise BackendUnavailableError("the cr4gen runtime could not load %s: %s" % (self.model_path, line.strip()[:200]))
        return p

    def run(self, input_data: Any, **kwargs: Any) -> Any:
        try:
            prompt, names, max_new = prepare(input_data)
        except ValueError as e:
            raise ValueError("%s: %s" % (MODEL_ID, e)) from None
        ids = self.tokenizer.encode(prompt).ids
        t = time.time()
        with self._lock:
            if self._proc is None or self._proc.poll() is not None:
                self._proc = self._start()
            assert self._proc.stdin and self._proc.stdout
            self._proc.stdin.write("G %d %d %s\n" % (max_new, len(ids), " ".join(map(str, ids))))
            self._proc.stdin.flush()
            parts = self._proc.stdout.readline().split()
        if not parts or parts[0] != "O":
            raise BackendUnavailableError("the cr4gen runtime stopped while generating")
        k = int(parts[1])
        out = [int(x) for x in parts[2:2 + k]]
        decode_s = float(parts[3 + k])
        if out and out[-1] == 0:
            out = out[:-1]
        script = self.tokenizer.decode(out)
        commands, output_file, checks = check_script(script, names)
        return {"model": MODEL_ID, "script": script, "commands": commands, "output_file": output_file, "checks": checks,
                "usage": {"prompt_tokens": len(ids), "new_tokens": len(out), "latency_s": round(time.time() - t, 3),
                          "tok_per_s": round(len(out) / max(1e-9, decode_s), 1)}}

    def close(self) -> None:
        p, self._proc = self._proc, None
        if p is not None and p.poll() is None:
            try:
                assert p.stdin is not None
                p.stdin.write("Q\n")
                p.stdin.flush()
                p.wait(timeout=10)
            except Exception:
                p.kill()
