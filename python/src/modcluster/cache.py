"""Weight resolution: local paths, the on-disk cache, authenticated API download, then Hugging Face."""
from __future__ import annotations

import hashlib
import os
import shutil
import tempfile
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional

from ._version import USER_AGENT
from .api import request_download
from .auth import resolve_base_url
from .errors import ModClusterAPIError, ModelNotAvailableError

DEFAULT_CACHE_DIR = "~/.cache/modcluster"



def hosted_only_error(spec: Dict[str, Any]) -> ModelNotAvailableError:
    """The error for a private model called with no API key and no local weights."""
    model_id = spec["id"]
    if spec.get("status") == "in-progress":
        return ModelNotAvailableError("%s is still in training (status in-progress) and is not runnable yet." % model_id)
    return ModelNotAvailableError(
        "%s runs on the hosted API. Set MODCLUSTER_API_KEY (get one free at modcluster.com/dashboard), "
        "for example os.environ[\"MODCLUSTER_API_KEY\"] = \"mc_live_...\" or ModCluster(api_key=\"mc_live_...\"). "
        "To run it offline with weights you already have, pass local_paths={%r: '/path/to/file'} "
        "or set MODCLUSTER_LOCAL_MODELS." % (model_id, model_id))

class WeightCache:
    def __init__(self, cache_dir: Optional[str] = None, offline: bool = False):
        self.cache_dir = os.path.abspath(os.path.expanduser(cache_dir or os.environ.get("MODCLUSTER_CACHE") or DEFAULT_CACHE_DIR))
        self.offline = offline or os.environ.get("MODCLUSTER_OFFLINE", "") in ("1", "true", "yes")

    def model_dir(self, spec: Dict[str, Any]) -> str:
        return os.path.join(self.cache_dir, spec["suite"], spec["name"])

    def _from_local(self, spec: Dict[str, Any], local_path: Optional[str]) -> Optional[List[str]]:
        files = spec.get("files") or []
        if local_path:
            p = os.path.abspath(os.path.expanduser(local_path))
            if os.path.isfile(p):
                return [p]
            if os.path.isdir(p):
                found = [os.path.join(p, f) for f in files]
                if files and all(os.path.isfile(f) for f in found):
                    return found
                raise ModelNotAvailableError("Local path %s for %s does not contain %s" % (p, spec["id"], ", ".join(files) or "any listed file"))
            raise ModelNotAvailableError("Local path %s for %s does not exist" % (p, spec["id"]))
        root = os.environ.get("MODCLUSTER_LOCAL_MODELS")
        if root and files:
            for base in (os.path.join(root, spec["suite"], spec["name"]), os.path.join(root, spec["suite"]), root):
                found = [os.path.join(base, f) for f in files]
                if all(os.path.isfile(f) for f in found):
                    return found
        return None

    def cached(self, spec: Dict[str, Any]) -> Optional[List[str]]:
        files = spec.get("files") or []
        if not files:
            return None
        found = [os.path.join(self.model_dir(spec), f) for f in files]
        return found if all(os.path.isfile(f) for f in found) else None

    def available(self, spec: Dict[str, Any], local_path: Optional[str] = None) -> bool:
        """True when weights are already on disk. An explicit local_path that is missing raises."""
        if local_path:
            return self._from_local(spec, local_path) is not None
        return self._from_local(spec, None) is not None or self.cached(spec) is not None

    def resolve(self, spec: Dict[str, Any], local_path: Optional[str] = None, *, api_key: Optional[str] = None,
                base_url: Optional[str] = None, authenticated: bool = False) -> List[str]:
        """Return local file paths for a model's weights, downloading them on first use."""
        hit = self._from_local(spec, local_path) or self.cached(spec)
        if hit:
            return hit
        if authenticated and api_key:
            if self.offline:
                raise ModelNotAvailableError("%s is not in the cache (%s) and offline=True" % (spec["id"], self.model_dir(spec)))
            return self._download_from_api(spec, api_key, base_url or resolve_base_url(None))
        status = spec.get("status")
        hf = spec.get("hf") or {}
        if status != "ready" or not hf.get("repo"):
            raise hosted_only_error(spec)
        if self.offline:
            raise ModelNotAvailableError("%s is not in the cache (%s) and offline=True" % (spec["id"], self.model_dir(spec)))
        return [self._download(spec, hf, f) for f in spec["files"]]

    def _download_from_api(self, spec: Dict[str, Any], api_key: str, base_url: str) -> List[str]:
        payload = request_download(base_url, api_key, spec["id"])
        files = payload.get("files") if isinstance(payload, dict) else None
        if not isinstance(files, list) or not files:
            raise ModClusterAPIError("download response for %s contained no files" % spec["id"])
        dest_dir = self.model_dir(spec)
        os.makedirs(dest_dir, exist_ok=True)
        paths: List[str] = []
        for item in files:
            if not isinstance(item, dict) or not item.get("filename") or not item.get("url"):
                raise ModClusterAPIError("download response for %s has an invalid file entry" % spec["id"])
            filename = _safe_filename(str(item["filename"]))
            dest = os.path.join(dest_dir, filename)
            sha = item.get("sha256")
            if not (isinstance(sha, str) and sha.strip()):
                sha = (spec.get("sha256") or {}).get(filename)
            self._download_url(str(item["url"]), dest, sha if isinstance(sha, str) and sha.strip() else None, dest_dir)
            paths.append(dest)
        return paths

    def _download_url(self, url: str, dest: str, sha256: Optional[str], dest_dir: str) -> None:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        fd, tmp = tempfile.mkstemp(dir=dest_dir, suffix=".part")
        try:
            try:
                with os.fdopen(fd, "wb") as out:
                    fd = -1
                    with urllib.request.urlopen(req, timeout=120) as resp:
                        shutil.copyfileobj(resp, out)
            except urllib.error.HTTPError as e:
                raise ModClusterAPIError("download of %s failed with HTTP %s" % (os.path.basename(dest), e.code), status_code=e.code) from None
            except urllib.error.URLError as e:
                raise ModClusterAPIError("download of %s failed: %s" % (os.path.basename(dest), e.reason)) from None
            if sha256:
                _verify_sha256(tmp, sha256, os.path.basename(dest))
            os.replace(tmp, dest)
        finally:
            if fd >= 0:
                os.close(fd)
            if os.path.exists(tmp):
                os.remove(tmp)

    def _download(self, spec: Dict[str, Any], hf: Dict[str, Any], filename: str) -> str:
        dest_dir = self.model_dir(spec)
        os.makedirs(dest_dir, exist_ok=True)
        dest = os.path.join(dest_dir, filename)
        remote = (hf.get("path_prefix", "").strip("/") + "/" + filename).lstrip("/")
        revision = hf.get("revision", "main")
        try:
            from huggingface_hub import hf_hub_download  # type: ignore
        except ImportError:
            hf_hub_download = None
        expected = (spec.get("sha256") or {}).get(filename)
        if hf_hub_download is not None:
            src = hf_hub_download(repo_id=hf["repo"], filename=remote, revision=revision)
            if expected:
                _verify_sha256(src, expected, filename)
            shutil.copyfile(src, dest)
            return dest
        url = "https://huggingface.co/%s/resolve/%s/%s" % (hf["repo"], revision, remote)
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        token = os.environ.get("HF_TOKEN")
        if token:
            req.add_header("Authorization", "Bearer " + token)
        fd, tmp = tempfile.mkstemp(dir=dest_dir, suffix=".part")
        try:
            with os.fdopen(fd, "wb") as out, urllib.request.urlopen(req, timeout=120) as resp:
                shutil.copyfileobj(resp, out)
            if expected:
                _verify_sha256(tmp, expected, filename)
            os.replace(tmp, dest)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
        return dest

    def clear(self, spec: Optional[Dict[str, Any]] = None) -> None:
        target = self.model_dir(spec) if spec else self.cache_dir
        if os.path.isdir(target):
            shutil.rmtree(target)


def _safe_filename(filename: str) -> str:
    name = filename.replace("\\", "/").split("/")[-1]
    if not filename or name != filename or name in (".", ".."):
        raise ModClusterAPIError("refusing unsafe filename %r" % filename)
    return name


def _verify_sha256(path: str, expected: str, label: str) -> None:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    got = digest.hexdigest()
    if got.lower() != expected.strip().lower():
        raise ModClusterAPIError("sha256 mismatch for %s: expected %s, got %s" % (label, expected, got))
