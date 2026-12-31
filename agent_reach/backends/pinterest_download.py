# -*- coding: utf-8 -*-
"""Save Pinterest images to disk.

Contract: docs/plans/2026-12-31-pinterest-channel.md
"""

from __future__ import annotations

import hashlib
import http.client
import os
import re
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path, PurePosixPath
from typing import Optional, Sequence
from urllib.parse import unquote, urlsplit, urlunsplit

from agent_reach.runtime.result import (
    BAD_INPUT,
    NOT_FOUND,
    RATE_LIMITED,
    TIMEOUT,
    UPSTREAM_BROKEN,
    ReachError,
)
from agent_reach.utils.paths import (
    PrivatePathError,
    ensure_no_symlink_path,
    home_dir,
    make_private_dir,
)
from agent_reach.utils.url import domain_matches

_UA = "agent-reach/1.0"
_MAX_IMAGE_BYTES = 25 * 1024 * 1024
_CHUNK_BYTES = 64 * 1024
_EXT_BY_TYPE = {
    "image/jpeg": "jpg",
    "image/jpg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
    "image/gif": "gif",
    "image/avif": "avif",
    "image/heic": "heic",
    "image/bmp": "bmp",
    "image/tiff": "tiff",
}


class _ImageError(Exception):
    """One image could not be fetched; `status` is the HTTP status when that is the reason."""

    def __init__(self, message: str, status: Optional[int] = None):
        super().__init__(message)
        self.status = status


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """pinimg.com serves images directly, so any redirect is an error, not a hop to follow."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def default_download_dir() -> Path:
    """~/.agent-reach/downloads/pinterest (not created here)."""
    return home_dir() / ".agent-reach" / "downloads" / "pinterest"


def _validate_url(url: str) -> None:
    try:
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        port = parsed.port
    except (AttributeError, TypeError, ValueError):
        raise ReachError(BAD_INPUT, "invalid image URL") from None
    if (
        # urlsplit silently drops tabs and newlines, so look at the original text.
        not isinstance(url, str)
        or not re.fullmatch(r"[!-\[\]-~]+", url)
        or parsed.scheme != "https"
        # urllib percent-decodes the host before connecting; allow only plain names.
        or not re.fullmatch(r"[a-z0-9.-]+", host)
        or not domain_matches(host, "pinimg.com")
        or port not in {None, 443}
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise ReachError(BAD_INPUT, "only https://*.pinimg.com image URLs can be downloaded")


def _prepare_folder(dest: Optional[Path]) -> Path:
    """Create and return the folder to write to, with no symlink left in its path.

    The default folder is private, so a symlink anywhere in it is refused. A folder
    named by the caller may be reached through symlinks (/tmp is one on macOS).
    """
    folder = default_download_dir() if dest is None else Path(dest)
    try:
        if dest is None:
            return make_private_dir(folder)
        if folder.parts[:1] == ("~",):
            folder = home_dir().joinpath(*folder.parts[1:])
        folder = folder.resolve()
        folder.mkdir(parents=True, exist_ok=True)
        return folder.resolve(strict=True)
    except PrivatePathError:
        raise _symlink_error(folder) from None
    # Before Python 3.13 resolve() reports a symlink loop as RuntimeError;
    # a NUL in the path is a ValueError.
    except (OSError, RuntimeError, ValueError) as exc:
        reason = getattr(exc, "strerror", None) or exc
        raise ReachError(BAD_INPUT, f"cannot use download folder {folder}: {reason}") from None


def _symlink_error(folder: Path) -> ReachError:
    return ReachError(
        BAD_INPUT, f"download folder must not pass through a symbolic link: {folder}"
    )


def _fetch(url: str, timeout: float) -> tuple[str, bytes]:
    """Return (content type, body) of one image, or raise _ImageError / TimeoutError."""
    deadline = time.monotonic() + timeout
    request = urllib.request.Request(url, headers={"User-Agent": _UA})
    # Not urlopen(): its shared opener follows redirects to any host.
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(request, timeout=timeout) as resp:
            content_type = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if not content_type.startswith("image/"):
                raise _ImageError("the server did not return an image")
            declared = resp.headers.get("Content-Length") or ""
            expected = int(declared) if re.fullmatch(r"[0-9]{1,18}", declared) else None
            if expected is not None and expected > _MAX_IMAGE_BYTES:
                raise _ImageError("image is over the 25 MiB limit")
            body = bytearray()
            # The socket timeout restarts on every read; the deadline stops a slow trickle.
            while chunk := resp.read1(min(_CHUNK_BYTES, _MAX_IMAGE_BYTES + 1 - len(body))):
                body += chunk
                if len(body) > _MAX_IMAGE_BYTES:
                    raise _ImageError("image is over the 25 MiB limit")
                if time.monotonic() > deadline:
                    raise TimeoutError
    except urllib.error.HTTPError as exc:
        exc.close()
        raise _ImageError(f"HTTP {exc.code}", exc.code) from None
    # ValueError: urllib raises it for a malformed Location header or host label.
    except (OSError, ValueError, http.client.HTTPException) as exc:
        reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
        if isinstance(reason, TimeoutError):
            raise TimeoutError from None
        raise _ImageError(f"network error: {type(reason).__name__}") from None
    if not body or (expected is not None and len(body) != expected):
        raise _ImageError("image data was incomplete")
    return content_type, bytes(body)


def _smaller_variant(url: str) -> Optional[str]:
    """The /736x/ JPEG of an /originals/ URL; some originals are not served."""
    parsed = urlsplit(url)
    if not parsed.path.startswith("/originals/"):
        return None
    path = PurePosixPath("/736x/" + parsed.path[len("/originals/") :])
    if not path.suffix:
        return None
    return urlunsplit(parsed._replace(path=str(path.with_suffix(".jpg"))))


def _filename(prefix: str, index: int, url: str, content_type: str) -> str:
    """Build `<prefix>-<NN>-<stem>.<ext>`.

    Prefix and stem keep only [A-Za-z0-9_-] and NN is always there, so the name can
    hold no separator or `..`, and can never be a Windows device name such as CON.
    """
    source = PurePosixPath(unquote(urlsplit(url).path))
    stem = re.sub(r"[^A-Za-z0-9_-]", "", source.stem)[:64]
    if not stem:
        stem = hashlib.sha256(url.encode()).hexdigest()[:16]
    clean_prefix = re.sub(r"[^A-Za-z0-9_-]", "", prefix)[:40].strip("-")
    ext = _EXT_BY_TYPE.get(content_type)
    if ext is None:
        url_ext = source.suffix[1:].lower()
        ext = _EXT_BY_TYPE.get(f"image/{url_ext}", "bin")
    name = f"{index:02d}-{stem}.{ext}"
    return f"{clean_prefix}-{name}" if clean_prefix else name


def _write(folder: Path, name: str, body: bytes) -> Path:
    """Atomically write `folder`/`name`; `folder` comes from _prepare_folder."""
    target = folder / name
    if target.parent != folder or target.name != name:
        raise ReachError(BAD_INPUT, "unsafe image filename")
    tmp_path: Optional[Path] = None
    try:
        # The folder had no symlinks when prepared; one here means it was swapped since.
        ensure_no_symlink_path(folder)
        fd, tmp_name = tempfile.mkstemp(dir=folder, prefix=".pinterest-", suffix=".tmp")
        tmp_path = Path(tmp_name)
        with os.fdopen(fd, "wb") as handle:
            handle.write(body)
        os.replace(tmp_path, target)
        tmp_path = None
    except PrivatePathError:
        raise _symlink_error(folder) from None
    except OSError as exc:
        raise ReachError(BAD_INPUT, f"cannot write to {folder}: {exc.strerror or exc}") from None
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
    return target


def download_images(
    urls: Sequence[str],
    *,
    dest: Optional[Path],
    prefix: str = "",
    timeout: float,
) -> list[dict]:
    """Download each https://*.pinimg.com image into `dest` (default folder when None).

    Returns one dict per saved file: {"path", "url", "bytes", "content_type"},
    where `url` is the URL actually fetched. Raises ReachError(BAD_INPUT) for a
    URL outside pinimg.com before fetching anything. An image that cannot be
    fetched is skipped; a failed disk write or an HTTP 429 ends the batch, and
    is raised only when nothing was saved before it.
    """
    if not urls:
        raise ReachError(BAD_INPUT, "no image URLs to download")
    for url in urls:
        _validate_url(url)
    deadline = time.monotonic() + timeout
    folder = _prepare_folder(dest)

    saved: list[dict] = []
    failures: list[_ImageError] = []
    timed_out = False
    rate_limited = False
    for index, original in enumerate(dict.fromkeys(urls), 1):
        candidate: Optional[str] = original
        while candidate:
            url, candidate = candidate, None
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                break
            try:
                content_type, body = _fetch(url, remaining)
            except TimeoutError:
                timed_out = True
            except _ImageError as exc:
                if exc.status in {403, 404}:
                    candidate = _smaller_variant(url)
                if candidate is None:
                    failures.append(exc)
                rate_limited = exc.status == 429
            else:
                try:
                    path = _write(folder, _filename(prefix, index, url, content_type), body)
                except ReachError:
                    if saved:
                        return saved
                    raise
                saved.append(
                    {
                        "path": str(path),
                        "url": url,
                        "bytes": len(body),
                        "content_type": content_type,
                    }
                )
        # Asking for the rest after a 429 only deepens the rate limit.
        if rate_limited or deadline <= time.monotonic():
            break

    if saved:
        return saved
    if any(exc.status == 429 for exc in failures):
        raise ReachError(RATE_LIMITED, "HTTP 429")
    if timed_out or not failures:
        raise ReachError(TIMEOUT, "no image could be downloaded in time")
    if all(exc.status == 404 for exc in failures):
        raise ReachError(NOT_FOUND, "image not found (HTTP 404)")
    raise ReachError(UPSTREAM_BROKEN, f"no image could be downloaded: {failures[-1]}")
