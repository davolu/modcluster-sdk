"""Private Support workspaces on modcluster.com: add your own help docs, then chat with them.

    import modcluster as mc
    ws = mc.support().create_workspace("IronPeak Gym")
    mc.support().add_text(ws["id"], "The joining fee is $15.", name="FAQ")
    mc.run("support/policy-grounder", "Is there a joining fee?", workspace=ws["id"])

Workspaces are stored on modcluster.com, so these calls always use the hosted API and need MODCLUSTER_API_KEY.
"""
from __future__ import annotations

import json
import mimetypes
import os
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any, Dict, List, Optional

from ._version import USER_AGENT
from .errors import AuthenticationError, ModClusterAPIError, UnknownModelError


class SupportWorkspaces:
    """Thin client for /api/v1/support. Stdlib only."""

    def __init__(self, api_key: str, base_url: str = "https://modcluster.com", timeout: float = 120):
        if not api_key:
            raise AuthenticationError(
                "Private Support workspaces need an API key. Set MODCLUSTER_API_KEY or pass api_key=... "
                "Get a key at https://modcluster.com/dashboard/keys."
            )
        self.api_key = api_key
        self.base = base_url.rstrip("/") + "/api/v1/support"
        self.timeout = timeout

    def _call(self, method: str, path: str, body: Any = None, data: Optional[bytes] = None, content_type: Optional[str] = None) -> Any:
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            content_type = "application/json"
        req = urllib.request.Request(self.base + path, data=data, method=method)
        req.add_header("Authorization", "Bearer " + self.api_key)
        req.add_header("User-Agent", USER_AGENT)
        if content_type:
            req.add_header("Content-Type", content_type)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as e:
            raw = e.read()
            try:
                payload = json.loads(raw.decode("utf-8")) if raw else {}
            except json.JSONDecodeError:
                payload = {}
            message = payload.get("error") if isinstance(payload, dict) and isinstance(payload.get("error"), str) else "HTTP %s" % e.code
            if e.code in (401, 403):
                raise AuthenticationError(message) from None
            if e.code == 404:
                raise UnknownModelError(message) from None
            raise ModClusterAPIError(message, status_code=e.code) from None
        except urllib.error.URLError as e:
            raise ModClusterAPIError("request to %s failed: %s" % (self.base + path, e.reason)) from None
        return json.loads(raw.decode("utf-8")) if raw else {}

    # workspaces
    def list_workspaces(self) -> List[Dict[str, Any]]:
        return self._call("GET", "/workspaces")["workspaces"]

    def create_workspace(self, name: str) -> Dict[str, Any]:
        return self._call("POST", "/workspaces", {"name": name})["workspace"]

    def get_workspace(self, workspace_id: str) -> Dict[str, Any]:
        return self._call("GET", "/workspaces/" + urllib.parse.quote(workspace_id))

    def update_workspace(self, workspace_id: str, name: Optional[str] = None, allowed_origins: Optional[List[str]] = None,
                         rotate_key: bool = False) -> Dict[str, Any]:
        body: Dict[str, Any] = {}
        if name is not None:
            body["name"] = name
        if allowed_origins is not None:
            body["allowed_origins"] = list(allowed_origins)
        if rotate_key:
            body["rotate_key"] = True
        return self._call("PATCH", "/workspaces/" + urllib.parse.quote(workspace_id), body)["workspace"]

    def delete_workspace(self, workspace_id: str) -> None:
        self._call("DELETE", "/workspaces/" + urllib.parse.quote(workspace_id))

    # documents
    def list_docs(self, workspace_id: str) -> List[Dict[str, Any]]:
        return self._call("GET", "/workspaces/%s/docs" % urllib.parse.quote(workspace_id))["docs"]

    def add_text(self, workspace_id: str, text: str, name: str = "Pasted text") -> Dict[str, Any]:
        return self._call("POST", "/workspaces/%s/docs" % urllib.parse.quote(workspace_id), {"name": name, "text": text})

    def add_url(self, workspace_id: str, url: str, max_pages: int = 3) -> Dict[str, Any]:
        return self._call("POST", "/workspaces/%s/docs" % urllib.parse.quote(workspace_id), {"url": url, "max_pages": max_pages})

    def upload_file(self, workspace_id: str, path: str) -> Dict[str, Any]:
        """Upload a .md, .txt, .pdf, .docx, .html or .csv file (up to 3 MB)."""
        name = os.path.basename(path)
        with open(path, "rb") as f:
            content = f.read()
        boundary = uuid.uuid4().hex
        ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
        head = ('--%s\r\nContent-Disposition: form-data; name="file"; filename="%s"\r\nContent-Type: %s\r\n\r\n'
                % (boundary, name.replace('"', ""), ctype)).encode("utf-8")
        data = head + content + ("\r\n--%s--\r\n" % boundary).encode("utf-8")
        return self._call("POST", "/workspaces/%s/docs" % urllib.parse.quote(workspace_id), data=data,
                          content_type="multipart/form-data; boundary=" + boundary)

    def delete_doc(self, workspace_id: str, doc_id: str) -> None:
        self._call("DELETE", "/workspaces/%s/docs/%s" % (urllib.parse.quote(workspace_id), urllib.parse.quote(doc_id)))

    # chat
    def chat(self, workspace_id: str, message: str, history: Optional[List[str]] = None) -> Dict[str, Any]:
        """One support turn answered from the workspace's docs. Use "default" for the sample store."""
        body = {"workspace": workspace_id, "message": message, "history": list(history or [])}
        return self._call("POST", "/chat", body)["output"]
