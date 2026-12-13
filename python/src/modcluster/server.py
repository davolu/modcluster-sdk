"""Local HTTP server (stdlib only) so any language can call ModCluster models over localhost.

    GET  /health        GET /v1/models
    POST /v1/run        {"model": id, "input": ..., "params": {...}}
    POST /v1/run_many   {"models": [ids], "input": ...}
    POST /v1/pipeline   {"models": [ids], "input": ..., "stop_if": {"model": id, "field": "blocked", "equals": true}}
"""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, Iterable, Optional

from . import __version__
from ._json import to_jsonable
from .client import ModCluster
from .errors import (AuthenticationError, BackendUnavailableError, MemoryBudgetError, ModClusterAPIError,
                     ModelNotAvailableError, UnknownModelError)


class _HttpError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def _stop_rule(rule: Optional[Dict[str, Any]]):
    if not rule:
        return None
    model, field, equals = rule.get("model"), rule.get("field"), rule.get("equals", True)

    def stop_if(step: str, out: Any) -> bool:
        if model and step != model:
            return False
        return isinstance(out, dict) and out.get(field) == equals

    return stop_if


def make_server(client: ModCluster, models: Optional[Iterable[str]] = None, host: str = "127.0.0.1", port: int = 8080) -> ThreadingHTTPServer:
    allowed = set(models) if models else None
    for mid in allowed or ():
        client.info(mid)

    def check(ids):
        if not isinstance(ids, list) or not ids or not all(isinstance(i, str) for i in ids):
            raise _HttpError(400, "models must be a non-empty list of model ids")
        for mid in ids:
            if allowed is not None and mid not in allowed:
                raise _HttpError(403, "%s is not served by this server (started with --models %s)" % (mid, ",".join(sorted(allowed))))
        return ids

    class Handler(BaseHTTPRequestHandler):
        server_version = "modcluster/" + __version__

        def log_message(self, fmt: str, *args: Any) -> None:  # keep stdout quiet
            pass

        def _send(self, status: int, body: Any) -> None:
            data = json.dumps(to_jsonable(body)).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:
            if self.path == "/health":
                return self._send(200, {"status": "ok", "version": __version__, "loaded": client.loaded_models(),
                                        "memory_used_mb": round(client.memory_used_mb, 3)})
            if self.path == "/v1/models":
                ms = client.list_models()
                if allowed is not None:
                    ms = [m for m in ms if m["id"] in allowed]
                return self._send(200, {"models": ms})
            self._send(404, {"error": "not found"})

        def do_POST(self) -> None:
            try:
                n = int(self.headers.get("Content-Length") or 0)
                try:
                    body = json.loads(self.rfile.read(n) or b"{}")
                except json.JSONDecodeError:
                    raise _HttpError(400, "body must be JSON")
                if not isinstance(body, dict) or "input" not in body:
                    raise _HttpError(400, "body must be a JSON object with an input field")
                params = body.get("params") or {}
                if self.path == "/v1/run":
                    mid = check([body.get("model")])[0]
                    return self._send(200, {"model": mid, "output": client.run(mid, body["input"], **params)})
                if self.path == "/v1/run_many":
                    ids = check(body.get("models"))
                    return self._send(200, {"outputs": client.run_many(ids, body["input"], **params)})
                if self.path == "/v1/pipeline":
                    ids = check(body.get("models"))
                    return self._send(200, client.pipeline(ids, stop_if=_stop_rule(body.get("stop_if")))(body["input"], **params))
                raise _HttpError(404, "not found")
            except _HttpError as e:
                self._send(e.status, {"error": str(e)})
            except UnknownModelError as e:
                self._send(404, {"error": str(e)})
            except AuthenticationError as e:
                self._send(401, {"error": str(e)})
            except (ModelNotAvailableError, MemoryBudgetError, BackendUnavailableError, ModClusterAPIError) as e:
                self._send(409, {"error": str(e)})
            except Exception as e:  # surface model errors as JSON instead of dropping the connection
                self._send(500, {"error": "%s: %s" % (type(e).__name__, e)})

    return ThreadingHTTPServer((host, port), Handler)


def serve(client: ModCluster, models: Optional[Iterable[str]] = None, host: str = "127.0.0.1", port: int = 8080,
          preload: bool = False) -> None:
    srv = make_server(client, models, host, port)
    if preload and models:
        for mid in models:
            client.load(mid)
    print("modcluster serving on http://%s:%d (models: %s)" % (host, srv.server_address[1], ",".join(models) if models else "all"), flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
        client.close()


def serve_in_thread(client: ModCluster, models: Optional[Iterable[str]] = None, host: str = "127.0.0.1", port: int = 0):
    """Start a server on a background thread (port 0 picks a free port). Returns (server, thread)."""
    srv = make_server(client, models, host, port)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, t
