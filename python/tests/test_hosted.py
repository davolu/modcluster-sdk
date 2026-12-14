"""Hosted API mode, public Hugging Face weight download (no key), the API download fallback, and saved credentials."""
import hashlib
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from modcluster import AuthenticationError, ModCluster, ModClusterAPIError, UnknownModelError
from modcluster.registry import Registry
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


PUBLIC_BODY = b"modcluster-weights-v1"


def _public_spec(sha=None):
    return {"id": "test/public-echo", "backend": "cr4", "format": "cr4", "status": "ready", "local_runtime": True,
            "files": ["m.cr4"], "sha256": {"m.cr4": sha or hashlib.sha256(PUBLIC_BODY).hexdigest()},
            "hf": {"repo": "davolu/test-public-echo", "revision": "abc123"}}


def _private_spec(files=("secretleak_int4g64.sl4",)):
    return {"id": "test/private-echo", "backend": "cr4", "format": "cr4", "status": "private", "files": list(files), "hf": None}


@pytest.fixture
def api(monkeypatch):
    state = _Api()
    state.files["m.cr4"] = {"body": PUBLIC_BODY, "sha256": hashlib.sha256(PUBLIC_BODY).hexdigest()}
    httpd = _serve(state)
    monkeypatch.setenv("MODCLUSTER_HF_ENDPOINT", state.base)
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
    assert posts[0]["user_agent"] == "modcluster-sdk/0.3.0"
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


def test_local_mode_downloads_public_weights_without_a_key(api, tmp_path, monkeypatch):
    monkeypatch.delenv("MODCLUSTER_API_KEY", raising=False)
    monkeypatch.setitem(BACKENDS, "cr4", _EchoBackend)
    cache = tmp_path / "cache"
    mc = ModCluster(cache_dir=str(cache), mode="local", registry=Registry({"models": [_public_spec()]}))
    out = mc.run("test/public-echo", "hello")
    dest = cache / "test" / "public-echo" / "m.cr4"
    assert dest.read_bytes() == PUBLIC_BODY
    assert not list(dest.parent.glob("*.part"))
    assert out["echo"] == "hello" and out["path"] == str(dest)
    gets = [c for c in api.calls if c["method"] == "GET"]
    assert len(gets) == 1 and gets[0]["authorization"] is None
    assert gets[0]["path"] == "/davolu/test-public-echo/resolve/abc123/m.cr4"
    assert _posts(api, "/api/v1/models/download") == []
    mc.unload("test/public-echo")
    assert mc.run("test/public-echo", "again")["path"] == str(dest)
    assert len([c for c in api.calls if c["method"] == "GET"]) == 1


def test_local_mode_with_a_key_still_uses_public_weights(api, tmp_path, monkeypatch):
    monkeypatch.setitem(BACKENDS, "cr4", _EchoBackend)
    mc = ModCluster(cache_dir=str(tmp_path), base_url=api.base, api_key="k", mode="local", registry=Registry({"models": [_public_spec()]}))
    mc.run("test/public-echo", "x")
    assert _posts(api, "/api/v1/models/download") == []
    assert all(c["authorization"] is None for c in api.calls if c["method"] == "GET")


def test_auto_without_key_downloads_public_weights(api, tmp_path, monkeypatch):
    monkeypatch.setitem(BACKENDS, "cr4", _EchoBackend)
    mc = ModCluster(cache_dir=str(tmp_path), registry=Registry({"models": [_public_spec()]}))
    assert mc.run("test/public-echo", "x")["echo"] == "x"


def test_sha256_mismatch_does_not_keep_partial_file(api, tmp_path, monkeypatch):
    monkeypatch.setitem(BACKENDS, "cr4", _EchoBackend)
    mc = ModCluster(cache_dir=str(tmp_path), mode="local", registry=Registry({"models": [_public_spec(sha="0" * 64)]}))
    with pytest.raises(ModClusterAPIError, match="sha256 mismatch"):
        mc.run("test/public-echo", "x")
    folder = tmp_path / "test" / "public-echo"
    assert not (folder / "m.cr4").exists()
    assert list(folder.glob("*.part")) == []


def test_public_download_http_error(api, tmp_path):
    api.files.clear()
    mc = ModCluster(cache_dir=str(tmp_path), mode="local", registry=Registry({"models": [_public_spec()]}))
    with pytest.raises(ModClusterAPIError, match="HTTP 404") as exc:
        mc.pull("test/public-echo")
    assert exc.value.status_code == 404


def test_published_weights_without_local_runtime_explain_the_options(api, tmp_path):
    spec = _public_spec()
    spec["local_runtime"] = False
    mc = ModCluster(cache_dir=str(tmp_path), mode="local", registry=Registry({"models": [spec]}))
    with pytest.raises(Exception) as exc:
        mc.run("test/public-echo", "x")
    msg = str(exc.value)
    assert "https://huggingface.co/davolu/test-public-echo" in msg and "Apache-2.0" in msg and "MODCLUSTER_API_KEY" in msg
    assert [c for c in api.calls if c["method"] == "GET"] == []
    assert mc.pull("test/public-echo")  # pulling the public files still works


def test_api_download_fallback_for_a_model_with_no_public_weights(api, tmp_path, monkeypatch):
    monkeypatch.setitem(BACKENDS, "cr4", _EchoBackend)
    mc = ModCluster(cache_dir=str(tmp_path), base_url=api.base, api_key="download-key", mode="local",
                    registry=Registry({"models": [_private_spec()]}))
    out = mc.run("test/private-echo", "x")
    assert out["path"].endswith("secretleak_int4g64.sl4")
    download = _posts(api, "/api/v1/models/download")
    assert len(download) == 1 and download[0]["authorization"] == "Bearer download-key"
    assert download[0]["body"] == {"model": "test/private-echo"}
    assert download[0]["user_agent"] == "modcluster-sdk/0.3.0"


def test_private_model_without_a_key_needs_the_hosted_api(tmp_path):
    mc = ModCluster(cache_dir=str(tmp_path), mode="local", registry=Registry({"models": [_private_spec()]}))
    with pytest.raises(Exception, match="MODCLUSTER_API_KEY"):
        mc.run("test/private-echo", "x")


def test_api_download_auth_errors(api, tmp_path):
    mc = ModCluster(cache_dir=str(tmp_path), base_url=api.base, api_key="k", mode="local", registry=Registry({"models": [_private_spec()]}))
    api.download_status, api.download_error = 403, "not allowed"
    with pytest.raises(AuthenticationError, match="not allowed"):
        mc.pull("test/private-echo")
    api.download_status, api.download_error = 404, "Unknown model 'test/private-echo'"
    with pytest.raises(UnknownModelError, match="private-echo"):
        mc.pull("test/private-echo")


def test_unsafe_download_filename_is_rejected(api, tmp_path):
    api.files.clear()
    api.files["../outside.bin"] = {"body": b"nope", "sha256": hashlib.sha256(b"nope").hexdigest()}
    mc = ModCluster(cache_dir=str(tmp_path / "cache"), base_url=api.base, api_key="k", mode="local",
                    registry=Registry({"models": [_private_spec()]}))
    with pytest.raises(ModClusterAPIError, match="unsafe filename"):
        mc.pull("test/private-echo")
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


def test_cli_pull_downloads_public_weights_without_a_key(api, tmp_path, monkeypatch):
    from test_cli import cli

    reg = tmp_path / "registry.json"
    reg.write_text(json.dumps({"schema_version": 1, "models": [_public_spec()]}))
    monkeypatch.setenv("MODCLUSTER_REGISTRY", str(reg))
    r = cli("pull", "test/public-echo", "--cache-dir", str(tmp_path / "cache"))
    assert r.returncode == 0, r.stderr
    body = json.loads(r.stdout)
    assert body["paths"][0].endswith("m.cr4")
    assert open(body["paths"][0], "rb").read() == PUBLIC_BODY
    assert _posts(api, "/api/v1/models/download") == []


def test_missing_key_mentions_dashboard(tmp_path):
    mc = ModCluster(cache_dir=str(tmp_path))
    with pytest.raises(Exception) as exc:
        mc.run("audio/offline-asr", "x")
    assert "hosted API" in str(exc.value)
    assert "MODCLUSTER_API_KEY" in str(exc.value)
    assert "modcluster.com/dashboard" in str(exc.value)
