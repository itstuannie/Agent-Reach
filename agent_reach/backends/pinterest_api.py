# -*- coding: utf-8 -*-
"""Anonymous access to pinterest.com's own JSON resource endpoints.

Contract: docs/plans/2026-12-31-pinterest-channel.md
"""

from __future__ import annotations

import json
import re
import string
import time
import urllib.error
import urllib.request
from datetime import timezone
from email.message import Message
from email.utils import parsedate_to_datetime
from typing import Any, Callable, Optional
from urllib.parse import quote, urlencode, urljoin, urlsplit, urlunsplit

from agent_reach.runtime import state
from agent_reach.runtime.browser_binding import wait_lock
from agent_reach.runtime.result import (
    BAD_INPUT,
    DEFAULT_HINTS,
    NEED_LOGIN,
    NOT_FOUND,
    RATE_LIMITED,
    TIMEOUT,
    UPSTREAM_BROKEN,
    ReachError,
    classify,
)
from agent_reach.utils.url import domain_matches, host_matches

BACKEND = "pinterest-web"

_UA = "agent-reach/1.0"
_API_BASE = "https://www.pinterest.com/resource/"
_MAX_RESPONSE_BYTES = 5 * 1024 * 1024
_READ_CHUNK = 64 * 1024
_MAX_REDIRECTS = 5
_MAX_UPSTREAM_MESSAGE = 200
_MAX_RETRY_AFTER = 24 * 3600

# Anonymous requests are counted per IP and one 429 pauses the channel for an hour,
# so request starts are spaced out, across processes too.
_MIN_GAP = 1.0
_last_start = 0.0

_RESOURCE_NAME = re.compile(r"[A-Za-z]+Resource")

# Without a matching handler header every resource answers 403.
_DEFAULT_HANDLER = "www/index.js"
_HANDLERS = {
    "BaseSearchResource": "www/search/[scope].js",
    "PinResource": "www/pin/[id].js",
    "RelatedPinFeedResource": "www/pin/[id].js",
    "BoardResource": "www/[username]/[slug].js",
    "BoardFeedResource": "www/[username]/[slug].js",
    "UserResource": "www/[username].js",
    "UserPinsResource": "www/[username].js",
    "BoardsResource": "www/[username].js",
}

_NOT_FOUND_CODES = frozenset({30, 40, 50, 6432})
_LOGIN_CODE = 20
_LOGIN_HINT = (
    "This channel only reads what Pinterest shows without an account. "
    "Tell the user this content needs a login; never log in on their behalf or ask for a password."
)

_SHORT_HOST = "pin.it"
_PINTEREST_DOMAINS = (
    "pinterest.com",
    "pinterest.co.uk",
    "pinterest.de",
    "pinterest.fr",
    "pinterest.es",
    "pinterest.it",
    "pinterest.jp",
    "pinterest.ca",
    "pinterest.com.au",
    "pinterest.com.mx",
    "pinterest.pt",
    "pinterest.se",
    "pinterest.ch",
    "pinterest.at",
    "pinterest.nz",
    "pinterest.ie",
    "pinterest.cl",
    "pinterest.ph",
    "pinterest.dk",
    "pinterest.co.kr",
)


def _is_https_on(url: str, *domains: str) -> bool:
    """Whether *url* is a plain HTTPS URL (default port, no userinfo) on *domains*."""
    if not host_matches(url, *domains):
        return False
    parsed = urlsplit(url)
    return parsed.scheme.lower() == "https" and parsed.port in {None, 443}


def _resource_url(resource: str, options: dict, source_url: str) -> str:
    if not _RESOURCE_NAME.fullmatch(resource):
        raise ReachError(BAD_INPUT, "invalid Pinterest resource name")
    data = json.dumps({"options": options, "context": {}}, separators=(",", ":"))
    try:
        query = urlencode({"source_url": source_url, "data": data})
    except UnicodeEncodeError:
        raise ReachError(BAD_INPUT, "the input holds characters that are not valid text") from None
    url = f"{_API_BASE}{resource}/get/?{query}"
    if not url.startswith(_API_BASE) or not _is_https_on(url, "www.pinterest.com"):
        raise ReachError(BAD_INPUT, "only Pinterest resource URLs are allowed")
    return url


def _read_capped(resp: Any, deadline: float) -> bytes:
    """Read the body up to the cap; the socket timeout alone would not stop a slow drip."""
    chunks: list[bytes] = []
    size = 0
    while size <= _MAX_RESPONSE_BYTES:
        if time.monotonic() > deadline:
            raise TimeoutError("response body took too long")
        chunk = resp.read1(min(_READ_CHUNK, _MAX_RESPONSE_BYTES + 1 - size))
        if not chunk:
            break
        chunks.append(chunk)
        size += len(chunk)
    if size > _MAX_RESPONSE_BYTES:
        raise ReachError(UPSTREAM_BROKEN, "Pinterest response exceeds the 5 MiB safety limit")
    return b"".join(chunks)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Surface redirects as HTTPError so nothing leaves the checked URL on its own."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _open(request: urllib.request.Request, timeout: float) -> Any:
    return urllib.request.build_opener(_NoRedirect()).open(request, timeout=timeout)


def _http_get(url: str, headers: dict, timeout: float) -> tuple[int, Message, bytes]:
    """GET *url* without following redirects; HTTP error statuses are returned, not raised."""
    deadline = time.monotonic() + timeout
    request = urllib.request.Request(url, headers=headers)
    try:
        with _open(request, timeout) as resp:
            return resp.status, resp.headers, _read_capped(resp, deadline)
    except urllib.error.HTTPError as exc:
        with exc:
            try:
                body = _read_capped(exc, deadline)
            except Exception:  # noqa: BLE001 - the status matters more than its details
                body = b""
            return exc.code, exc.headers, body


def _wait_gap(last: float, deadline: float) -> None:
    # A clock set back must not stretch the wait beyond one gap.
    wait = max(0.0, _MIN_GAP - max(0.0, time.time() - last))
    if wait >= deadline - time.monotonic():
        raise ReachError(TIMEOUT, "no time left for another Pinterest request")
    if wait:
        time.sleep(wait)


def _pace(remaining: float) -> None:
    """Keep _MIN_GAP between request starts of all agent-reach processes."""
    global _last_start
    deadline = time.monotonic() + remaining
    try:
        # Wait and record under one lock so two processes cannot both skip the gap.
        with wait_lock(f"pace:{BACKEND}", wait=max(0.0, remaining)):
            shared = state.load().get("request_starts", {}).get(BACKEND)
            _wait_gap(max(_last_start, shared if isinstance(shared, (int, float)) else 0.0), deadline)
            start = time.time()
            state.mutate(lambda saved: saved.setdefault("request_starts", {}).__setitem__(BACKEND, start))
            _last_start = start
        return
    except Exception as exc:  # noqa: BLE001 - broken shared state must not break a query
        if isinstance(exc, ReachError) and exc.code == TIMEOUT:
            raise
    _wait_gap(_last_start, deadline)
    _last_start = time.time()


def _rate_limited(headers: Message) -> ReachError:
    """Build the 429 error, passing on Pinterest's Retry-After (seconds or an HTTP date)."""
    value = (headers.get("Retry-After") or "").strip()
    seconds = 0
    try:
        if value.isdigit():
            seconds = int(value)
        elif value:
            when = parsedate_to_datetime(value)
            if when.tzinfo is None:
                when = when.replace(tzinfo=timezone.utc)
            seconds = round(when.timestamp() - time.time())
    except (TypeError, ValueError, OverflowError):
        pass
    hint = None
    if seconds > 0:
        seconds = min(seconds, _MAX_RETRY_AFTER)
        hint = f"Pinterest asked to wait {seconds} seconds. {DEFAULT_HINTS[RATE_LIMITED]}"
    return ReachError(RATE_LIMITED, "Pinterest answered HTTP 429", hint)


def _parse_response(body: bytes) -> Optional[dict]:
    """Return the `resource_response` object, or None when the body does not hold one."""
    try:
        payload = json.loads(body.decode("utf-8"))
    except (ValueError, RecursionError):
        return None
    response = payload.get("resource_response") if isinstance(payload, dict) else None
    return response if isinstance(response, dict) else None


def _failure(resource: str, status: int, response: Optional[dict]) -> Optional[ReachError]:
    """Map a response to the contract's error table, or None when it succeeded."""
    error = (response or {}).get("error")
    detail = error if isinstance(error, dict) else {}
    try:
        code = int(detail.get("code") or 0)
    except (TypeError, ValueError, OverflowError):
        code = 0
    upstream = detail.get("message") or (response or {}).get("message")
    message = " ".join(upstream.split())[:_MAX_UPSTREAM_MESSAGE] if isinstance(upstream, str) else ""

    if status in {401, 412} or code == _LOGIN_CODE:
        return ReachError(NEED_LOGIN, message or "Pinterest requires a login for this", _LOGIN_HINT)
    if status == 404 or code in _NOT_FOUND_CODES:
        return ReachError(NOT_FOUND, message or "Pinterest found nothing at this address")
    if status != 200:
        return ReachError(UPSTREAM_BROKEN, f"Pinterest {resource} answered HTTP {status}")
    if response is None:
        return ReachError(UPSTREAM_BROKEN, f"Pinterest {resource} returned an unexpected response")
    if response.get("status") != "success":
        return ReachError(
            UPSTREAM_BROKEN, f"Pinterest {resource} failed: {message or 'no reason given'}"
        )
    return None


def resource_get(resource: str, options: dict, source_url: str, *, timeout: float) -> dict:
    """Call one resource and return its `resource_response` dict.

    `timeout` includes the politeness wait before the request.

    Raises ReachError (NOT_FOUND, NEED_LOGIN, RATE_LIMITED, UPSTREAM_BROKEN,
    TIMEOUT) instead of returning a failed response.
    """
    url = _resource_url(resource, options, source_url)
    headers = {
        "User-Agent": _UA,
        "Accept": "application/json",
        "X-Requested-With": "XMLHttpRequest",
        "X-Pinterest-PWS-Handler": _HANDLERS.get(resource, _DEFAULT_HANDLER),
    }
    deadline = time.monotonic() + timeout
    _pace(timeout)
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise ReachError(TIMEOUT, "no time left for another Pinterest request")
    try:
        status, reply_headers, body = _http_get(url, headers, remaining)
    except Exception as exc:
        raise classify(exc) from exc
    if status == 429:
        raise _rate_limited(reply_headers)

    response = _parse_response(body)
    failure = _failure(resource, status, response)
    if failure is not None:
        raise failure
    assert response is not None  # _failure rejects a missing response
    return response


def _entries(data: Any) -> list:
    if isinstance(data, dict):
        data = data.get("results")
    return data if isinstance(data, list) else []


def paged(
    resource: str,
    options: dict,
    source_url: str,
    *,
    limit: int,
    timeout: float,
    keep: Optional[Callable[[dict], bool]] = None,
    max_pages: int = 8,
) -> list:
    """Follow bookmarks and return up to `limit` raw entries that `keep` accepts.

    The caller puts any `page_size` into `options`; this function only adds
    `bookmarks`. `data` may be a list or a dict holding `results`. Stops at the
    end of the feed or at `max_pages`. A failure or an exhausted `timeout` also
    ends the feed when entries were collected, and raises when there are none.
    """
    deadline = time.monotonic() + timeout
    page_options = dict(options)
    seen_bookmarks: set[str] = set()
    collected: list = []
    if limit <= 0:
        return collected

    for _ in range(max_pages):
        try:
            response = resource_get(
                resource, page_options, source_url, timeout=deadline - time.monotonic()
            )
        except ReachError:
            if not collected:
                raise
            break

        entries = _entries(response.get("data"))
        if not entries:
            break
        for entry in entries:
            if isinstance(entry, dict) and (keep is None or keep(entry)):
                collected.append(entry)
                if len(collected) >= limit:
                    return collected

        bookmark = response.get("bookmark")
        if (
            not isinstance(bookmark, str)
            or not bookmark
            or bookmark.startswith("-end-")
            or bookmark in seen_bookmarks
        ):
            break
        seen_bookmarks.add(bookmark)
        page_options = {**options, "bookmarks": [bookmark]}
    return collected


def _is_redirector(url: str) -> bool:
    """Whether a Pinterest URL is still the shortener, not the page it leads to."""
    parsed = urlsplit(url)
    return domain_matches(parsed.hostname or "", "api.pinterest.com") or parsed.path.startswith(
        "/url_shortener/"
    )


def resolve_short_link(url: str, *, timeout: float) -> str:
    """Follow a https://pin.it/<code> link to the pinterest.com URL it points at."""
    if (
        not _is_https_on(url, _SHORT_HOST)
        or not urlsplit(url).path.strip("/")
        or not url.isascii()
        or not url.isprintable()
        or " " in url
    ):
        raise ReachError(BAD_INPUT, "not a https://pin.it/<code> short link")

    deadline = time.monotonic() + timeout
    current = url
    for _ in range(_MAX_REDIRECTS):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ReachError(TIMEOUT, "the Pinterest short link did not resolve in time")
        try:
            status, headers, _body = _http_get(current, {"User-Agent": _UA}, remaining)
        except Exception as exc:
            raise classify(exc) from exc

        if status in {404, 410}:
            raise ReachError(NOT_FOUND, "this Pinterest short link does not exist")
        if status == 429:
            raise _rate_limited(headers)
        location = headers.get("Location")
        if status not in {301, 302, 303, 307, 308} or not location:
            raise ReachError(
                UPSTREAM_BROKEN, f"the Pinterest short link did not redirect (HTTP {status})"
            )

        try:
            # Headers arrive as Latin-1 text; raw non-ASCII bytes would break the next request.
            current = urljoin(
                current, quote(location, safe=string.punctuation, encoding="iso-8859-1")
            )
        except ValueError:
            current = ""
        if not _is_https_on(current, _SHORT_HOST, *_PINTEREST_DOMAINS):
            raise ReachError(UPSTREAM_BROKEN, "the Pinterest short link leads outside Pinterest")
        if host_matches(current, _SHORT_HOST) or _is_redirector(current):
            continue

        parsed = urlsplit(current)
        # Unknown codes are sent to the home page rather than answered with 404.
        if not parsed.path.strip("/"):
            raise ReachError(NOT_FOUND, "this Pinterest short link does not exist")
        # The query only carries share tracking (invite codes, sender ids).
        return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))
    raise ReachError(UPSTREAM_BROKEN, "the Pinterest short link redirects too many times")
