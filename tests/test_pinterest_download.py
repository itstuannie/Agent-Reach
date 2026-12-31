# -*- coding: utf-8 -*-
"""Pinterest image downloads: URL checks, limits, filenames and atomic writes.

Responses are injected below urllib's opener, so the redirect and error
handling under test is the real one. No sockets are opened.
"""

import io
import os
import time
import urllib.error
import urllib.request
from email.message import Message
from urllib.response import addinfourl

import pytest

from agent_reach.backends import pinterest_download as pd
from agent_reach.runtime.result import (
    BAD_INPUT,
    NOT_FOUND,
    RATE_LIMITED,
    TIMEOUT,
    UPSTREAM_BROKEN,
    ReachError,
)

SIG_A = "0a" * 16
SIG_B = "1b" * 16
URL_A = f"https://i.pinimg.com/originals/0a/0a/0a/{SIG_A}.png"
URL_A_736 = f"https://i.pinimg.com/736x/0a/0a/0a/{SIG_A}.jpg"
URL_B = f"https://i.pinimg.com/736x/1b/1b/1b/{SIG_B}.jpg"


class FakeWeb:
    def __init__(self):
        self.pages = {}
        self.calls = []
        self.requests = []

    def add(self, url, body=b"img", content_type="image/jpeg", status=200, **headers):
        self.pages[url] = (status, {"Content-Type": content_type, **headers}, body)

    def open(self, _handler, request):
        self.calls.append(request.full_url)
        self.requests.append(request)
        page = self.pages.get(request.full_url, (404, {}, b""))
        if isinstance(page, Exception):
            raise page
        status, headers, body = page
        message = Message()
        for name, value in headers.items():
            message[name.replace("_", "-")] = value
        stream = body if hasattr(body, "read1") else io.BytesIO(body)
        response = addinfourl(stream, message, request.full_url, status)
        response.msg = "status"
        return response


@pytest.fixture(autouse=True)
def web(monkeypatch):
    fake = FakeWeb()
    monkeypatch.setattr(
        urllib.request.HTTPSHandler, "https_open", lambda self, req: fake.open(self, req)
    )
    return fake


def _error(urls, dest, **kwargs):
    kwargs.setdefault("timeout", 5)
    with pytest.raises(ReachError) as caught:
        pd.download_images(urls, dest=dest, **kwargs)
    return caught.value.code


def _symlink(link, target):
    try:
        os.symlink(target, link, target_is_directory=target.is_dir())
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are unavailable")


def test_saves_images_in_order(tmp_path, web):
    web.add(URL_A, b"png-data", "image/png", Content_Length="8")
    web.add(URL_B, b"jpeg", "image/jpeg; charset=binary")
    out = tmp_path / "new" / "pins"

    result = pd.download_images([URL_A, URL_B], dest=out, prefix="cats", timeout=5)

    out = out.resolve()
    first, second = out / f"cats-01-{SIG_A}.png", out / f"cats-02-{SIG_B}.jpg"
    assert result == [
        {"path": str(first), "url": URL_A, "bytes": 8, "content_type": "image/png"},
        {"path": str(second), "url": URL_B, "bytes": 4, "content_type": "image/jpeg"},
    ]
    assert first.read_bytes() == b"png-data"
    assert second.read_bytes() == b"jpeg"
    assert sorted(out.iterdir()) == [first, second]
    assert web.requests[0].get_header("User-agent") == "agent-reach/1.0"


def test_default_folder_follows_home(isolated_home, web):
    web.add(URL_B)
    expected = isolated_home / ".agent-reach" / "downloads" / "pinterest"
    assert pd.default_download_dir() == expected
    assert not expected.exists()

    pd.download_images([URL_B], dest=None, timeout=5)

    assert (expected / f"01-{SIG_B}.jpg").is_file()


def test_tilde_folder_follows_home(isolated_home, web):
    web.add(URL_B)
    pd.download_images([URL_B], dest=pd.Path("~/pins"), timeout=5)
    assert (isolated_home / "pins" / f"01-{SIG_B}.jpg").is_file()


def test_duplicates_are_fetched_once(tmp_path, web):
    web.add(URL_A)
    web.add(URL_B)
    result = pd.download_images([URL_B, URL_A, URL_B], dest=tmp_path, timeout=5)
    assert [entry["url"] for entry in result] == [URL_B, URL_A]
    assert web.calls == [URL_B, URL_A]


def test_downloading_again_replaces_the_file(tmp_path, web):
    web.add(URL_B, b"old")
    pd.download_images([URL_B], dest=tmp_path / "out", timeout=5)
    web.add(URL_B, b"new")
    pd.download_images([URL_B], dest=tmp_path / "out", timeout=5)
    assert [p.read_bytes() for p in (tmp_path / "out").iterdir()] == [b"new"]


@pytest.mark.parametrize(
    "bad",
    [
        "http://i.pinimg.com/736x/a.jpg",
        "https://example.com/a.jpg",
        "https://i.pinimg.com.evil.test/a.jpg",
        "https://evilpinimg.com/a.jpg",
        "https://user@i.pinimg.com/a.jpg",
        "https://user:pw@i.pinimg.com/a.jpg",
        "https://i.pinimg.com@evil.test/a.jpg",
        "https://i.pinimg.com:8443/a.jpg",
        "https://i.pinimg.com:99999/a.jpg",
        "https://evil.test%2f.pinimg.com/a.jpg",
        "https://evil.test\\.pinimg.com/a.jpg",
        "https://i.pinimg.com/a.jpg\r\nX-Evil: 1",
        "https://[i.pinimg.com/a.jpg",
        "file:///etc/passwd",
        "",
        None,
    ],
)
def test_other_urls_are_refused_before_any_fetch(tmp_path, web, bad):
    web.add(URL_B)
    out = tmp_path / "out"
    assert _error([URL_B, bad], out) == BAD_INPUT
    assert web.calls == []
    assert not out.exists()


def test_empty_list_is_bad_input(tmp_path):
    assert _error([], tmp_path) == BAD_INPUT


@pytest.mark.parametrize(
    "location", ["https://evil.test/a.jpg", "http://i.pinimg.com/a.jpg", URL_B]
)
def test_redirects_are_not_followed(tmp_path, web, location):
    web.add(URL_A, status=302, Location=location)
    web.add(location)
    assert _error([URL_A], tmp_path) == UPSTREAM_BROKEN
    assert web.calls == [URL_A]


def test_malformed_responses_do_not_end_the_batch(tmp_path, web):
    # urllib raises plain ValueErrors for these, not OSErrors.
    web.add(URL_A, status=302, Location="https://[bad")
    bad_host = "https://a..pinimg.com/736x/a.jpg"
    web.pages[bad_host] = UnicodeError("label empty or too long")
    web.add(URL_B)
    (entry,) = pd.download_images([URL_A, bad_host, URL_B], dest=tmp_path, timeout=5)
    assert entry["url"] == URL_B


def test_bad_images_are_skipped_and_good_ones_kept(tmp_path, web, monkeypatch):
    monkeypatch.setattr(pd, "_MAX_IMAGE_BYTES", 10)
    names = ["html", "header", "body", "short", "empty", "missing", "limit"]
    urls = {name: f"https://i.pinimg.com/736x/{name}.jpg" for name in names}
    web.add(urls["html"], b"<html>", "text/html")
    web.add(urls["header"], b"x", Content_Length="11")
    web.add(urls["body"], b"x" * 11)
    web.add(urls["short"], b"xx", Content_Length="5")
    web.add(urls["empty"], b"")
    web.add(urls["limit"], b"x" * 10)
    out = tmp_path / "out"

    result = pd.download_images(list(urls.values()), dest=out, timeout=5)

    assert [entry["url"] for entry in result] == [urls["limit"]]
    assert [p.name for p in out.iterdir()] == ["07-limit.jpg"]


def test_rate_limit_ends_the_batch(tmp_path, web):
    limited = "https://i.pinimg.com/736x/limited.jpg"
    web.add(URL_B)
    web.add(limited, status=429)
    web.add(URL_A_736)

    result = pd.download_images([URL_B, limited, URL_A_736], dest=tmp_path / "out", timeout=5)

    assert [entry["url"] for entry in result] == [URL_B]
    assert web.calls == [URL_B, limited]


def test_rate_limit_before_anything_was_saved(tmp_path, web):
    limited = "https://i.pinimg.com/736x/limited.jpg"
    web.add(limited, status=429)
    web.add(URL_B)

    assert _error([limited, URL_B], tmp_path / "out") == RATE_LIMITED
    assert web.calls == [limited]


@pytest.mark.parametrize("status", [403, 404])
def test_missing_original_falls_back_to_736x(tmp_path, web, status):
    web.add(URL_A, status=status)
    web.add(URL_A_736, b"small")
    (entry,) = pd.download_images([URL_A], dest=tmp_path, timeout=5)
    assert entry["url"] == URL_A_736
    assert entry["path"].endswith(f"01-{SIG_A}.jpg")
    assert web.calls == [URL_A, URL_A_736]


def test_no_fallback_for_other_errors_or_sizes(tmp_path, web):
    web.add(URL_A, status=500)
    assert _error([URL_A, URL_B], tmp_path) == UPSTREAM_BROKEN
    assert web.calls == [URL_A, URL_B]


@pytest.mark.parametrize(
    ("statuses", "code"),
    [
        ((404, 404), NOT_FOUND),
        ((404, 429), RATE_LIMITED),
        ((404, 500), UPSTREAM_BROKEN),
        ((403, 403), UPSTREAM_BROKEN),
    ],
)
def test_error_code_when_every_image_fails(tmp_path, web, statuses, code):
    urls = [f"https://i.pinimg.com/736x/{n}.jpg" for n in range(len(statuses))]
    for url, status in zip(urls, statuses):
        web.add(url, status=status)
    assert _error(urls, tmp_path) == code


def test_network_error_is_upstream_broken(tmp_path, web):
    web.pages[URL_B] = urllib.error.URLError(ConnectionRefusedError())
    assert _error([URL_B], tmp_path) == UPSTREAM_BROKEN


@pytest.mark.parametrize(
    ("prefix", "path", "content_type", "expected"),
    [
        ("../../etc", "736x/abc.jpg", "image/jpeg", "etc-01-abc.jpg"),
        ("CON", "736x/NUL.jpg", "image/jpeg", "CON-01-NUL.jpg"),
        ("", "736x/CON.jpg", "image/jpeg", "01-CON.jpg"),
        ("--rf", "736x/a.jpg", "image/jpeg", "rf-01-a.jpg"),
        ("猫", "736x/a.jpg", "image/jpeg", "01-a.jpg"),
        ("a. ", "736x/b..%20.jpg", "image/jpeg", "a-01-b.jpg"),
        ("", "736x/..%2f..%5cevil.jpg", "image/jpeg", "01-evil.jpg"),
        ("p" * 99, f"736x/{'s' * 300}.jpg", "image/jpeg", f"{'p' * 40}-01-{'s' * 64}.jpg"),
        ("", "736x/a.jpg", "image/webp", "01-a.webp"),
        ("", "736x/a.PNG", "image/x-new", "01-a.png"),
        ("", "736x/a.exe", "image/x-new", "01-a.bin"),
    ],
)
def test_filenames(tmp_path, web, prefix, path, content_type, expected):
    url = f"https://i.pinimg.com/{path}"
    web.add(url, content_type=content_type)
    out = tmp_path / "out"
    (entry,) = pd.download_images([url], dest=out, prefix=prefix, timeout=5)
    assert entry["path"] == str(out.resolve() / expected)
    assert [p.name for p in out.iterdir()] == [expected]


def test_unusable_stem_becomes_a_hash():
    name = pd._filename("", 1, "https://i.pinimg.com/736x/%E7%8C%AB.jpg", "image/jpeg")
    assert pd.re.fullmatch(r"01-[0-9a-f]{16}\.jpg", name)


def test_failed_write_leaves_the_old_file_and_no_temp(tmp_path, web, monkeypatch):
    out = tmp_path / "out"
    out.mkdir()
    old = out / f"01-{SIG_B}.jpg"
    old.write_bytes(b"old")
    web.add(URL_B, b"new")

    def fail_replace(*_args):
        raise OSError("simulated replace failure")

    monkeypatch.setattr(pd.os, "replace", fail_replace)
    assert _error([URL_B], out) == BAD_INPUT
    assert list(out.iterdir()) == [old]
    assert old.read_bytes() == b"old"


@pytest.mark.parametrize("below", [False, True])
def test_folder_that_is_a_file_is_refused(tmp_path, web, below):
    file = tmp_path / "file"
    file.write_text("x")
    assert _error([URL_B], file / "sub" if below else file) == BAD_INPUT
    assert web.calls == []


@pytest.mark.parametrize("below", [False, True])
def test_chosen_folder_may_be_reached_through_a_symlink(tmp_path, web, below):
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    _symlink(link, real)
    web.add(URL_B)

    (entry,) = pd.download_images([URL_B], dest=link / "sub" if below else link, timeout=5)

    folder = real.resolve() / "sub" if below else real.resolve()
    assert entry["path"] == str(folder / f"01-{SIG_B}.jpg")
    assert (folder / f"01-{SIG_B}.jpg").read_bytes() == b"img"


def test_symlink_loop_is_refused(tmp_path, web):
    _symlink(tmp_path / "loop", tmp_path / "loop")
    assert _error([URL_B], tmp_path / "loop") == BAD_INPUT
    assert web.calls == []


def test_folder_name_with_nul_is_refused(tmp_path, web):
    assert _error([URL_B], tmp_path / "a\0b") == BAD_INPUT
    assert web.calls == []


@pytest.mark.parametrize("linked", [".agent-reach", ".agent-reach/downloads/pinterest"])
def test_default_folder_refuses_a_symlink(tmp_path, isolated_home, web, linked):
    real = tmp_path / "real"
    real.mkdir()
    link = isolated_home / linked
    link.parent.mkdir(parents=True, exist_ok=True)
    _symlink(link, real)
    assert _error([URL_B], None) == BAD_INPUT
    assert web.calls == []
    assert list(real.iterdir()) == []


def test_folder_swapped_for_a_symlink_is_refused(tmp_path, monkeypatch):
    out, elsewhere = tmp_path / "out", tmp_path / "elsewhere"
    elsewhere.mkdir()
    _symlink(tmp_path / "probe", elsewhere)

    def fetch(_url, _timeout):
        out.rmdir()
        _symlink(out, elsewhere)
        return "image/jpeg", b"x"

    monkeypatch.setattr(pd, "_fetch", fetch)
    assert _error([URL_B], out) == BAD_INPUT
    assert list(elsewhere.iterdir()) == []


def test_existing_file_symlink_is_replaced_not_followed(tmp_path, web):
    victim = tmp_path / "victim"
    victim.write_bytes(b"keep")
    out = tmp_path / "out"
    out.mkdir()
    _symlink(out / f"01-{SIG_B}.jpg", victim)
    web.add(URL_B, b"new")
    (entry,) = pd.download_images([URL_B], dest=out, timeout=5)
    assert victim.read_bytes() == b"keep"
    assert not os.path.islink(entry["path"])


def test_write_failure_returns_the_files_already_saved(tmp_path, web, monkeypatch):
    urls = [f"https://i.pinimg.com/736x/{n}.jpg" for n in range(3)]
    for url in urls:
        web.add(url)
    real_replace = os.replace

    def replace(src, dst):
        if os.path.basename(dst) == "02-1.jpg":
            raise OSError("simulated full disk")
        real_replace(src, dst)

    monkeypatch.setattr(pd.os, "replace", replace)
    out = tmp_path / "out"

    result = pd.download_images(urls, dest=out, timeout=5)

    assert [entry["url"] for entry in result] == urls[:1]
    assert [p.name for p in out.iterdir()] == ["01-0.jpg"]
    assert web.calls == urls[:2]


def test_exhausted_budget_keeps_what_was_saved(tmp_path, monkeypatch):
    now = [100.0]
    budgets = []

    def fetch(url, timeout):
        budgets.append(timeout)
        now[0] += 6
        return "image/jpeg", b"x"

    monkeypatch.setattr(pd.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(pd, "_fetch", fetch)
    urls = [f"https://i.pinimg.com/736x/{n}.jpg" for n in range(4)]

    result = pd.download_images(urls, dest=tmp_path, timeout=10)

    assert [entry["url"] for entry in result] == urls[:2]
    assert budgets == [10, 4]


def test_budget_exhausted_with_nothing_saved_is_timeout(tmp_path, web):
    assert _error([URL_B], tmp_path, timeout=0) == TIMEOUT
    assert web.calls == []


def test_socket_timeout_is_timeout(tmp_path, web):
    web.pages[URL_B] = urllib.error.URLError(TimeoutError())
    assert _error([URL_B], tmp_path) == TIMEOUT


def test_slow_trickle_stops_at_the_deadline(tmp_path, web):
    class Trickle(io.BytesIO):
        def read1(self, size=-1):
            time.sleep(0.02)
            return b"x"

    web.add(URL_B, Trickle())
    assert _error([URL_B], tmp_path, timeout=0.1) == TIMEOUT
