# -*- coding: utf-8 -*-
"""Pinterest target parsing and normalization. Pure functions, no network.

Contract: docs/plans/2026-12-31-pinterest-channel.md
"""

from __future__ import annotations

import datetime as _dt
import re
import unicodedata
from email.utils import parsedate_to_datetime
from typing import Any, Iterator, Optional
from urllib.parse import quote, unquote, urlsplit, urlunsplit

from agent_reach.runtime.result import BAD_INPUT, ReachError, make_item
from agent_reach.utils.url import host_matches

#: Hosts whose links belong to this channel (exact host or a real subdomain).
DOMAINS: tuple[str, ...] = (
    "pinterest.com",
    "pin.it",
    "pinterest.at",
    "pinterest.ca",
    "pinterest.ch",
    "pinterest.cl",
    "pinterest.co.kr",
    "pinterest.co.uk",
    "pinterest.com.au",
    "pinterest.com.mx",
    "pinterest.de",
    "pinterest.dk",
    "pinterest.es",
    "pinterest.fr",
    "pinterest.ie",
    "pinterest.it",
    "pinterest.jp",
    "pinterest.nz",
    "pinterest.ph",
    "pinterest.pt",
    "pinterest.se",
)
#: Hosts images may be downloaded from.
IMAGE_DOMAINS: tuple[str, ...] = ("pinimg.com",)
IMAGE_SIZES: tuple[str, ...] = ("orig", "736x", "474x", "236x")

_SITE = "https://www.pinterest.com"
_MAX_TARGET_CHARS = 2048
_TITLE_CHARS = 80
_MAX_ANNOTATIONS = 10

_PIN_ID = r"[0-9]{1,32}|e1_[A-Za-z0-9_-]{1,256}"
_PIN_ID_RE = re.compile(_PIN_ID)
_PIN_SLUG_RE = re.compile(rf"--({_PIN_ID})$")
_USERNAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
_SHORT_PATH_RE = re.compile(r"/[A-Za-z0-9_-]+/?")
_URL_CHARS_RE = re.compile(r"[!-\[\]-~]+")  # printable ASCII without the backslash
_SIGNATURE_RE = re.compile(r"/([0-9a-fA-F]{32})\.[A-Za-z0-9]+$")
_SIZED_PATH_RE = re.compile(
    r"/(?:originals|[0-9]+x[0-9]*(?:_[A-Za-z0-9]+)?)"
    r"(/[0-9a-fA-F]{2}/[0-9a-fA-F]{2}/[0-9a-fA-F]{2}/[^/]+)\.([A-Za-z0-9]+)"
)

#: First path segments that are site pages, not usernames.
_RESERVED = frozenset(
    """
    about ads amp analytics api business categories collection-ads convert create discover
    email explore favicon ideas invited login logout news_hub news-hub notifications oauth
    password pin pin-builder pin-creation-tool privacy reset resource search secure settings
    shop shopping signup static terms today topics tv video videos
    """.split()
)
_PROFILE_TABS = frozenset({"_saved", "_created", "_pins", "pins", "boards"})


def _bad(message: str) -> ReachError:
    return ReachError(BAD_INPUT, message)


def _clean_target(target: object) -> str:
    text = target.strip() if isinstance(target, str) else ""
    if not text:
        raise _bad("empty Pinterest target")
    if (
        len(text) > _MAX_TARGET_CHARS
        or "\\" in text
        or any(char.isspace() or unicodedata.category(char) == "Cc" for char in text)
    ):
        raise _bad("not a valid Pinterest link or id")
    return text


def _is_username(name: str) -> bool:
    return bool(_USERNAME_RE.fullmatch(name)) and name.lower() not in _RESERVED


def _is_slug_char(char: str) -> bool:
    if char.isascii():
        return char.isalnum() or char in "_-+"
    # No controls or spaces; zero-width (non-)joiners occur in Persian and Indic words.
    return unicodedata.category(char)[0] in "LMNPS" or char in "\u200c\u200d"


def _slug(segment: str) -> Optional[str]:
    """Decoded board slug, or None when the segment cannot be one."""
    try:
        slug = unquote(segment, errors="strict")
    except UnicodeDecodeError:
        return None
    return slug if 0 < len(slug) <= 200 and all(map(_is_slug_char, slug)) else None


def _classify_path(path: str) -> Optional[tuple[str, object]]:
    """Classify the path of a pinterest.com page; None when it is not a supported one."""
    segments = [segment for segment in path.split("/") if segment]
    if not segments or any(unquote(segment) in {".", ".."} for segment in segments):
        return None
    if segments[0].lower() == "pin":
        # Share links carry extra segments: /pin/<id>/sent/.
        if len(segments) < 2:
            return None
        if _PIN_ID_RE.fullmatch(segments[1]):
            return "pin", segments[1]
        match = _PIN_SLUG_RE.search(segments[1])
        return ("pin", match.group(1)) if match else None
    username = segments[0]
    if not _is_username(username):
        return None
    if len(segments) == 1 or (len(segments) == 2 and segments[1] in _PROFILE_TABS):
        return "user", username
    slug = _slug(segments[1])
    if slug is None or len(segments) > 3 or segments[1] in _PROFILE_TABS:
        return None
    return "board", (username, slug)


def classify_target(target: str) -> tuple[str, object]:
    """Say what a link or id points at.

    Returns one of ("pin", id), ("board", (username, slug)), ("user", username),
    ("short", url) for pin.it links, ("image", url) for pinimg.com files.
    A bare numeric or `e1_…` id is a pin. Raises ReachError(BAD_INPUT) otherwise.
    """
    text = _clean_target(target)
    if _PIN_ID_RE.fullmatch(text):
        return "pin", text
    url = text if "://" in text else f"https://{text}"
    if not host_matches(url, *DOMAINS, *IMAGE_DOMAINS):
        raise _bad("not a Pinterest link or pin id")
    parts = urlsplit(url)
    if parts.scheme.lower() != "https" or parts.port not in {None, 443}:
        raise _bad("only https:// Pinterest links are accepted")
    if host_matches(url, *IMAGE_DOMAINS):
        if parts.path.strip("/"):
            return "image", url
        raise _bad("the pinimg.com link has no image path")
    if host_matches(url, "pin.it"):
        if _SHORT_PATH_RE.fullmatch(parts.path):
            return "short", url
        raise _bad("the pin.it link has no valid code")
    found = _classify_path(parts.path)
    if found is None:
        raise _bad("this Pinterest link is not a pin, board or profile")
    return found


def _classify_or_none(target: str) -> tuple[Optional[str], Any]:
    try:
        return classify_target(target)
    except ReachError:
        return None, None


def is_short_link(target: str) -> bool:
    """True for a pin.it link, which must be resolved before it says what it points at."""
    return _classify_or_none(target)[0] == "short"


def parse_pin_target(target: str) -> str:
    """Pin id from a pin link (`/pin/<id>/`, `/pin/<slug>--<id>/`) or a bare id."""
    kind, value = _classify_or_none(target)
    if kind != "pin":
        raise _bad("expected a pin link (https://www.pinterest.com/pin/<id>/) or a pin id")
    return value


def parse_board_target(target: str) -> tuple[str, str]:
    """(username, slug) from a board link or `username/slug`."""
    kind, value = _classify_or_none(target)
    if kind is None and isinstance(target, str):
        text = target.strip()
        if re.fullmatch(r"/?[^/.:]+/[^/]+/?", text):
            kind, value = _classify_path(text) or (None, None)
    if kind != "board":
        raise _bad(
            "expected a board link (https://www.pinterest.com/<username>/<board>/) or <username>/<board>"
        )
    return value


def parse_username(target: str) -> str:
    """Username from `name`, `@name` or a profile link."""
    text = target.strip() if isinstance(target, str) else ""
    name = text[1:] if text.startswith("@") else text
    if _is_username(name):
        return name
    kind, value = _classify_or_none(text)
    if kind != "user":
        raise _bad("expected a username, @username or a profile link (https://www.pinterest.com/<username>/)")
    return value


def is_numeric_id(pin_id: str) -> bool:
    """True for ids PinResource can open; opaque `e1_…` ids from anonymous listings are not."""
    return isinstance(pin_id, str) and re.fullmatch(r"[0-9]+", pin_id) is not None


# --- Tolerant accessors: upstream data is untrusted and any field may be missing or mistyped. ---


def _dict(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _list(value: object) -> list:
    return value if isinstance(value, list) else []


def _text(*values: object) -> Optional[str]:
    """First non-blank string, stripped."""
    for value in values:
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _int(*values: object) -> Optional[int]:
    """First non-negative number, as an int."""
    for value in values:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        if 0 <= value < float("inf"):
            return int(value)
    return None


def _id(value: object) -> Optional[str]:
    number = _int(value)
    return str(number) if number is not None else _text(value)


def _iso_date(value: object) -> Optional[str]:
    """RFC 2822 date as ISO 8601 UTC."""
    text = _text(value)
    if text is None:
        return None
    try:
        parsed = parsedate_to_datetime(text)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=_dt.timezone.utc)
        return parsed.astimezone(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError, OverflowError, IndexError):
        return None


def _web_url(value: object) -> Optional[str]:
    text = _text(value)
    return text if text and text.lower().startswith(("https://", "http://")) else None


def _media_url(value: object) -> Optional[str]:
    """The value when it is a well-formed https URL on pinimg.com."""
    text = _text(value)
    # The downloader refuses a whole batch over one malformed URL, so drop those here.
    if text is None or not _URL_CHARS_RE.fullmatch(text) or not host_matches(text, *IMAGE_DOMAINS):
        return None
    parts = urlsplit(text)
    return text if parts.scheme == "https" and parts.port in {None, 443} else None


def _site_url(value: object) -> Optional[str]:
    """Absolute pinterest.com URL from an upstream path."""
    text = _text(value)
    if text is None:
        return None
    if text.startswith("/"):
        return f"{_SITE}/{text.lstrip('/')}"
    return text if text.lower().startswith("https://") and host_matches(text, *DOMAINS) else None


def _profile_url(username: Optional[str]) -> Optional[str]:
    return f"{_SITE}/{quote(username, safe='')}/" if username else None


def _story_pages(pin: dict) -> list:
    return [_dict(page) for page in _list(_dict(pin.get("story_pin_data")).get("pages"))]


def _story_parts(pin: dict) -> Iterator[dict]:
    """Every dict of a story pin that may hold an `image` or a `video`."""
    for page in _story_pages(pin):
        yield from (_dict(block) for block in _list(page.get("blocks")))
        yield page


def _carousel_slots(pin: dict) -> list:
    return _list(_dict(pin.get("carousel_data")).get("carousel_slots"))


def is_pin(entry: object) -> bool:
    """True for a listing entry that is a real pin (not a `story` module)."""
    pin = _dict(entry)
    return (
        pin.get("type") == "pin"
        and _id(pin.get("id")) is not None
        and any(pin.get(key) for key in ("images", "videos", "story_pin_data", "carousel_data"))
    )


def _largest(images: object) -> Optional[dict]:
    """Best variant of one picture: the original, else the widest."""
    variants = []
    for size, value in _dict(images).items():
        entry = _dict(value)
        url = _media_url(entry.get("url"))
        if url:
            width, height = _int(entry.get("width")), _int(entry.get("height"))
            original = size in {"orig", "originals"}
            variants.append((original, width or 0, {"url": url, "width": width, "height": height}))
    return max(variants, key=lambda variant: variant[:2])[2] if variants else None


def image_key(url: str) -> str:
    """What identifies a picture: its signature, the same in every size and file type."""
    path = urlsplit(url).path
    signature = _SIGNATURE_RE.search(path)
    if signature:
        return signature.group(1).lower()
    sized = _SIZED_PATH_RE.fullmatch(path)
    return sized.group(1) if sized else url


def pin_images(pin: dict) -> list:
    """Every distinct picture of a pin as {"url", "width", "height"}, largest variant, main image first."""
    pin = _dict(pin)
    sources = [pin.get("images")]
    sources += [_dict(slot).get("images") for slot in _carousel_slots(pin)]
    sources += [_dict(part.get("image")).get("images") for part in _story_parts(pin)]
    found: dict[str, dict] = {}
    for source in sources:
        image = _largest(source)
        if image is None:
            continue
        key = image_key(image["url"])
        known = found.get(key)
        if known is None or (image["width"] or 0) > (known["width"] or 0):
            found[key] = image
    return list(found.values())


def pin_video(pin: dict) -> Optional[dict]:
    """Best video as {"url", "width", "height", "duration_ms", "thumbnail"}; mp4 before HLS."""
    pin = _dict(pin)
    videos = [pin.get("videos")] + [part.get("video") for part in _story_parts(pin)]
    ranked = []
    for video in videos:
        for value in _dict(_dict(video).get("video_list")).values():
            entry = _dict(value)
            url = _media_url(entry.get("url"))
            path = urlsplit(url).path.lower() if url else ""
            if not path.endswith((".mp4", ".m3u8")):
                continue
            height = _int(entry.get("height"))
            result = {
                "url": url,
                "width": _int(entry.get("width")),
                "height": height,
                "duration_ms": _int(entry.get("duration")),
                "thumbnail": _media_url(entry.get("thumbnail")),
            }
            ranked.append((path.endswith(".mp4"), height or 0, result))
    return max(ranked, key=lambda video: video[:2])[2] if ranked else None


def sized_url(url: str, size: str) -> str:
    """Rewrite an i.pinimg.com image URL to one of IMAGE_SIZES."""
    if size not in IMAGE_SIZES:
        raise _bad(f"size must be one of: {', '.join(IMAGE_SIZES)}")
    if _media_url(url) is None:
        return url
    parts = urlsplit(url)
    match = _SIZED_PATH_RE.fullmatch(parts.path)
    if (parts.hostname or "").lower() != "i.pinimg.com" or match is None:
        return url
    stem, extension = match.groups()
    path = f"/originals{stem}.{extension}" if size == "orig" else f"/{size}{stem}.jpg"
    return urlunsplit(parts._replace(path=path))


def _pin_thumbnail(pin: dict, image: Optional[str], video: Optional[dict]) -> Optional[str]:
    small = _media_url(_dict(_dict(pin.get("images")).get("236x")).get("url"))
    if small or image:
        return small or sized_url(image or "", "236x")
    return video["thumbnail"] if video else None


def _headline(text: str) -> str:
    return " ".join(text.split())[:_TITLE_CHARS].rstrip()


def pin_item(pin: dict) -> dict:
    """Unified item for a pin; `raw` is the compact dict described in the plan."""
    pin = _dict(pin)
    pin_id = _id(pin.get("id"))
    numeric = pin_id is not None and is_numeric_id(pin_id)
    images = pin_images(pin)
    video = pin_video(pin)
    image = images[0]["url"] if images else None

    description = _text(pin.get("closeup_unified_description"), pin.get("description"))
    alt_text = _text(pin.get("alt_text"), pin.get("auto_alt_text"), pin.get("seo_alt_text"))
    title = _text(pin.get("title"), pin.get("grid_title"), pin.get("closeup_unified_title"))
    lines = [description] if description else []
    if title is None and description is None and alt_text:
        # The full alt text stays in raw; repeating it as the only text would add nothing.
        title = _headline(alt_text)
    elif alt_text and alt_text != description:
        lines.append(alt_text)
    if title is None and description:
        title = _headline(description)

    people = [_dict(pin.get(key)) for key in ("pinner", "native_creator", "origin_pinner")]
    pinner = next((person for person in people if _text(person.get("username"))), {})
    username = _text(pinner.get("username"))
    board = _dict(pin.get("board"))
    domain = _text(pin.get("domain"))
    if domain and domain.lower() == "uploaded by user":
        domain = None

    if video:
        kind = "video"
    elif _carousel_slots(pin):
        kind = "carousel"
    else:
        kind = "story" if len(images) > 1 else "image"

    aggregated = _dict(pin.get("aggregated_pin_data"))
    reactions = pin.get("reaction_counts")
    annotations = _list(_dict(pin.get("pin_join")).get("visual_annotation"))
    raw = {
        "id": pin_id,
        "id_kind": "numeric" if numeric else "opaque",
        "kind": kind,
        "image": image,
        "images": images,
        "thumbnail": _pin_thumbnail(pin, image, video),
        "video": video,
        "alt_text": alt_text,
        "link": _web_url(pin.get("link")),
        "domain": domain,
        "dominant_color": _text(pin.get("dominant_color")),
        "board": {
            "id": _id(board.get("id")),
            "name": _text(board.get("name")),
            "url": _site_url(board.get("url")),
        }
        if board
        else None,
        "pinner": {
            "username": username,
            "full_name": _text(pinner.get("full_name")),
            "url": _profile_url(username),
        }
        if pinner
        else None,
        "saves": _int(_dict(aggregated.get("aggregated_stats")).get("saves"), pin.get("repin_count")),
        "comments": _int(pin.get("comment_count"), aggregated.get("comment_count")),
        "reactions": sum(_int(count) or 0 for count in reactions.values())
        if isinstance(reactions, dict)
        else None,
        "is_promoted": pin.get("is_promoted") is True,
        "annotations": [text for text in map(_text, annotations) if text][:_MAX_ANNOTATIONS],
    }
    return make_item(
        title=title,
        url=f"{_SITE}/pin/{pin_id}/" if numeric else image,
        author=username,
        published_at=_iso_date(pin.get("created_at")),
        text="\n".join(lines),
        raw=raw,
    )


def board_item(board: dict) -> dict:
    """Unified item for a board."""
    board = _dict(board)
    name = _text(board.get("name"))
    url = _site_url(board.get("url"))
    owner = _text(_dict(board.get("owner")).get("username"))
    return make_item(
        title=name,
        url=url,
        author=owner,
        published_at=_iso_date(board.get("created_at")),
        text=_text(board.get("description")),
        raw={
            "id": _id(board.get("id")),
            "name": name,
            "url": url,
            "pin_count": _int(board.get("pin_count")),
            "follower_count": _int(board.get("follower_count")),
            "section_count": _int(board.get("section_count")),
            "owner": owner,
            "cover": _media_url(board.get("image_cover_hd_url"))
            or _media_url(board.get("image_cover_url")),
            "privacy": _text(board.get("privacy")),
        },
    )


def user_item(user: dict) -> dict:
    """Unified item for a profile."""
    user = _dict(user)
    username = _text(user.get("username"))
    full_name = _text(user.get("full_name"))
    about = _text(user.get("about"))
    verified = (
        _dict(user.get("verified_identity")).get("verified") is True
        or user.get("is_verified_merchant") is True
        or user.get("domain_verified") is True
    )
    return make_item(
        title=full_name or username,
        url=_profile_url(username),
        author=username,
        published_at=_iso_date(user.get("created_at")),
        text=about,
        raw={
            "id": _id(user.get("id")),
            "username": username,
            "full_name": full_name,
            "about": about,
            "follower_count": _int(user.get("follower_count")),
            "following_count": _int(user.get("following_count")),
            "pin_count": _int(user.get("pin_count")),
            "board_count": _int(user.get("board_count")),
            "website_url": _web_url(user.get("website_url")),
            "avatar": _media_url(user.get("image_xlarge_url"))
            or _media_url(user.get("image_medium_url")),
            "verified": verified,
        },
    )
