# -*- coding: utf-8 -*-
"""Pinterest — search pins, read pins/boards/profiles, and extract their images.

Anonymous, standard library only. Contract: docs/plans/2026-12-31-pinterest-channel.md
"""

import time
from pathlib import Path
from typing import Optional
from urllib.parse import quote, urlencode

from agent_reach.backends import pinterest_api as api
from agent_reach.backends import pinterest_download as download
from agent_reach.runtime.result import (
    BAD_INPUT,
    NOT_FOUND,
    TIMEOUT,
    UPSTREAM_BROKEN,
    ReachError,
    make_item,
)
from agent_reach.utils.url import host_matches

from . import _pinterest_parse as parse
from .base import Action, Channel, Param

__all__ = ["PinterestChannel", "api", "download", "parse"]

MAX_LIMIT = 100
MAX_DOWNLOAD_TARGETS = 20
_PAGE_SIZE = 25
_BACKEND = api.BACKEND
_OPAQUE_ID_HINT = (
    "Ids starting with e1_ come from anonymous listings and cannot be opened; do not retry this one. "
    "Use the image URLs in raw.images of the listing result that gave the id; to save one, run "
    "`agent-reach pinterest download <i.pinimg.com URL>`."
)


class _Budget:
    """Seconds shared by all requests of one action."""

    def __init__(self, timeout: float):
        self._deadline = time.monotonic() + timeout

    def left(self) -> float:
        left = self._deadline - time.monotonic()
        if left <= 0:
            raise ReachError(TIMEOUT, "Pinterest did not answer in time")
        return left


def _found(entries: list) -> list:
    if not entries:
        raise ReachError(NOT_FOUND, "nothing found")
    return entries


def _path(*parts: str) -> str:
    return "/" + "".join(f"{quote(part, safe='')}/" for part in parts)


def _expand(target: str, budget: _Budget) -> str:
    """The page a pin.it link leads to; any other target unchanged."""
    if not parse.is_short_link(target):
        return target
    url = api.resolve_short_link(str(parse.classify_target(target)[1]), timeout=budget.left())
    if parse.is_short_link(url):
        raise ReachError(UPSTREAM_BROKEN, "the pin.it link leads to another short link")
    return url


def _resolve(target: str, budget: _Budget) -> tuple:
    """Classify a target, following a pin.it link once."""
    kind, value = parse.classify_target(_expand(target, budget))
    if kind == "pin" and not parse.is_numeric_id(str(value)):
        raise ReachError(BAD_INPUT, "this pin id cannot be opened", hint=_OPAQUE_ID_HINT)
    return kind, value


def _fetch(resource: str, options: dict, path: str, budget: _Budget) -> dict:
    data = api.resource_get(resource, options, path, timeout=budget.left()).get("data")
    if not isinstance(data, dict) or not data.get("id"):
        raise ReachError(NOT_FOUND, f"not found: https://www.pinterest.com{path}")
    return data


def _feed(resource: str, options: dict, path: str, limit: int, budget: _Budget, keep=None) -> list:
    options = {**options, "page_size": min(limit, _PAGE_SIZE)}
    return api.paged(resource, options, path, limit=limit, timeout=budget.left(), keep=keep or parse.is_pin)


def _pin(pin_id: str, budget: _Budget) -> dict:
    options = {"id": pin_id, "field_set_key": "unauth_react_main_pin"}
    return _fetch("PinResource", options, _path("pin", pin_id), budget)


def _board_pins(target: tuple, limit: int, budget: _Budget) -> list:
    username, slug = target
    path = _path(username, slug)
    board = _fetch("BoardResource", {"username": username, "slug": slug, "field_set_key": "detailed"}, path, budget)
    options = {
        "board_id": board["id"],
        "board_url": path,
        "currentFilter": -1,
        "field_set_key": "react_grid_pin",
        "filter_section_pins": True,
        "sort": "default",
        "layout": "default",
    }
    return _feed("BoardFeedResource", options, path, limit, budget)


def _user_pins(username: str, limit: int, budget: _Budget) -> list:
    options = {"username": username, "field_set_key": "grid_item"}
    return _feed("UserPinsResource", options, _path(username), limit, budget)


def _profile(username: str, budget: _Budget) -> list:
    options = {"username": username, "field_set_key": "unauth_profile"}
    return [parse.user_item(_fetch("UserResource", options, _path(username), budget))]


def _pin_items(pins: list) -> list:
    return [parse.pin_item(pin) for pin in _found(pins)]


def _target_images(kind: str, value, limit: int, budget: _Budget) -> tuple[str, str, list]:
    """(source link, file name label, image URLs) of one download target."""
    if kind == "image":
        return value, "pinterest", [value]
    parts: tuple
    if kind == "pin":
        parts, pins = ("pin", value), [_pin(value, budget)]
    elif kind == "board":
        parts, pins = value, _board_pins(value, limit, budget)
    else:
        parts, pins = (value,), _user_pins(value, limit, budget)
    urls = [image["url"] for pin in pins for image in parse.pin_images(pin)]
    return f"https://www.pinterest.com{_path(*parts)}", parts[-1], urls


class PinterestChannel(Channel):
    name = "pinterest"
    description = "Pinterest 图片搜索、Pin、画板与图片下载"

    level = "default"
    actions = (
        Action(
            "search",
            "Search pins; every result carries its image URLs",
            (
                Param("query", "what to search for"),
                Param("limit", "max pins (up to 100)", required=False, type=int, default=10),
            ),
            ((_BACKEND, "_web_search"),),
            live_test={"query": "cat", "limit": 3},
        ),
        Action(
            "read",
            "Read a pin, a board (its first 25 pins) or a profile",
            (Param("target", "pin, board, profile or pin.it link, or a numeric pin id"),),
            ((_BACKEND, "_web_read"),),
            live_test={"target": "https://www.pinterest.com/pinterest/"},
        ),
        Action(
            "board",
            "Pins on a board",
            (
                Param("target", "board link, username/board-slug or a pin.it link to a board"),
                Param("limit", "max pins (up to 100)", required=False, type=int, default=25),
            ),
            ((_BACKEND, "_web_board"),),
        ),
        Action(
            "user",
            "A user's profile",
            (Param("username", "Pinterest username or profile link"),),
            ((_BACKEND, "_web_user"),),
            live_test={"username": "pinterest"},
        ),
        Action(
            "pins",
            "A user's latest pins",
            (
                Param("username", "Pinterest username or profile link"),
                Param("limit", "max pins (up to 100)", required=False, type=int, default=25),
            ),
            ((_BACKEND, "_web_pins"),),
            live_test={"username": "pinterest", "limit": 3},
        ),
        Action(
            "boards",
            "A user's boards",
            (
                Param("username", "Pinterest username or profile link"),
                Param("limit", "max boards (up to 100)", required=False, type=int, default=25),
            ),
            ((_BACKEND, "_web_boards"),),
            live_test={"username": "pinterest", "limit": 3},
        ),
        Action(
            "related",
            "Pins related to a pin",
            (
                Param("target", "pin link, pin.it link or numeric pin id"),
                Param("limit", "max pins (up to 100)", required=False, type=int, default=10),
            ),
            ((_BACKEND, "_web_related"),),
        ),
        Action(
            "download",
            "Save the images of pins, boards, profiles or i.pinimg.com URLs to disk; raw.saved below raw.requested means some failed",
            (
                Param("target", f"up to {MAX_DOWNLOAD_TARGETS} links (pin, board, profile, pin.it, i.pinimg.com) or numeric pin ids, space-separated"),
                Param("limit", "max images (up to 100)", required=False, type=int, default=20),
                Param("out", "folder to save into (default ~/.agent-reach/downloads/pinterest)", required=False),
                Param("size", "orig, 736x, 474x or 236x (default orig)", required=False, default="orig"),
            ),
            ((_BACKEND, "_web_download"),),
            timeout=120,
        ),
    )

    def can_handle(self, url: str) -> bool:
        return host_matches(url, *parse.DOMAINS)

    def validate_params(self, action: str, params: dict) -> None:
        limit = params.get("limit")
        if limit is not None and limit > MAX_LIMIT:
            raise ReachError(BAD_INPUT, f"limit must be at most {MAX_LIMIT}")
        if "size" in params and params["size"] not in parse.IMAGE_SIZES:
            raise ReachError(BAD_INPUT, f"size must be one of: {', '.join(parse.IMAGE_SIZES)}")

    # ── unified entry backends ──

    def _web_search(self, *, query: str, limit: int, timeout: float) -> list:
        pins = api.paged(
            "BaseSearchResource",
            {"query": query, "scope": "pins", "rs": "typed"},
            f"/search/pins/?{urlencode({'q': query, 'rs': 'typed'})}",
            limit=limit,
            timeout=timeout,
            keep=parse.is_pin,
        )
        return _pin_items(pins)

    def _web_read(self, *, target: str, timeout: float) -> list:
        budget = _Budget(timeout)
        kind, value = _resolve(target, budget)
        if kind == "pin":
            return [parse.pin_item(_pin(value, budget))]
        if kind == "board":
            return _pin_items(_board_pins(value, _PAGE_SIZE, budget))
        if kind == "user":
            return _profile(value, budget)
        raise ReachError(
            BAD_INPUT,
            "target is an image file, not a pin, board or profile",
            hint="Save it with `agent-reach pinterest download <image URL>`.",
        )

    def _web_board(self, *, target: str, limit: int, timeout: float) -> list:
        budget = _Budget(timeout)
        board = parse.parse_board_target(_expand(target, budget))
        return _pin_items(_board_pins(board, limit, budget))

    def _web_user(self, *, username: str, timeout: float) -> list:
        return _profile(parse.parse_username(username), _Budget(timeout))

    def _web_pins(self, *, username: str, limit: int, timeout: float) -> list:
        return _pin_items(_user_pins(parse.parse_username(username), limit, _Budget(timeout)))

    def _web_boards(self, *, username: str, limit: int, timeout: float) -> list:
        name = parse.parse_username(username)
        options = {
            "username": name,
            "field_set_key": "profile_grid_item",
            "privacy_filter": "all",
            "sort": "last_pinned_to",
        }
        boards = _feed(
            "BoardsResource", options, _path(name), limit, _Budget(timeout), keep=lambda e: e.get("type") == "board"
        )
        return [parse.board_item(board) for board in _found(boards)]

    def _web_related(self, *, target: str, limit: int, timeout: float) -> list:
        budget = _Budget(timeout)
        kind, pin_id = _resolve(target, budget)
        if kind != "pin":
            raise ReachError(BAD_INPUT, "target must be a pin link or a numeric pin id")
        options = {"pin": pin_id, "add_vase": True, "source": "unknown"}
        return _pin_items(_feed("RelatedPinFeedResource", options, _path("pin", pin_id), limit, budget))

    def _web_download(self, *, target: str, limit: int, out: Optional[str], size: str, timeout: float) -> list:
        budget = _Budget(timeout)
        targets = target.split()
        if len(targets) > MAX_DOWNLOAD_TARGETS:
            raise ReachError(BAD_INPUT, f"at most {MAX_DOWNLOAD_TARGETS} targets per download")
        # Resolve everything first so a bad target fails before anything is fetched.
        resolved = [_resolve(entry, budget) for entry in targets]

        images: dict[str, tuple[str, str]] = {}  # signature -> (URL to fetch, where it came from)
        labels: list[str] = []
        for kind, value in resolved:
            if len(images) >= limit:
                break
            source, label, urls = _target_images(kind, value, limit, budget)
            labels.append(label)
            for url in urls:
                if len(images) < limit:
                    images.setdefault(parse.image_key(url), (parse.sized_url(url, size), source))
        _found(list(images))

        saved = download.download_images(
            [url for url, _ in images.values()],
            dest=Path(out) if out else None,  # the downloader expands ~
            prefix=labels[0] if len(labels) == 1 else "pinterest",
            timeout=budget.left(),
        )
        items = []
        for file in saved:
            path = Path(file["path"]).absolute()
            origin = images.get(parse.image_key(file["url"]), (None, None))[1]
            raw = {
                "path": str(path),
                "bytes": file["bytes"],
                "content_type": file["content_type"],
                "source": origin,
                # Images that fail are skipped; these two show the shortfall.
                "requested": len(images),
                "saved": len(saved),
            }
            items.append(make_item(title=path.name, url=file["url"], text=str(path), raw=raw))
        return items
