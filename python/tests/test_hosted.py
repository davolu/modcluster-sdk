"""Hosted API mode, authenticated weight download, and saved credentials."""
import hashlib
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from modcluster import AuthenticationError, ModCluster, ModClusterAPIError, UnknownModelError
from modcluster.auth import resolve_api_key
from modcluster.backends.base import Backend
from modcluster.client import BACKENDS


class _Api:
    def __init__(self):
        self.calls = []
        self.base = ""
        self.run_status = 200
        self.run_error = "nope"
        self.download_status = 200
        self.download_error = "nope"
        payload = b"modcluster-weights-v1"
        self.files = {
            "secretleak_int4g64.sl4": {"body": payload, "sha256": hashlib.sha256(payload).hexdigest()},
        }


def _serve(state: _Api):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            return

        def _body(self):
            n = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(n) if n else b""
            return json.loads(raw.decode()) if raw else {}

        def _json(self, code, payload):
            data = json.dumps(payload).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            name = self.path.rsplit("/", 1)[-1]
            state.calls.append({"method": "GET", "path": self.path, "authorization": self.headers.get("Authorization"),
                                "user_agent": self.headers.get("User-Agent")})
            item = state.files.get(name)
            if not item:
                self.send_response(404)
                self.end_headers()
                return
            body = item["body"]
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            body = self._body()
            state.calls.append({"method": "POST", "path": self.path, "body": body,
                                "authorization": self.headers.get("Authorization"),
                                "user_agent": self.headers.get("User-Agent"),
                                "content_type": self.headers.get("Content-Type")})
            if self.path == "/api/v1/run":
                if state.run_status != 200:
                    return self._json(state.run_status, {"error": state.run_error})
                return self._json(200, {"model": body.get("model"), "output": {"echo": body.get("input"), "options": body.get("options")},
                                        "latency_ms": 4, "mode": "hosted"})
            if self.path == "/api/v1/models/download":
                if state.download_status != 200:
                    return self._json(state.download_status, {"error": state.download_error})
                files = [{"filename": name, "url": state.base + "/files/" + name, "sha256": item["sha256"], "size_bytes": len(item["body"])}
                         for name, item in state.files.items()]
                return self._json(200, {"model": body.get("model"), "files": files, "expires_in": 300})
            self._json(404, {"error": "not found"})

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    state.base = "http://127.0.0.1:%d" % httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd


class _EchoBackend(Backend):
    def __init__(self, spec, paths, threads=None):
        super().__init__(spec, paths, threads)
        self._bytes = 32

    @property
    def memory_bytes(self):
        return self._bytes

    def run(self, input_data, **kwargs):
        return {"echo": input_data, "path": self.paths[0]}


@pytest.fixture
def api():
    state = _Api()
    httpd = _serve(state)
    yield state
    httpd.shutdown()
    httpd.server_close()


def _posts(state, path):
    return [c for c in state.calls if c["method"] == "POST" and c["path"] == path]


def test_auto_with_api_key_calls_hosted_run(api, tmp_path, monkeypatch):
    monkeypatch.setenv("MODCLUSTER_API_KEY", "env-key")
    mc = ModCluster(cache_dir=str(tmp_path), base_url=api.base)
    out = mc.run("code-review/python-secrets", "token = 'secret'", threshold=0.2)
    assert out == {"echo": "token = 'secret'", "options": {"threshold": 0.2}}
    posts = _posts(api, "/api/v1/run")
    assert len(posts) == 1
    assert posts[0]["authorization"] == "Bearer env-key"
    assert posts[0]["user_agent"] == "modcluster-sdk/0.2.1"
    assert posts[0]["content_type"] == "application/json"
    assert posts[0]["body"]["model"] == "code-review/python-secrets"
    assert _posts(api, "/api/v1/models/download") == []


def test_auto_prefers_local_weights_over_hosted(api, tmp_path, monkeypatch):
    monkeypatch.setenv("MODCLUSTER_API_KEY", "env-key")
    monkeypatch.setitem(BACKENDS, "cr4", _EchoBackend)
    weights = tmp_path / "local.sl4"
    weights.write_bytes(b"local")
    mc = ModCluster(cache_dir=str(tmp_path / "cache"), base_url=api.base,
                    local_paths={"code-review/python-secrets": str(weights)})
    out = mc.run("code-review/python-secrets", "x")
    assert out["echo"] == "x" and out["path"] == str(weights)
    assert api.calls == []


def test_hosted_without_key_raises(tmp_path):
    mc = ModCluster(cache_dir=str(tmp_path), mode="hosted")
    with pytest.raises(AuthenticationError) as exc:
        mc.run("code-review/python-secrets", "x")
    assert "MODCLUSTER_API_KEY" in str(exc.value)
    assert "https://modcluster.com/dashboard" in str(exc.value)


def test_hosted_http_errors(api, tmp_path):
    mc = ModCluster(cache_dir=str(tmp_path), base_url=api.base, api_key="k", mode="hosted")
    api.run_status, api.run_error = 401, "invalid api key"
    with pytest.raises(AuthenticationError, match="invalid api key"):
        mc.run("code-review/python-secrets", "x")
    api.run_status, api.run_error = 403, "key revoked"
    with pytest.raises(AuthenticationError, match="key revoked"):
        mc.run("code-review/python-secrets", "x")
    api.run_status, api.run_error = 404, "Unknown model 'missing/nope'"
    with pytest.raises(UnknownModelError, match="missing/nope"):
        mc.run("missing/nope", "x")
    api.run_status, api.run_error = 500, "overloaded"
    with pytest.raises(ModClusterAPIError, match="overloaded") as exc:
        mc.run("code-review/python-secrets", "x")
    assert exc.value.status_code == 500


def test_local_mode_downloads_verifies_and_runs(api, tmp_path, monkeypatch):
    monkeypatch.setenv("MODCLUSTER_API_KEY", "download-key")
    monkeypatch.setitem(BACKENDS, "cr4", _EchoBackend)
    cache = tmp_path / "cache"
    mc = ModCluster(cache_dir=str(cache), base_url=api.base, mode="local")
    text = "STRIPE_API_KEY = 'pay_live_x'"
    out = mc.run("code-review/python-secrets", text)
    dest = cache / "code-review" / "python-secrets" / "secretleak_int4g64.sl4"
    assert dest.is_file()
    assert dest.read_bytes() == api.files["secretleak_int4g64.sl4"]["body"]
    assert not list(dest.parent.glob("*.part"))
    assert out["echo"] == text and out["path"] == str(dest)
    download = _posts(api, "/api/v1/models/download")
    assert len(download) == 1
    assert download[0]["authorization"] == "Bearer download-key"
    assert download[0]["body"] == {"model": "code-review/python-secrets"}
    assert download[0]["user_agent"] == "modcluster-sdk/0.2.1"
    gets = [c for c in api.calls if c["method"] == "GET"]
    assert len(gets) == 1 and gets[0]["authorization"] is None
    mc.unload("code-review/python-secrets")
    again = mc.run("code-review/python-secrets", text)
    assert again["path"] == str(dest)
    assert len(_posts(api, "/api/v1/models/download")) == 1


def test_sha256_mismatch_does_not_keep_partial_file(api, tmp_path, monkeypatch):
    monkeypatch.setitem(BACKENDS, "cr4", _EchoBackend)
    api.files["secretleak_int4g64.sl4"]["sha256"] = "0" * 64
    mc = ModCluster(cache_dir=str(tmp_path), base_url=api.base, api_key="k", mode="local")
    with pytest.raises(ModClusterAPIError, match="sha256 mismatch"):
        mc.run("code-review/python-secrets", "x")
    folder = tmp_path / "code-review" / "python-secrets"
    assert not (folder / "secretleak_int4g64.sl4").exists()
    assert list(folder.glob("*.part")) == []


def test_download_auth_errors(api, tmp_path):
    mc = ModCluster(cache_dir=str(tmp_path), base_url=api.base, api_key="k", mode="local")
    api.download_status, api.download_error = 403, "not allowed"
    with pytest.raises(AuthenticationError, match="not allowed"):
        mc.pull("code-review/python-secrets")
    api.download_status, api.download_error = 404, "Unknown model 'code-review/python-secrets'"
    with pytest.raises(UnknownModelError, match="python-secrets"):
        mc.pull("code-review/python-secrets")


def test_unsafe_download_filename_is_rejected(api, tmp_path):
    api.files.clear()
    api.files["../outside.bin"] = {"body": b"nope", "sha256": hashlib.sha256(b"nope").hexdigest()}
    mc = ModCluster(cache_dir=str(tmp_path / "cache"), base_url=api.base, api_key="k", mode="local")
    with pytest.raises(ModClusterAPIError, match="unsafe filename"):
        mc.pull("code-review/python-secrets")
    assert not (tmp_path / "outside.bin").exists()


def test_login_logout_and_credential_resolution(api, tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("MODCLUSTER_API_KEY", raising=False)
    from test_cli import cli

    saved = cli("login", "--api-key", "saved-key")
    assert saved.returncode == 0, saved.stderr
    path = home / ".modcluster" / "credentials.json"
    assert json.loads(path.read_text()) == {"api_key": "saved-key"}
    assert path.stat().st_mode & 0o777 == 0o600
    assert "saved-key" == resolve_api_key(None)
    assert resolve_api_key("explicit-key") == "explicit-key"
    monkeypatch.setenv("MODCLUSTER_API_KEY", "env-key")
    assert resolve_api_key(None) == "env-key"
    monkeypatch.delenv("MODCLUSTER_API_KEY", raising=False)

    monkeypatch.setitem(BACKENDS, "cr4", _EchoBackend)
    mc = ModCluster(cache_dir=str(tmp_path / "cache"), base_url=api.base, mode="hosted")
    out = mc.run("code-review/python-secrets", "from file")
    assert out["echo"] == "from file"
    assert _posts(api, "/api/v1/run")[-1]["authorization"] == "Bearer saved-key"

    removed = cli("logout")
    assert removed.returncode == 0, removed.stderr
    assert not path.exists()
    assert resolve_api_key(None) is None
    missing = cli("logout")
    assert missing.returncode == 0 and "No saved API key" in missing.stdout


def test_cli_run_hosted_and_missing_key(api, tmp_path, monkeypatch):
    from test_cli import cli

    ok = cli("run", "code-review/python-secrets", "print(1)", "--mode", "hosted", "--api-key", "cli-key",
             "--base-url", api.base, "--cache-dir", str(tmp_path / "cache"))
    assert ok.returncode == 0, ok.stderr
    assert json.loads(ok.stdout)["echo"] == "print(1)"
    assert _posts(api, "/api/v1/run")[-1]["authorization"] == "Bearer cli-key"

    monkeypatch.delenv("MODCLUSTER_API_KEY", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "empty"))
    (tmp_path / "empty").mkdir()
    bad = cli("run", "privacy/pii-detector", "x", "--mode", "hosted", "--cache-dir", str(tmp_path / "c2"))
    assert bad.returncode == 2
    assert "MODCLUSTER_API_KEY" in bad.stderr


def test_cli_pull_uses_authenticated_download(api, tmp_path):
    from test_cli import cli

    r = cli("pull", "code-review/python-secrets", "--api-key", "pull-key", "--base-url", api.base, "--cache-dir", str(tmp_path))
    assert r.returncode == 0, r.stderr
    body = json.loads(r.stdout)
    assert body["paths"][0].endswith("secretleak_int4g64.sl4")
    assert os.path.isfile(body["paths"][0])
    assert _posts(api, "/api/v1/models/download")[-1]["authorization"] == "Bearer pull-key"


def test_missing_key_mentions_dashboard(tmp_path):
    mc = ModCluster(cache_dir=str(tmp_path))
    with pytest.raises(Exception) as exc:
        mc.run("audio/offline-asr", "x")
    assert "runs on the hosted API" in str(exc.value)
    assert "MODCLUSTER_API_KEY" in str(exc.value)
    assert "modcluster.com/dashboard" in str(exc.value)
