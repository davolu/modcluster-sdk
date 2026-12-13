"""HTTP calls to the ModCluster hosted API. Stdlib only (urllib)."""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any, Dict, Optional

from ._version import USER_AGENT
from .errors import AuthenticationError, ModClusterAPIError, UnknownModelError


def _error_message(payload: Any, status: int) -> str:
    if isinstance(payload, dict):
        message = payload.get("error")
        if isinstance(message, str) and message.strip():
            return message.strip()
    return "HTTP %s" % status


def api_request(url: str, api_key: str, body: Dict[str, Any], timeout: float = 120) -> Any:
    """POST JSON with a bearer token. Maps 401/403, 404, and other non-2xx onto SDK errors."""
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST")
    req.add_header("Authorization", "Bearer " + api_key)
    req.add_header("Content-Type", "application/json")
    req.add_header("User-Agent", USER_AGENT)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            payload = json.loads(raw.decode("utf-8")) if raw else {}
        except json.JSONDecodeError:
            payload = {}
        message = _error_message(payload, e.code)
        if e.code in (401, 403):
            raise AuthenticationError(message) from None
        if e.code == 404:
            raise UnknownModelError(message) from None
        raise ModClusterAPIError(message, status_code=e.code) from None
    except urllib.error.URLError as e:
        raise ModClusterAPIError("request to %s failed: %s" % (url, e.reason)) from None
    if not raw:
        return {}
    try:
        return json.loads(raw.decode("utf-8"))
    except json.JSONDecodeError as e:
        raise ModClusterAPIError("response from %s was not JSON: %s" % (url, e)) from None


def hosted_run(base_url: str, api_key: str, model_id: str, input_data: Any, options: Optional[Dict[str, Any]] = None) -> Any:
    """POST /api/v1/run and return the output field (same shape as a local run)."""
    payload = api_request(base_url.rstrip("/") + "/api/v1/run", api_key, {
        "model": model_id,
        "input": input_data,
        "options": options or {},
    })
    if not isinstance(payload, dict) or "output" not in payload:
        raise ModClusterAPIError("hosted response for %s did not include output" % model_id)
    return payload["output"]


def request_download(base_url: str, api_key: str, model_id: str) -> Dict[str, Any]:
    """POST /api/v1/models/download and return the JSON manifest."""
    payload = api_request(base_url.rstrip("/") + "/api/v1/models/download", api_key, {"model": model_id})
    if not isinstance(payload, dict):
        raise ModClusterAPIError("download response for %s was not a JSON object" % model_id)
    return payload
