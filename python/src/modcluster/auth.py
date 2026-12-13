"""API key resolution and the credentials file written by `modcluster login`."""
from __future__ import annotations

import json
import os
from typing import Optional

from .errors import ModClusterError

DEFAULT_BASE_URL = "https://modcluster.com"


def credentials_path() -> str:
    """Saved API key location: ~/.modcluster/credentials.json."""
    return os.path.abspath(os.path.expanduser("~/.modcluster/credentials.json"))


def resolve_base_url(explicit: Optional[str] = None) -> str:
    raw = (explicit or "").strip() or os.environ.get("MODCLUSTER_BASE_URL") or DEFAULT_BASE_URL
    return raw.rstrip("/")


def load_saved_api_key(path: Optional[str] = None) -> Optional[str]:
    path = path or credentials_path()
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        raise ModClusterError("Could not read %s: %s" % (path, e)) from None
    key = data.get("api_key") if isinstance(data, dict) else None
    if not isinstance(key, str):
        return None
    key = key.strip()
    return key or None


def resolve_api_key(explicit: Optional[str] = None) -> Optional[str]:
    """explicit argument, then MODCLUSTER_API_KEY, then ~/.modcluster/credentials.json."""
    if explicit is not None:
        return explicit.strip() or None
    env = os.environ.get("MODCLUSTER_API_KEY")
    if env and env.strip():
        return env.strip()
    return load_saved_api_key()


def save_credentials(api_key: str, path: Optional[str] = None) -> str:
    """Write the API key as JSON with mode 0600. Returns the file path."""
    key = (api_key or "").strip()
    if not key:
        raise ModClusterError("an API key is required")
    path = path or credentials_path()
    directory = os.path.dirname(path)
    os.makedirs(directory, mode=0o700, exist_ok=True)
    os.chmod(directory, 0o700)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            fd = -1
            json.dump({"api_key": key}, f)
            f.write("\n")
        os.chmod(path, 0o600)
    finally:
        if fd >= 0:
            os.close(fd)
    return path


def remove_credentials(path: Optional[str] = None) -> bool:
    path = path or credentials_path()
    if not os.path.isfile(path):
        return False
    os.remove(path)
    return True
