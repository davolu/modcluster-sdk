"""Private Support workspace helper: request shapes against a local fake API."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from modcluster import AuthenticationError, ModCluster, ModClusterAPIError, SupportWorkspaces, UnknownModelError


@pytest.fixture()
def api():
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            return

        def _handle(self):
            n = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(n) if n else b""
            calls.append({"method": self.command, "path": self.path, "auth": self.headers.get("Authorization"),
                          "ctype": self.headers.get("Content-Type"), "raw": raw})
            if self.path.endswith("/missing"):
                code, payload = 404, {"error": "Workspace not found"}
            elif self.path == "/api/v1/support/workspaces" and self.command == "POST":
                code, payload = 201, {"workspace": {"id": "ws-1", "name": json.loads(raw)["name"], "public_key": "mcw_pk_x"}}
            elif self.path == "/api/v1/support/workspaces":
                code, payload = 200, {"workspaces": [{"id": "ws-1"}]}
            elif self.path.endswith("/docs") and self.command == "POST":
                code, payload = (413, {"error": "too big"}) if b"too big" in raw else (201, {"added": [{"id": "d1"}], "skipped": []})
            elif self.path.endswith("/docs"):
                code, payload = 200, {"docs": [{"id": "d1", "name": "FAQ"}]}
            elif self.path == "/api/v1/support/chat":
                code, payload = 200, {"workspace": "ws-1", "output": {"reply": "ok", "body": json.loads(raw)}}
            else:
                code, payload = 200, {"ok": True, "workspace": {"id": "ws-1"}}
            data = json.dumps(payload).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = do_PATCH = do_DELETE = _handle

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield "http://127.0.0.1:%d" % server.server_address[1], calls
    server.shutdown()


def test_needs_an_api_key():
    with pytest.raises(AuthenticationError):
        SupportWorkspaces("", "https://modcluster.com")


def test_workspace_and_doc_calls(api, tmp_path):
    base, calls = api
    sw = ModCluster(api_key="mc_live_test", base_url=base).support()
    ws = sw.create_workspace("IronPeak Gym")
    assert ws["id"] == "ws-1"
    assert sw.list_workspaces() == [{"id": "ws-1"}]
    sw.add_text("ws-1", "The joining fee is $15.", name="FAQ")
    sw.add_url("ws-1", "https://ironpeak.example/faq", max_pages=2)
    f = tmp_path / "faq.md"
    f.write_text("Lockers are free.")
    sw.upload_file("ws-1", str(f))
    assert sw.list_docs("ws-1")[0]["name"] == "FAQ"
    sw.delete_doc("ws-1", "d1")
    sw.update_workspace("ws-1", allowed_origins=["https://ironpeak.example"], rotate_key=True)
    out = sw.chat("ws-1", "Is there a joining fee?", history=["hi"])
    assert out["body"] == {"workspace": "ws-1", "message": "Is there a joining fee?", "history": ["hi"]}
    sw.delete_workspace("ws-1")

    assert all(c["auth"] == "Bearer mc_live_test" for c in calls)
    seq = [(c["method"], c["path"]) for c in calls]
    assert seq == [
        ("POST", "/api/v1/support/workspaces"),
        ("GET", "/api/v1/support/workspaces"),
        ("POST", "/api/v1/support/workspaces/ws-1/docs"),
        ("POST", "/api/v1/support/workspaces/ws-1/docs"),
        ("POST", "/api/v1/support/workspaces/ws-1/docs"),
        ("GET", "/api/v1/support/workspaces/ws-1/docs"),
        ("DELETE", "/api/v1/support/workspaces/ws-1/docs/d1"),
        ("PATCH", "/api/v1/support/workspaces/ws-1"),
        ("POST", "/api/v1/support/chat"),
        ("DELETE", "/api/v1/support/workspaces/ws-1"),
    ]
    assert json.loads(calls[2]["raw"]) == {"name": "FAQ", "text": "The joining fee is $15."}
    assert json.loads(calls[3]["raw"]) == {"url": "https://ironpeak.example/faq", "max_pages": 2}
    assert calls[4]["ctype"].startswith("multipart/form-data; boundary=")
    assert b'filename="faq.md"' in calls[4]["raw"] and b"Lockers are free." in calls[4]["raw"]
    assert json.loads(calls[7]["raw"]) == {"allowed_origins": ["https://ironpeak.example"], "rotate_key": True}


def test_errors_map_to_sdk_errors(api):
    base, _ = api
    sw = SupportWorkspaces("mc_live_test", base)
    with pytest.raises(UnknownModelError):
        sw.get_workspace("missing")
    with pytest.raises(ModClusterAPIError):
        sw.add_text("ws-1", "too big")
