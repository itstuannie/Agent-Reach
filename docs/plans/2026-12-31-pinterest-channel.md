# Pinterest channel — plan and interface contract

Date: 2026-12-31 · Branch: `feat/pinterest-channel`

## Goal

Add a `pinterest` channel so an agent can **access** pins, boards and profiles,
**search** pins, and **extract images** (image URLs in every result, plus a
`download` action that saves the files). No login, no browser, no new
dependency: the channel talks to the same JSON endpoints pinterest.com's own
pages call, anonymously, with the Python standard library.

```
agent-reach pinterest search "mid century living room" --limit 10
agent-reach pinterest read https://www.pinterest.com/pin/<id>/
agent-reach read https://pin.it/<code>                # routed by can_handle
agent-reach pinterest board https://www.pinterest.com/<user>/<board>/ --limit 25
agent-reach pinterest user <username>
agent-reach pinterest pins <username> --limit 25
agent-reach pinterest boards <username>
agent-reach pinterest related <pin link or id> --limit 10
agent-reach pinterest download <pin link | board link | i.pinimg.com URL>... --limit 20 --out ./pins
```

## What was measured (anonymous, 2026-12-31)

All requests: `GET https://www.pinterest.com/resource/<Name>Resource/get/?source_url=<path>&data=<json>`
where `data` is `{"options": {...}, "context": {}}`. Response JSON has
`resource_response: {status, code, message, data, bookmark, error}`.

- **The `X-Pinterest-PWS-Handler` header is mandatory.** Without it every
  resource answers `403` with the plain-text body `Invalid Resource Request`.
  The User-Agent does not matter (`agent-reach/1.0` works). No cookie or CSRF
  token is needed.
- Works anonymously (HTTP 200): `BaseSearchResource` (scopes `pins`, `videos`,
  `boards`, `users`), `PinResource` (numeric id), `RelatedPinFeedResource`
  (numeric id), `BoardResource`, `BoardFeedResource`, `UserResource`,
  `UserPinsResource`, `BoardsResource`.
- Login-walled: `RelatedModulesResource` → HTTP 412, error `code: 20`,
  `message: "Login required."`. Not used.
- Not found: HTTP 404 with `resource_response.error` =
  `{"http_status": 404, "code": 50|30|40|6432, "message": "Pin not found." | "User not found." | "Board not found."}`.
- **Opaque pin ids.** Anonymous `BaseSearchResource`, `BoardFeedResource` and
  `RelatedPinFeedResource` return pin ids like `e1_AfqPShwOTPP…` instead of
  numeric ids. These cannot be opened: `PinResource`/`RelatedPinFeedResource`
  answer 404 (`code: 6432`) and `https://www.pinterest.com/pin/e1_…/` renders
  nothing in a browser. The listing entry itself is complete, though (all
  image sizes, title, description, alt text, pinner, board, link, video), so
  listings stay useful; they just cannot be re-read by id.
  `UserPinsResource` and `PinResource` return numeric ids.
- Listings mix entry types: `type: "pin"` plus `type: "story"` modules
  (shopping carousels, "More ideas"). Only `pin` entries are kept.
- Paging: `resource_response.bookmark` is passed back as
  `options.bookmarks = [bookmark]`. A missing bookmark or one starting with
  `-end-` ends the feed. Page 2 of a search had no overlap with page 1.
- Images: `pin.images` maps size → `{url, width, height}` with keys such as
  `orig`, `736x`, `474x`, `236x`, `170x`, `136x136`, `60x60`. URLs look like
  `https://i.pinimg.com/originals/aa/bb/cc/<32-hex signature>.<ext>` and
  `https://i.pinimg.com/736x/aa/bb/cc/<signature>.jpg`. `i.pinimg.com` serves
  them to any User-Agent with a correct `Content-Type` and `Content-Length`.
- Multi-image pins: `story_pin_data.pages[].blocks[].image.images` and
  `story_pin_data.pages[].image.images` (keys `originals`, `736x`, `474x`,
  `236x`); `carousel_data.carousel_slots[].images` (same shape as `pin.images`).
- Video pins: `videos.video_list` maps format → `{url, width, height, duration (ms), thumbnail}`;
  keys seen: `V_HLSV4`, `V_HLSV3_MOBILE` (`.m3u8`); mp4 keys such as `V_720P`
  exist on some pins. Story pages can carry `video.video_list` too.
- Dates are RFC 2822: `"Sat, 18 Jul 2026 03:44:01 +0000"`.
- Short links `https://pin.it/<code>` redirect (via `api.pinterest.com`) to
  the pin page.

Handler header per resource:

| Resource | `X-Pinterest-PWS-Handler` |
|---|---|
| `BaseSearchResource` | `www/search/[scope].js` |
| `PinResource`, `RelatedPinFeedResource` | `www/pin/[id].js` |
| `BoardResource`, `BoardFeedResource` | `www/[username]/[slug].js` |
| `UserResource`, `UserPinsResource`, `BoardsResource` | `www/[username].js` |

Options that worked:

```
BaseSearchResource     {"query": q, "scope": "pins", "rs": "typed"}                 source_url /search/pins/?q=<q>&rs=typed
PinResource            {"id": id, "field_set_key": "unauth_react_main_pin"}         source_url /pin/<id>/
RelatedPinFeedResource {"pin": id, "page_size": n, "add_vase": true, "source": "unknown"}   source_url /pin/<id>/
BoardResource          {"username": u, "slug": s, "field_set_key": "detailed"}      source_url /<u>/<s>/
BoardFeedResource      {"board_id": id, "board_url": "/<u>/<s>/", "currentFilter": -1,
                        "field_set_key": "react_grid_pin", "filter_section_pins": true,
                        "sort": "default", "layout": "default", "page_size": n}     source_url /<u>/<s>/
UserResource           {"username": u, "field_set_key": "unauth_profile"}           source_url /<u>/
UserPinsResource       {"username": u, "page_size": n, "field_set_key": "grid_item"}  source_url /<u>/
BoardsResource         {"username": u, "page_size": n, "field_set_key": "profile_grid_item",
                        "privacy_filter": "all", "sort": "last_pinned_to"}          source_url /<u>/
```

## Design

Level `default`: nothing to install, no login, no key. Backend label
`pinterest-web`. Four modules with disjoint responsibilities:

| File | Role |
|---|---|
| `agent_reach/backends/pinterest_api.py` | HTTP: resource calls, paging, error mapping, short-link resolution |
| `agent_reach/channels/_pinterest_parse.py` | Pure functions: target parsing, pin/board/user → unified items, image and video extraction |
| `agent_reach/backends/pinterest_download.py` | Save images from `pinimg.com` to disk safely |
| `agent_reach/channels/pinterest.py` | `PinterestChannel`: actions wired to the three modules |

The signatures in those files are the contract. The channel calls the others
through the module object (`api.paged(...)`, `parse.pin_item(...)`,
`download.download_images(...)`) so tests can monkeypatch them.

### Actions

| Action | Params | Result |
|---|---|---|
| `search` | `query`, `--limit` (10) | pins matching the query, images included |
| `read` | `target` | pin link/id/`pin.it` → that pin; board link → its pins; profile link → the profile |
| `board` | `target` (link or `user/slug`), `--limit` (25) | pins on the board |
| `user` | `username` (or profile link) | profile |
| `pins` | `username`, `--limit` (25) | the user's latest pins (numeric ids) |
| `boards` | `username`, `--limit` (25) | the user's boards |
| `related` | `target` (pin link or numeric id), `--limit` (10) | visually related pins |
| `download` | `target` (one or more, space-separated), `--limit` (20), `--out`, `--size` (`orig`) | one item per saved file |

`limit` is capped at 100 (`BAD_INPUT` above that, raised in `validate_params`).

### Item shape

Every pin is `make_item(...)`:

- `title`: `title` → `grid_title` → `closeup_unified_title` → first 80 chars of the description.
- `url`: `https://www.pinterest.com/pin/<id>/` for numeric ids; for opaque
  ids (not openable) the best image URL.
- `author`: pinner username (fallback `native_creator`, `origin_pinner`).
- `published_at`: `created_at` as ISO 8601 UTC.
- `text`: description (`closeup_unified_description` → `description`), then
  alt text on its own line when it differs.
- `raw`: a compact dict, not the 100-key upstream object:

```json
{
  "id": "1006695322992487697",
  "id_kind": "numeric",            // or "opaque"
  "kind": "image",                 // image | video | carousel | story
  "image": "https://i.pinimg.com/originals/…",
  "images": [{"url": "…", "width": 736, "height": 1104}],
  "thumbnail": "https://i.pinimg.com/236x/…",
  "video": null,                   // {"url", "width", "height", "duration_ms", "thumbnail"}
  "alt_text": "…",
  "link": "https://example.com/source-page",
  "domain": "example.com",
  "dominant_color": "#966f58",
  "board": {"id": "…", "name": "…", "url": "https://www.pinterest.com/user/board/"},
  "pinner": {"username": "…", "full_name": "…", "url": "https://www.pinterest.com/user/"},
  "saves": 12, "comments": 0, "reactions": 652,
  "is_promoted": false,
  "annotations": ["Cute Cats Photos"]
}
```

`images` lists each distinct picture once, largest variant, main image first.

### Errors

| Situation | Code |
|---|---|
| HTTP 404 or error code 30/40/50/6432 | `NOT_FOUND` |
| HTTP 401/412 or error code 20 ("Login required") | `NEED_LOGIN` (hint: anonymous only; never tell the agent to log in for the user) |
| HTTP 429 | `RATE_LIMITED` |
| HTTP 403, non-JSON body, missing `resource_response` | `UPSTREAM_BROKEN` |
| opaque id given to `read`/`related`; unparseable target; `limit` > 100; non-pinimg download URL | `BAD_INPUT` |
| empty result | `NOT_FOUND` ("nothing found") |

### Safety

- Resource calls only go to `https://www.pinterest.com/resource/<Name>Resource/get/`;
  the resource name must match `^[A-Za-z]+Resource$`. Responses are capped at 5 MiB.
- Short-link resolution follows at most 5 redirects, each hop limited to
  `pin.it` and Pinterest domains, HTTPS only.
- Downloads only fetch `https://*.pinimg.com`, never follow a redirect off
  that domain, require an `image/*` content type, cap each file at 25 MiB,
  build the filename from the image signature (never from remote text), write
  atomically, and refuse symlinked destinations. Default folder
  `~/.agent-reach/downloads/pinterest/`.
- Paging is bounded (8 pages) and stops at the caller's deadline.
- Tests never touch the network (`tests/conftest.py` blocks `urlopen`);
  fixtures are synthetic, with made-up names and ids.

## As built

Where the code differs from, or adds to, the plan above:

- **Title fallback.** A pin with no title and no description takes its title
  from the first 80 characters of the alt text. The alt text is then not
  repeated in `text`; it stays whole in `raw.alt_text`.
- **Share links.** Extra path segments after a pin id are ignored, so
  `/pin/<id>/sent/` opens the pin.
- **Download targets.** `download` also takes profile links (the user's latest
  pins), `pin.it` links and numeric pin ids, at most 20 targets per call.
  `board` takes a `pin.it` link that leads to a board.
- **Download results.** Each item's `raw` is `path`, `bytes`, `content_type`,
  `source`, `requested` and `saved`. An image that fails is skipped, so `saved`
  below `requested` means some are missing. An `/originals/` file that answers
  403 or 404 is retried once as its `736x` JPEG.
- **Destination policy.** The default folder is private and refuses symbolic
  links anywhere in its path. A folder given with `--out` may be reached
  through symbolic links: it is resolved first, and refused only if a link
  appears in the resolved path before a write.
- **Pacing.** Resource requests start at least 1 second apart, across
  agent-reach processes, and the wait counts against the action's timeout.
  Short-link hops and image downloads are not paced.
- **Rate limits.** HTTP 429 becomes `RATE_LIMITED`, which pauses the whole
  channel for one hour; a `Retry-After` value is passed on in the hint. A 429 on
  a later page, or on some images of a download, returns what was already
  collected and does not pause the channel.
- **Redirects.** Resource calls and image downloads follow no redirects at all.
- **Test network block.** `tests/conftest.py` blocks the HTTP and HTTPS
  handlers of `urllib.request` as well as `urlopen`.
- **Release acceptance.** `scripts/record_release_acceptance.py` feeds `board`
  from `boards`, and `related` and `download` from `pins`; downloads go to a
  temporary folder.

## Work split

Wave 1, in parallel, each owning its files:

1. API client + `tests/test_pinterest_api.py`
2. Parser + `tests/test_pinterest_parse.py`
3. Downloader + `tests/test_pinterest_download.py`
4. Channel + `tests/test_pinterest_channel.py`
5. Registration and existing tests (`channels/__init__.py`, `runtime/onboarding.py`,
   `tests/test_channels.py`, `tests/test_channel_contracts.py`, `tests/test_url_security.py`, `pyproject.toml`)
6. READMEs, CJK (`README.md`, `docs/README_ja.md`, `docs/README_ko.md`)
7. READMEs, other (`docs/README_en.md`, `_es`, `_pt-BR`, `_ar`)
8. Skill and release docs (`agent_reach/skill/**`, `llms.txt`, `CHANGELOG.md`, `CONTRIBUTING.md` untouched)

Wave 2: independent review of the code against this contract, then a live
end-to-end run of every action and `agent-reach check pinterest`.

## Out of scope

Logged-in features (home feed, saving pins, comments), video file download,
and `.github/release-acceptance.json` (a maintainer records that at release).
