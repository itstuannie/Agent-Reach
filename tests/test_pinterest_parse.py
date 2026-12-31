# -*- coding: utf-8 -*-
"""Pinterest target parsing and normalization. All fixtures are synthetic."""

import pytest

from agent_reach.channels import _pinterest_parse as parse
from agent_reach.runtime.result import BAD_INPUT, ReachError

SIG_A, SIG_B, SIG_C = "a1" * 16, "b2" * 16, "c3" * 16
OPAQUE = "e1_Made-Up_Opaque--Id42"


def img(sig, size="originals", ext="jpg"):
    return f"https://i.pinimg.com/{size}/{sig[:2]}/{sig[2:4]}/{sig[4:6]}/{sig}.{ext}"


def variants(sig, ext="jpg", original="orig"):
    return {
        "236x": {"url": img(sig, "236x"), "width": 236, "height": 354},
        original: {"url": img(sig, ext=ext), "width": 1000, "height": 1500},
        "736x": {"url": img(sig, "736x"), "width": 736, "height": 1104},
    }


def make_pin(**extra):
    return {
        "type": "pin",
        "id": "1234567890",
        "title": "Oak shelf",
        "description": "A shelf made of oak",
        "images": variants(SIG_A),
        "pinner": {"username": "maker_one", "full_name": "Maker One"},
        **extra,
    }


def video(name, height, **extra):
    return {
        "url": f"https://v1.pinimg.com/videos/{name}",
        "width": 720,
        "height": height,
        "duration": 5000,
        "thumbnail": img(SIG_B),
        **extra,
    }


def assert_bad(func, *args):
    with pytest.raises(ReachError) as caught:
        func(*args)
    assert caught.value.code == BAD_INPUT
    return caught.value.message


# --- targets ---


@pytest.mark.parametrize(
    "target, expected",
    [
        ("1234567890", ("pin", "1234567890")),
        (" 1234567890 ", ("pin", "1234567890")),
        (OPAQUE, ("pin", OPAQUE)),
        ("https://www.pinterest.com/pin/123/", ("pin", "123")),
        ("https://www.pinterest.com/pin/123?utm=x#frag", ("pin", "123")),
        ("https://www.pinterest.com/pin/123/sent/?invite_code=x", ("pin", "123")),
        ("pinterest.com/pin/123/", ("pin", "123")),
        ("HTTPS://WWW.PINTEREST.COM/pin/123/", ("pin", "123")),
        ("https://www.pinterest.com:443/pin/123/", ("pin", "123")),
        ("https://br.pinterest.com/pin/oak-shelf--123/", ("pin", "123")),
        ("https://www.pinterest.com/pin/size-12--34--567/", ("pin", "567")),
        ("https://www.pinterest.com/pin/%C3%A9tag%C3%A8re--123/", ("pin", "123")),
        (f"https://www.pinterest.com/pin/{OPAQUE}/", ("pin", OPAQUE)),
        (f"https://www.pinterest.com/pin/oak-shelf--{OPAQUE}/", ("pin", OPAQUE)),
        ("https://pin.it/AbC123", ("short", "https://pin.it/AbC123")),
        ("pin.it/AbC123", ("short", "https://pin.it/AbC123")),
        (img(SIG_A), ("image", img(SIG_A))),
        ("i.pinimg.com/736x/aa/bb/cc/x.jpg", ("image", "https://i.pinimg.com/736x/aa/bb/cc/x.jpg")),
        ("https://www.pinterest.com/maker_one/oak-shelves/", ("board", ("maker_one", "oak-shelves"))),
        ("https://www.pinterest.com/maker_one/oak/small-ones/", ("board", ("maker_one", "oak"))),
        ("https://www.pinterest.com/maker_one/caf%C3%A9-%E6%9C%A8/", ("board", ("maker_one", "café-木"))),
        ("https://www.pinterest.com/maker_one/café/", ("board", ("maker_one", "café"))),
        ("https://www.pinterest.com/maker_one/%E0%A4%B2%E0%A4%95%E0%A4%A1%E0%A4%BC%E0%A5%80/", ("board", ("maker_one", "लकड़ी"))),
        ("https://www.pinterest.com/maker_one/_oak+pine/", ("board", ("maker_one", "_oak+pine"))),
        ("https://www.pinterest.com/maker_one/%E6%9C%A8%E3%83%BB%E6%A3%9A/", ("board", ("maker_one", "木・棚"))),
        ("https://www.pinterest.com/maker_one/", ("user", "maker_one")),
        ("https://www.pinterest.com/maker_one", ("user", "maker_one")),
        *[
            (f"https://www.pinterest.com/maker_one/{tab}/", ("user", "maker_one"))
            for tab in ("_saved", "_created", "_pins", "pins", "boards")
        ],
    ],
)
def test_classify_target_accepts(target, expected):
    assert parse.classify_target(target) == expected


@pytest.mark.parametrize("domain", [d for d in parse.DOMAINS if d != "pin.it"])
def test_classify_target_accepts_regional_hosts(domain):
    assert parse.classify_target(f"https://www.{domain}/pin/123/") == ("pin", "123")


@pytest.mark.parametrize(
    "target",
    [
        None,
        123,
        "",
        "   ",
        "oak shelf",
        "maker_one",
        "maker_one/oak",
        "e1_",
        "e1_bad!",
        "١٢٣",
        "http://www.pinterest.com/pin/123/",
        "ftp://www.pinterest.com/pin/123/",
        "javascript:alert(1)",
        "file:///pin/123/",
        "//www.pinterest.com/pin/123/",
        "https://user@www.pinterest.com/pin/123/",
        "https://user:pw@www.pinterest.com/pin/123/",
        "https://pinterest.com@evil.test/pin/123/",
        "https://www.pinterest.com:8443/pin/123/",
        "https://www.pinterest.com:bad/pin/123/",
        "https://pinterest.com.evil.test/pin/123/",
        "https://notpinterest.com/pin/123/",
        "https://evil.test/pinterest.com/pin/123/",
        "https://evil.test\\@pinterest.com/pin/123/",
        "https://pin.it.evil.test/AbC",
        "https://pinimg.com.evil.test/736x/a.jpg",
        "http://i.pinimg.com/736x/aa/bb/cc/x.jpg",
        "https://i.pinimg.com/",
        "https://pin.it/",
        "https://pin.it/a/b",
        "https://www.pinterest.com/",
        "https://www.pinterest.com/pin/",
        "https://www.pinterest.com/pin/not-an-id/",
        "https://www.pinterest.com/pin/oak-shelf--12x/",
        "https://www.pinterest.com/pin/123/../../maker_one/",
        "https://www.pinterest.com/maker.one/",
        "https://www.pinterest.com/maker%2Fone/",
        "https://www.pinterest.com/maker_one/a%2Fb/",
        "https://www.pinterest.com/maker_one/a%252Fb/",
        "https://www.pinterest.com/maker_one/../",
        "https://www.pinterest.com/maker_one/%2e%2e/",
        "https://www.pinterest.com/maker_one/a%00b/",
        "https://www.pinterest.com/maker_one/a%0Ab/",
        "https://www.pinterest.com/maker_one/%FF/",
        "https://www.pinterest.com/maker_one/a%E2%80%AEb/",
        "https://www.pinterest.com/maker_one/a/b/c/",
        "https://www.pinterest.com/pin/1\n23/",
        "https://www.pinterest.com/" + "a" * 3000,
    ],
)
def test_classify_target_rejects(target):
    assert assert_bad(parse.classify_target, target)


@pytest.mark.parametrize(
    "segment",
    "search ideas explore today resource business about login signup settings discover "
    "videos shopping Search _ _internal".split(),
)
def test_reserved_pages_are_not_usernames(segment):
    assert_bad(parse.classify_target, f"https://www.pinterest.com/{segment}/")
    assert_bad(parse.classify_target, f"https://www.pinterest.com/{segment}/pins/")
    assert_bad(parse.parse_username, segment)


BOARD_URL = "https://www.pinterest.com/maker_one/oak/"
USER_URL = "https://www.pinterest.com/maker_one/"
PIN_URL = "https://www.pinterest.com/pin/123/"


def test_parse_pin_target():
    assert parse.parse_pin_target(PIN_URL) == "123"
    assert parse.parse_pin_target(OPAQUE) == OPAQUE
    for target in (BOARD_URL, USER_URL, "https://pin.it/AbC", img(SIG_A), "", None):
        assert "pin link" in assert_bad(parse.parse_pin_target, target)


@pytest.mark.parametrize(
    "target, expected",
    [("https://pin.it/AbC", True), ("pin.it/AbC", True), ("https://pin.it/", False),
     ("https://pin.it.evil.test/AbC", False), (PIN_URL, False), ("maker_one/oak", False), (None, False)],
)
def test_is_short_link(target, expected):
    assert parse.is_short_link(target) is expected


def test_parse_board_target():
    for target in (BOARD_URL, "maker_one/oak", "/maker_one/oak/", " maker_one/oak "):
        assert parse.parse_board_target(target) == ("maker_one", "oak")
    assert parse.parse_board_target("maker_one/caf%C3%A9") == ("maker_one", "café")
    for target in (
        PIN_URL, USER_URL, "maker_one", "123", "pin/123", "search/pins", "maker_one/pins",
        "evil.test/oak", "maker_one/a b", "maker_one/..", "a/b/c/d", "", None,
    ):
        assert "board link" in assert_bad(parse.parse_board_target, target)


def test_parse_username():
    for target in ("maker_one", "@maker_one", USER_URL, USER_URL + "_saved/", "pinterest.com/maker_one"):
        assert parse.parse_username(target) == "maker_one"
    assert parse.parse_username("12345") == "12345"
    for target in (PIN_URL, BOARD_URL, "@", "@@a", "a b", "a/b", "@" + USER_URL, "evil.test", "", None):
        assert "username" in assert_bad(parse.parse_username, target)


def test_is_numeric_id():
    assert parse.is_numeric_id("123")
    for value in (OPAQUE, "", "12a", "١٢٣", "123\n", None, 123):
        assert not parse.is_numeric_id(value)


@pytest.mark.parametrize(
    "entry, expected",
    [
        (make_pin(), True),
        ({"type": "pin", "id": "1", "videos": {"video_list": {}}}, True),
        ({"type": "pin", "id": "1", "story_pin_data": {"pages": []}}, True),
        ({"type": "pin", "id": "1", "carousel_data": {"carousel_slots": []}}, True),
        ({"type": "pin", "id": "1", "images": None}, False),
        ({"type": "pin", "images": variants(SIG_A)}, False),
        (make_pin(type="story"), False),
        (None, False),
        ([], False),
        ("pin", False),
    ],
)
def test_is_pin(entry, expected):
    assert parse.is_pin(entry) is expected


# --- images and video ---


def test_plain_pin_prefers_original_then_widest():
    assert parse.pin_images(make_pin()) == [{"url": img(SIG_A), "width": 1000, "height": 1500}]
    images = variants(SIG_A)
    del images["orig"]
    assert parse.pin_images({"images": images})[0]["url"] == img(SIG_A, "736x")
    # An original without a size still wins.
    images["orig"] = {"url": img(SIG_A, ext="png")}
    assert parse.pin_images({"images": images}) == [
        {"url": img(SIG_A, ext="png"), "width": None, "height": None}
    ]


def test_carousel_and_story_images_are_ordered_and_deduplicated():
    pin = make_pin(
        images=variants(SIG_A, ext="png"),
        carousel_data={"carousel_slots": [{"images": variants(SIG_A)}, {"images": variants(SIG_B)}]},
        story_pin_data={
            "pages": [
                {
                    "blocks": [
                        {"text": "no image"},
                        {"image": {"images": {"736x": {"url": img(SIG_B, "736x"), "width": 736}}}},
                        {"image": {"images": variants(SIG_C, original="originals")}},
                    ],
                    "image": {"images": variants(SIG_C, original="originals")},
                }
            ]
        },
    )
    assert [image["url"] for image in parse.pin_images(pin)] == [
        img(SIG_A, ext="png"), img(SIG_B), img(SIG_C),
    ]


def test_duplicate_keeps_its_place_but_takes_the_larger_variant():
    small = {"236x": {"url": img(SIG_A, "236x"), "width": 236, "height": 354}}
    pin = {
        "images": small,
        "carousel_data": {"carousel_slots": [{"images": variants(SIG_B)}, {"images": variants(SIG_A)}]},
    }
    assert [image["url"] for image in parse.pin_images(pin)] == [img(SIG_A), img(SIG_B)]


def test_images_without_signature_deduplicate_by_url():
    slot = {"images": {"orig": {"url": "https://i.pinimg.com/originals/aa/bb/cc/x.jpg"}}}
    assert len(parse.pin_images({"carousel_data": {"carousel_slots": [slot, slot]}})) == 1


def test_image_key():
    assert {parse.image_key(url) for url in (img(SIG_A), img(SIG_A, "236x"), img(SIG_A.upper(), ext="png"))} == {SIG_A}
    unsigned = "https://i.pinimg.com/{}/aa/bb/cc/x.{}"
    assert parse.image_key(unsigned.format("originals", "png")) == parse.image_key(unsigned.format("736x", "jpg"))
    # Same file name in another folder is another picture.
    assert parse.image_key("https://i.pinimg.com/a/x.jpg") != parse.image_key("https://i.pinimg.com/b/x.jpg")


@pytest.mark.parametrize(
    "url",
    [
        None,
        7,
        "",
        "http://i.pinimg.com/originals/a.jpg",
        "https://evil.test/a.jpg",
        "https://pinimg.com.evil.test/a.jpg",
        "https://x@i.pinimg.com/a.jpg",
        "https://i.pinimg.com:8443/a.jpg",
        "https://i.pinimg.com/a b.jpg",
        "https://i.pinimg.com/a\nb.jpg",
        "https://i.pinimg.com/a\\b.jpg",
        "https://i.pinimg.com/é.jpg",
        "https://[bad/a.jpg",
    ],
)
def test_foreign_media_urls_are_dropped(url):
    assert parse.pin_images({"images": {"orig": {"url": url}}}) == []
    assert parse.pin_video({"videos": {"video_list": {"V": {"url": url}}}}) is None


def test_video_prefers_tallest_mp4_then_hls():
    formats = {
        "V_HLSV4": video("a.m3u8", 1920),
        "V_480P": video("b.mp4", 480),
        "V_720P": video("c.mp4", 720),
    }
    assert parse.pin_video({"videos": {"video_list": formats}}) == {
        "url": "https://v1.pinimg.com/videos/c.mp4",
        "width": 720,
        "height": 720,
        "duration_ms": 5000,
        "thumbnail": img(SIG_B),
    }
    hls = {"A": video("low.m3u8", 480), "B": video("high.m3u8", 1280)}
    assert parse.pin_video({"videos": {"video_list": hls}})["url"].endswith("high.m3u8")


@pytest.mark.parametrize("wrap", [lambda v: v, lambda v: {"blocks": [v]}], ids=["page", "block"])
def test_video_in_story_pages(wrap):
    page = wrap({"video": {"video_list": {"V": video("s.m3u8", 640, duration=None, thumbnail="x")}}})
    found = parse.pin_video({"story_pin_data": {"pages": [page]}})
    assert found["url"].endswith("s.m3u8")
    assert found["duration_ms"] is None and found["thumbnail"] is None


def test_pin_video_absent():
    assert parse.pin_video(make_pin()) is None
    assert parse.pin_video({"videos": {"video_list": {"V": video("x.txt", 1)}}}) is None


@pytest.mark.parametrize(
    "url, size, expected",
    [
        (img(SIG_A, ext="png"), "736x", img(SIG_A, "736x")),
        (img(SIG_A, ext="png"), "orig", img(SIG_A, ext="png")),
        (img(SIG_A, "474x"), "orig", img(SIG_A)),
        (img(SIG_A, "136x136"), "236x", img(SIG_A, "236x")),
        (img(SIG_A, "736x"), "474x", img(SIG_A, "474x")),
        ("https://i.pinimg.com/avatars/x.jpg", "736x", "https://i.pinimg.com/avatars/x.jpg"),
        ("https://v1.pinimg.com/videos/a.mp4", "736x", "https://v1.pinimg.com/videos/a.mp4"),
        ("https://evil.test/736x/aa/bb/cc/x.jpg", "orig", "https://evil.test/736x/aa/bb/cc/x.jpg"),
        ("", "orig", ""),
    ],
)
def test_sized_url(url, size, expected):
    assert parse.sized_url(url, size) == expected


def test_sized_url_rejects_unknown_size():
    for size in ("originals", "9999x", "", None):
        assert "orig" in assert_bad(parse.sized_url, img(SIG_A), size)


# --- items ---


def test_pin_item_full():
    item = parse.pin_item(
        make_pin(
            created_at="Sat, 18 Jul 2026 05:44:01 +0200",
            alt_text=" ",
            auto_alt_text="a wooden shelf",
            seo_alt_text="unused",
            link="https://example.com/shelf",
            domain="example.com",
            dominant_color="#966f58",
            board={"id": "55", "name": "Oak", "url": "/maker_one/oak/"},
            repin_count=3,
            comment_count=0,
            reaction_counts={"1": 10, "5": 2, "7": None},
            aggregated_pin_data={"aggregated_stats": {"saves": 12}, "comment_count": 9},
            is_promoted=False,
            pin_join={"visual_annotation": ["Shelf", None, " "] + [f"Tag {n}" for n in range(20)]},
        )
    )
    assert item == {
        "title": "Oak shelf",
        "url": "https://www.pinterest.com/pin/1234567890/",
        "author": "maker_one",
        "published_at": "2026-07-18T03:44:01Z",
        "text": "A shelf made of oak\na wooden shelf",
        "raw": {
            "id": "1234567890",
            "id_kind": "numeric",
            "kind": "image",
            "image": img(SIG_A),
            "images": [{"url": img(SIG_A), "width": 1000, "height": 1500}],
            "thumbnail": img(SIG_A, "236x"),
            "video": None,
            "alt_text": "a wooden shelf",
            "link": "https://example.com/shelf",
            "domain": "example.com",
            "dominant_color": "#966f58",
            "board": {"id": "55", "name": "Oak", "url": "https://www.pinterest.com/maker_one/oak/"},
            "pinner": {
                "username": "maker_one",
                "full_name": "Maker One",
                "url": "https://www.pinterest.com/maker_one/",
            },
            "saves": 12,
            "comments": 0,
            "reactions": 12,
            "is_promoted": False,
            "annotations": ["Shelf"] + [f"Tag {n}" for n in range(9)],
        },
    }


def test_opaque_pin_links_to_its_image():
    item = parse.pin_item(make_pin(id=OPAQUE))
    assert item["url"] == img(SIG_A)
    assert (item["raw"]["id"], item["raw"]["id_kind"]) == (OPAQUE, "opaque")


@pytest.mark.parametrize(
    "fields, title",
    [
        ({"title": " ", "grid_title": "Grid"}, "Grid"),
        ({"title": None, "closeup_unified_title": "Closeup"}, "Closeup"),
        ({"title": {"format": "x"}, "description": "word\n" * 40}, ("word " * 16).strip()),
        ({"title": "", "alt_text": "alt"}, "A shelf made of oak"),
        ({"title": "", "description": " ", "alt_text": " ", "auto_alt_text": "auto\n text"}, "auto text"),
        ({"title": "", "description": None, "seo_alt_text": "word " * 40}, ("word " * 16).strip()),
        ({"title": "", "description": " "}, None),
    ],
)
def test_pin_title_fallbacks(fields, title):
    assert parse.pin_item(make_pin(**fields))["title"] == title


@pytest.mark.parametrize(
    "fields, text",
    [
        ({"closeup_unified_description": "Unified"}, "Unified"),
        ({"alt_text": "A shelf made of oak "}, "A shelf made of oak"),
        ({"description": " ", "alt_text": "alt"}, "alt"),
        ({"description": None}, None),
        ({"title": "", "alt_text": "alt"}, "A shelf made of oak\nalt"),
        ({"title": "", "description": None, "alt_text": "alt"}, None),
    ],
)
def test_pin_text(fields, text):
    assert parse.pin_item(make_pin(**fields))["text"] == text


def test_pin_author_fallbacks():
    creator, origin = {"username": "maker_two"}, {"username": "maker_three"}
    assert parse.pin_item(make_pin(pinner=None, native_creator=creator))["author"] == "maker_two"
    assert parse.pin_item(make_pin(pinner={}, origin_pinner=origin))["author"] == "maker_three"
    anonymous = parse.pin_item(make_pin(pinner=None))
    assert anonymous["author"] is None and anonymous["raw"]["pinner"] is None


@pytest.mark.parametrize(
    "value, expected",
    [
        ("Sat, 18 Jul 2026 03:44:01 +0000", "2026-07-18T03:44:01Z"),
        ("Sat, 18 Jul 2026 03:44:01 -0000", "2026-07-18T03:44:01Z"),
        ("Sat, 99 Jul 2026 03:44:01 +0000", None),
        ("Fri, 31 Dec 9999 23:00:00 -2300", None),
        ("yesterday", None),
        ("", None),
        (1784346241, None),
    ],
)
def test_pin_date(value, expected):
    assert parse.pin_item(make_pin(created_at=value))["published_at"] == expected


def test_pin_kinds():
    videos = {"video_list": {"V": video("a.mp4", 720)}}
    carousel = {"carousel_slots": [{"images": variants(SIG_B)}]}
    page = {"image": {"images": variants(SIG_B, original="originals")}}
    for fields, kind in (
        ({"videos": videos, "carousel_data": carousel}, "video"),
        ({"carousel_data": carousel}, "carousel"),
        ({"story_pin_data": {"pages": [page]}}, "story"),
        ({"story_pin_data": {"pages": []}}, "image"),
    ):
        assert parse.pin_item(make_pin(**fields))["raw"]["kind"] == kind


def test_pin_raw_fallbacks():
    raw = parse.pin_item(
        make_pin(
            repin_count=4,
            aggregated_pin_data={"comment_count": 2},
            domain="Uploaded by user",
            link="javascript:alert(1)",
            images={"736x": {"url": img(SIG_A, "736x")}},
        )
    )["raw"]
    assert (raw["saves"], raw["comments"], raw["reactions"]) == (4, 2, None)
    assert raw["domain"] is None and raw["link"] is None
    assert raw["thumbnail"] == img(SIG_A, "236x")


JUNK = [None, 0, -1, True, 1.5, float("nan"), float("inf"), "", "x", [], [None], {}, {"x": None}, [{"images": 3}]]


@pytest.mark.parametrize("junk", JUNK, ids=repr)
def test_junk_never_raises(junk):
    keys = set(make_pin()) | set(
        "grid_title closeup_unified_description created_at alt_text domain link board videos "
        "story_pin_data carousel_data aggregated_pin_data reaction_counts repin_count "
        "comment_count pin_join is_promoted native_creator origin_pinner owner url name "
        "username full_name about website_url verified_identity pin_count".split()
    )
    cases = [junk, {}, dict.fromkeys(keys, junk)] + [make_pin(**{key: junk}) for key in keys]
    cases += [
        {"images": {"orig": junk}},
        {"images": {"orig": {"url": img(SIG_A), "width": junk, "height": junk}}},
        {"videos": {"video_list": junk}},
        {"videos": {"video_list": {"V": junk}}},
        {"videos": {"video_list": {"V": video("a.mp4", junk)}}},
        {"carousel_data": {"carousel_slots": junk}},
        {"carousel_data": {"carousel_slots": [junk]}},
        {"story_pin_data": {"pages": junk}},
        {"story_pin_data": {"pages": [junk]}},
        {"story_pin_data": {"pages": [{"blocks": junk, "image": junk, "video": junk}]}},
        {"story_pin_data": {"pages": [{"blocks": [{"image": {"images": junk}}]}]}},
        {"aggregated_pin_data": {"aggregated_stats": junk}},
        {"reaction_counts": {"1": junk}},
        {"pin_join": {"visual_annotation": junk}},
    ]
    for case in cases:
        parse.is_pin(case)
        for build in (parse.pin_item, parse.board_item, parse.user_item):
            assert set(build(case)) == {"title", "url", "author", "published_at", "text", "raw"}


def test_board_item():
    board = {
        "id": "55",
        "name": "Oak",
        "url": "/maker_one/oak/",
        "description": "Shelves",
        "owner": {"username": "maker_one"},
        "pin_count": 7,
        "follower_count": 0,
        "section_count": 1,
        "image_cover_hd_url": "",
        "image_cover_url": img(SIG_A),
        "privacy": "public",
    }
    url = "https://www.pinterest.com/maker_one/oak/"
    assert parse.board_item(board) == {
        "title": "Oak",
        "url": url,
        "author": "maker_one",
        "published_at": None,
        "text": "Shelves",
        "raw": {
            "id": "55",
            "name": "Oak",
            "url": url,
            "pin_count": 7,
            "follower_count": 0,
            "section_count": 1,
            "owner": "maker_one",
            "cover": img(SIG_A),
            "privacy": "public",
        },
    }
    assert parse.board_item({**board, "url": "https://evil.test/a/"})["url"] is None
    assert parse.board_item({**board, "url": "//evil.test/a/"})["url"] == "https://www.pinterest.com/evil.test/a/"


def test_user_item():
    user = {
        "id": "77",
        "username": "maker_one",
        "full_name": "Maker One",
        "about": "Wood things",
        "created_at": "Sun, 21 Jul 2024 05:02:18 +0000",
        "follower_count": 5,
        "following_count": 6,
        "pin_count": 7,
        "board_count": 8,
        "website_url": "https://example.com/",
        "image_medium_url": img(SIG_A),
        "verified_identity": {},
        "is_verified_merchant": False,
        "domain_verified": False,
    }
    assert parse.user_item(user) == {
        "title": "Maker One",
        "url": "https://www.pinterest.com/maker_one/",
        "author": "maker_one",
        "published_at": "2024-07-21T05:02:18Z",
        "text": "Wood things",
        "raw": {
            "id": "77",
            "username": "maker_one",
            "full_name": "Maker One",
            "about": "Wood things",
            "follower_count": 5,
            "following_count": 6,
            "pin_count": 7,
            "board_count": 8,
            "website_url": "https://example.com/",
            "avatar": img(SIG_A),
            "verified": False,
        },
    }
    assert parse.user_item({**user, "full_name": " "})["title"] == "maker_one"
    for extra in (
        {"verified_identity": {"verified": True}},
        {"is_verified_merchant": True},
        {"domain_verified": True},
    ):
        assert parse.user_item({**user, **extra})["raw"]["verified"] is True
