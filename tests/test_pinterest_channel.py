# -*- coding: utf-8 -*-
"""Tests for the ``pinterest`` channel: how actions map to resource calls and items.

The HTTP client and the downloader are stubbed; target parsing and item
shaping run for real on synthetic entries.
"""

from pathlib import Path

import pytest

from agent_reach.channels import pinterest as pt
from agent_reach.channels.pinterest import PinterestChannel
from agent_reach.runtime.dispatch import run_action
from agent_reach.runtime.result import NOT_FOUND, ReachError

PIN_ID = "100000000000000001"
OPAQUE_ID = "e1_AbCdEfGh123"
PIN_LINK = f"https://www.pinterest.com/pin/{PIN_ID}/"
BOARD_LINK = "https://www.pinterest.com/maker_one/oak-chairs/"


def image_url(n, size="originals"):
    sig = f"{n:032x}"
    return f"https://i.pinimg.com/{size}/{sig[:2]}/{sig[2:4]}/{sig[4:6]}/{sig}.jpg"


def make_pin(n, pin_id=None):
    return {
        "type": "pin",
        "id": pin_id or str(100000000000000000 + n),
        "title": f"Chair {n}",
        "images": {
            "orig": {"url": image_url(n), "width": 1000, "height": 1500},
            "236x": {"url": image_url(n, "236x"), "width": 236, "height": 354},
        },
        "pinner": {"username": "maker_one", "full_name": "Maker One"},
    }


STORY = {"type": "story", "id": "s1"}
BOARD = {"type": "board", "id": "555", "name": "Oak chairs", "url": "/maker_one/oak-chairs/"}
USER = {"type": "user", "id": "777", "username": "maker_one", "full_name": "Maker One"}


class FakeApi:
    """Records resource calls and answers from two dicts keyed by resource name."""

    def __init__(self):
        self.calls = []
        self.data = {"PinResource": make_pin(1), "BoardResource": BOARD, "UserResource": USER}
        self.feeds = {}
        self.short = PIN_LINK

    def resource_get(self, resource, options, source_url, *, timeout):
        self.calls.append((resource, options, source_url, None))
        assert timeout > 0
        data = self.data[resource]
        if isinstance(data, Exception):
            raise data
        return {"data": data}

    def paged(self, resource, options, source_url, *, limit, timeout, keep=None, max_pages=8):
        self.calls.append((resource, options, source_url, limit))
        assert timeout > 0
        return [e for e in self.feeds.get(resource, []) if keep is None or keep(e)][:limit]

    def resolve_short_link(self, url, *, timeout):
        self.calls.append(("short", url))
        return self.short

    @property
    def names(self):
        return [call[0] for call in self.calls]


@pytest.fixture
def fake(monkeypatch):
    fake = FakeApi()
    for name in ("resource_get", "paged", "resolve_short_link"):
        monkeypatch.setattr(pt.api, name, getattr(fake, name))
    return fake


@pytest.fixture
def saved(monkeypatch, tmp_path):
    calls = []

    def download_images(urls, *, dest, prefix="", timeout):
        assert timeout > 0
        calls.append({"urls": list(urls), "dest": dest, "prefix": prefix})
        return [
            {"path": str(tmp_path / f"{i}.jpg"), "url": url, "bytes": 10, "content_type": "image/jpeg"}
            for i, url in enumerate(urls)
        ]

    monkeypatch.setattr(pt.download, "download_images", download_images)
    return calls


def run(action, **params):
    return run_action(PinterestChannel(), action, params)


def items(result):
    assert result["ok"], result["error"]
    return result["items"]


def error(result, code):
    assert not result["ok"]
    assert result["error"]["code"] == code, result["error"]
    return result["error"]


# --- can_handle ---


@pytest.mark.parametrize(
    "url, expected",
    [
        ("https://pinterest.com/pin/1/", True),
        (PIN_LINK, True),
        ("https://de.pinterest.com/pin/1/", True),
        ("https://pin.it/abc123", True),
        ("https://pinterest.com.evil.test/pin/1/", False),
        ("https://notpinterest.com/pin/1/", False),
        ("https://www.pinterest.com@evil.test/pin/1/", False),
        ("https://user:pw@www.pinterest.com/pin/1/", False),
        ("https://example.com/?u=https://pin.it/abc", False),
        ("", False),
    ],
)
def test_can_handle(url, expected):
    assert PinterestChannel().can_handle(url) is expected


# --- validation ---


@pytest.mark.parametrize("action, arg", [("search", "query"), ("board", "target"), ("pins", "username"),
                                         ("boards", "username"), ("related", "target"), ("download", "target")])
def test_limit_above_100_is_rejected(fake, action, arg):
    assert "100" in error(run(action, **{arg: "x", "limit": 101}), "BAD_INPUT")["message"]
    assert fake.calls == []


def test_unknown_size_is_rejected(fake, saved):
    assert "736x" in error(run("download", target=PIN_LINK, size="huge"), "BAD_INPUT")["message"]
    assert fake.calls == [] and saved == []


# --- listings ---


def test_search_keeps_pins_and_quotes_the_query(fake):
    fake.feeds["BaseSearchResource"] = [make_pin(1), STORY, make_pin(2, OPAQUE_ID), make_pin(3)]
    result = run("search", query="oak & ash?x=1", limit=2)
    assert result["backend"] == "pinterest-web"
    assert [i["title"] for i in items(result)] == ["Chair 1", "Chair 2"]
    assert result["items"][0]["url"] == PIN_LINK
    assert result["items"][1]["raw"]["images"][0]["url"] == image_url(2)
    assert fake.calls == [
        (
            "BaseSearchResource",
            {"query": "oak & ash?x=1", "scope": "pins", "rs": "typed"},
            "/search/pins/?q=oak+%26+ash%3Fx%3D1&rs=typed",
            2,
        )
    ]


@pytest.mark.parametrize("action, params", [
    ("search", {"query": "x"}), ("board", {"target": BOARD_LINK}), ("pins", {"username": "maker_one"}),
    ("boards", {"username": "maker_one"}), ("related", {"target": PIN_ID}), ("read", {"target": BOARD_LINK}),
])
def test_empty_listing_is_not_found(fake, action, params):
    assert error(run(action, **params), "NOT_FOUND")["message"] == "nothing found"


@pytest.mark.parametrize("target", [BOARD_LINK, "maker_one/oak-chairs"])
def test_board_looks_up_the_id_then_reads_the_feed(fake, target):
    fake.feeds["BoardFeedResource"] = [STORY, make_pin(1)]
    assert len(items(run("board", target=target, limit=40))) == 1
    assert fake.calls == [
        (
            "BoardResource",
            {"username": "maker_one", "slug": "oak-chairs", "field_set_key": "detailed"},
            "/maker_one/oak-chairs/",
            None,
        ),
        (
            "BoardFeedResource",
            {
                "board_id": "555",
                "board_url": "/maker_one/oak-chairs/",
                "currentFilter": -1,
                "field_set_key": "react_grid_pin",
                "filter_section_pins": True,
                "sort": "default",
                "layout": "default",
                "page_size": 25,
            },
            "/maker_one/oak-chairs/",
            40,
        ),
    ]


def test_board_slug_is_quoted_in_paths_only(fake):
    fake.feeds["BoardFeedResource"] = [make_pin(1)]
    items(run("board", target="https://www.pinterest.com/maker_one/caf%C3%A9+oak/"))
    (_, lookup, path, _), (_, feed, feed_path, _) = fake.calls
    assert lookup["slug"] == "café+oak"
    assert path == feed_path == feed["board_url"] == "/maker_one/caf%C3%A9%2Boak/"


def test_board_follows_a_short_link(fake):
    fake.short = BOARD_LINK
    fake.feeds["BoardFeedResource"] = [make_pin(1)]
    assert len(items(run("board", target="https://pin.it/abc123"))) == 1
    assert fake.names == ["short", "BoardResource", "BoardFeedResource"]


@pytest.mark.parametrize("target, calls", [("https://pin.it/abc123", ["short"]), (PIN_LINK, [])])
def test_board_rejects_a_pin(fake, target, calls):
    assert "board link" in error(run("board", target=target), "BAD_INPUT")["message"]
    assert fake.names == calls


def test_pins_and_boards_of_a_user(fake):
    fake.feeds["UserPinsResource"] = [make_pin(1), STORY]
    fake.feeds["BoardsResource"] = [BOARD, STORY]
    assert [i["url"] for i in items(run("pins", username="@maker_one", limit=3))] == [PIN_LINK]
    assert [i["title"] for i in items(run("boards", username="maker_one", limit=4))] == ["Oak chairs"]
    assert fake.calls == [
        (
            "UserPinsResource",
            {"username": "maker_one", "page_size": 3, "field_set_key": "grid_item"},
            "/maker_one/",
            3,
        ),
        (
            "BoardsResource",
            {
                "username": "maker_one",
                "page_size": 4,
                "field_set_key": "profile_grid_item",
                "privacy_filter": "all",
                "sort": "last_pinned_to",
            },
            "/maker_one/",
            4,
        ),
    ]


def test_user_profile(fake):
    (item,) = items(run("user", username="https://www.pinterest.com/maker_one/"))
    assert item["url"] == "https://www.pinterest.com/maker_one/"
    options = {"username": "maker_one", "field_set_key": "unauth_profile"}
    assert fake.calls == [("UserResource", options, "/maker_one/", None)]


@pytest.mark.parametrize("target", [PIN_ID, PIN_LINK, "https://pin.it/abc123"])
def test_related(fake, target):
    fake.feeds["RelatedPinFeedResource"] = [make_pin(2), STORY]
    assert len(items(run("related", target=target, limit=5))) == 1
    options = {"pin": PIN_ID, "page_size": 5, "add_vase": True, "source": "unknown"}
    assert fake.calls[-1] == ("RelatedPinFeedResource", options, f"/pin/{PIN_ID}/", 5)


def test_related_needs_a_pin(fake):
    error(run("related", target=BOARD_LINK), "BAD_INPUT")
    assert fake.calls == []


# --- read ---


def test_read_pin(fake):
    (item,) = items(run("read", target=PIN_LINK))
    assert item["raw"]["images"][0]["url"] == image_url(1)
    options = {"id": PIN_ID, "field_set_key": "unauth_react_main_pin"}
    assert fake.calls == [("PinResource", options, f"/pin/{PIN_ID}/", None)]


def test_read_follows_a_short_link(fake):
    assert items(run("read", target="https://pin.it/abc123"))[0]["url"] == PIN_LINK
    assert fake.names == ["short", "PinResource"]


def test_read_stops_at_a_second_short_link(fake):
    fake.short = "https://pin.it/other"
    error(run("read", target="https://pin.it/abc123"), "UPSTREAM_BROKEN")
    assert fake.names == ["short"]


def test_read_board_and_profile(fake):
    fake.feeds["BoardFeedResource"] = [make_pin(n) for n in range(1, 31)]
    assert len(items(run("read", target=BOARD_LINK))) == 25
    assert items(run("read", target="https://www.pinterest.com/maker_one/"))[0]["author"] == "maker_one"
    assert fake.names == ["BoardResource", "BoardFeedResource", "UserResource"]


def test_read_image_points_to_download(fake):
    assert "pinterest download" in error(run("read", target=image_url(1)), "BAD_INPUT")["hint"]


@pytest.mark.parametrize("action", ["read", "related", "download"])
@pytest.mark.parametrize("target", [OPAQUE_ID, f"https://www.pinterest.com/pin/{OPAQUE_ID}/"])
def test_opaque_ids_explain_themselves(fake, saved, action, target):
    hint = error(run(action, target=target), "BAD_INPUT")["hint"]
    assert "raw.images" in hint and "pinterest download <i.pinimg.com URL>" in hint
    assert fake.calls == [] and saved == []


@pytest.mark.parametrize("target", ["https://example.com/pin/1/", "not a target"])
def test_read_unknown_target(fake, target):
    error(run("read", target=target), "BAD_INPUT")
    assert fake.calls == []


def test_upstream_not_found_is_passed_on(fake):
    fake.data["PinResource"] = ReachError(NOT_FOUND, "Pin not found.")
    assert error(run("read", target=PIN_ID), "NOT_FOUND")["message"] == "Pin not found."


@pytest.mark.parametrize("resource, target", [
    ("PinResource", PIN_LINK), ("BoardResource", BOARD_LINK), ("UserResource", "https://www.pinterest.com/maker_one/"),
])
def test_empty_resource_is_not_found(fake, resource, target):
    fake.data[resource] = None
    error(run("read", target=target), "NOT_FOUND")


# --- download ---


def test_download_mixes_targets_in_order(fake, saved, tmp_path):
    fake.feeds["BoardFeedResource"] = [make_pin(1), make_pin(3)]  # pin 1 is also given directly
    target = f"{image_url(2, '736x')} {PIN_LINK} {BOARD_LINK}"
    got = items(run("download", target=target, out=str(tmp_path)))
    assert saved == [
        {"urls": [image_url(2), image_url(1), image_url(3)], "dest": tmp_path, "prefix": "pinterest"}
    ]
    assert [i["raw"]["source"] for i in got] == [image_url(2, "736x"), PIN_LINK, BOARD_LINK]
    assert got[0] == {
        "title": "0.jpg",
        "url": image_url(2),
        "author": None,
        "published_at": None,
        "text": str(tmp_path / "0.jpg"),
        "raw": {
            "path": str(tmp_path / "0.jpg"),
            "bytes": 10,
            "content_type": "image/jpeg",
            "source": image_url(2, "736x"),
            "requested": 3,
            "saved": 3,
        },
    }


def test_download_reports_a_shortfall(fake, monkeypatch, tmp_path):
    def one_failed_one_smaller(urls, *, dest, prefix="", timeout):
        # The downloader falls back to the 736x JPEG when an original is not served.
        return [{"path": str(tmp_path / "a.jpg"), "url": image_url(2, "736x"), "bytes": 1, "content_type": "image/jpeg"}]

    monkeypatch.setattr(pt.download, "download_images", one_failed_one_smaller)
    (item,) = items(run("download", target=f"{image_url(1)} {image_url(2)}"))
    assert (item["raw"]["requested"], item["raw"]["saved"]) == (2, 1)
    assert item["raw"]["source"] == image_url(2)


def test_download_keeps_unsigned_images_with_the_same_name_apart(fake, saved):
    urls = ["https://i.pinimg.com/a/cover.jpg", "https://i.pinimg.com/b/cover.jpg"]
    run("download", target=" ".join(urls))
    assert saved[0]["urls"] == urls


def test_download_treats_sizes_of_one_image_as_one(fake, saved):
    run("download", target=f"{image_url(1)} {image_url(1, '236x')}", size="474x")
    assert saved[0]["urls"] == [image_url(1, "474x")]


def test_download_stops_at_the_limit(fake, saved):
    fake.feeds["BoardFeedResource"] = [make_pin(n) for n in range(1, 9)]
    assert len(items(run("download", target=f"{BOARD_LINK} {PIN_LINK}", limit=3))) == 3
    assert fake.names == ["BoardResource", "BoardFeedResource"]
    assert saved[0]["prefix"] == "oak-chairs"


def test_download_short_link_and_profile(fake, saved):
    fake.feeds["UserPinsResource"] = [make_pin(5)]
    run("download", target="https://pin.it/abc123 https://www.pinterest.com/maker_one/")
    assert saved[0]["urls"] == [image_url(1), image_url(5)]


def test_download_out_is_left_to_the_downloader(fake, saved):
    run("download", target=PIN_LINK)
    run("download", target=PIN_LINK, out="~/pins")
    assert [call["dest"] for call in saved] == [None, Path("~/pins")]
    assert saved[0]["prefix"] == PIN_ID


def test_download_without_images_is_not_found(fake, saved):
    fake.data["PinResource"] = {"type": "pin", "id": PIN_ID, "images": {}}
    error(run("download", target=PIN_LINK), "NOT_FOUND")
    assert saved == []


def test_download_caps_the_number_of_targets(fake, saved):
    error(run("download", target=" ".join([PIN_LINK] * 21)), "BAD_INPUT")
    assert fake.calls == [] and saved == []


# --- time budget ---


def test_all_requests_share_one_deadline(fake, monkeypatch):
    now = [100.0]
    monkeypatch.setattr(pt.time, "monotonic", lambda: now[0])
    seen = []

    def slow_get(resource, options, source_url, *, timeout):
        seen.append(timeout)
        now[0] += 6
        return {"data": BOARD}

    def slow_feed(*args, timeout, **kwargs):
        seen.append(timeout)
        return [make_pin(1)]

    monkeypatch.setattr(pt.api, "resource_get", slow_get)
    monkeypatch.setattr(pt.api, "paged", slow_feed)
    channel = PinterestChannel()
    channel._web_board(target=BOARD_LINK, limit=5, timeout=10)
    assert seen == [10, 4]
    with pytest.raises(ReachError) as caught:
        channel._web_board(target=BOARD_LINK, limit=5, timeout=5)
    assert caught.value.code == "TIMEOUT"
