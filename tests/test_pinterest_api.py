# -*- coding: utf-8 -*-
"""Tests for the anonymous Pinterest resource client. All fixtures are synthetic."""

import io
import json
import socket
import urllib.error
import urllib.request
from email.message import Message
from urllib.parse import parse_qs, urlsplit

import pytest

from agent_reach.backends import pinterest_api as api
from agent_reach.channels import _pinterest_parse as parse
from agent_reach.runtime import state
from agent_reach.runtime.result import ReachError


def _body(data=None, *, bookmark=None, status="success", error=None):
    response = {"status": status, "code": 0, "data": data, "bookmark": bookmark, "error": error}
    return json.dumps({"resource_response": response}).encode()


def _error_body(code, message):
    return _body(status="failure", error={"code": code, "message": message})


def _headers(**values):
    message = Message()
    for name, value in values.items():
        message[name.replace("_", "-")] = value
    return message


@pytest.fixture(autouse=True)
def sleeps(monkeypatch):
    """Never really sleep; a sleep only moves the wall clock that pacing reads."""
    slept = []
    now = [1_800_000_000.0]

    def sleep(seconds):
        slept.append(seconds)
        now[0] += seconds

    monkeypatch.setattr(api, "_last_start", 0.0)
    monkeypatch.setattr(api.time, "time", lambda: now[0])
    monkeypatch.setattr(api.time, "sleep", sleep)
    return slept


@pytest.fixture
def http(monkeypatch):
    """Queue of (status, body[, headers]) answers or exceptions; records every request."""

    class Http:
        def __init__(self):
            self.answers = []
            self.calls = []

        def __call__(self, url, headers, timeout):
            self.calls.append((url, headers, timeout))
            answer = self.answers.pop(0)
            if isinstance(answer, BaseException):
                raise answer
            status, body, *headers = answer
            return status, headers[0] if headers else _headers(), body

        def options(self, index):
            query = parse_qs(urlsplit(self.calls[index][0]).query)
            return json.loads(query["data"][0])["options"]

    fake = Http()
    monkeypatch.setattr(api, "_http_get", fake)
    return fake


def _get(resource="PinResource", options=None, source_url="/pin/1/", timeout=5):
    return api.resource_get(resource, options or {}, source_url, timeout=timeout)


# --- request shape ---


@pytest.mark.parametrize(
    "resource, handler",
    [
        ("BaseSearchResource", "www/search/[scope].js"),
        ("PinResource", "www/pin/[id].js"),
        ("RelatedPinFeedResource", "www/pin/[id].js"),
        ("BoardResource", "www/[username]/[slug].js"),
        ("BoardFeedResource", "www/[username]/[slug].js"),
        ("UserResource", "www/[username].js"),
        ("UserPinsResource", "www/[username].js"),
        ("BoardsResource", "www/[username].js"),
        ("SomethingElseResource", "www/index.js"),
    ],
)
def test_request_headers_and_path(http, resource, handler):
    http.answers = [(200, _body({}))]
    _get(resource)
    url, headers, timeout = http.calls[0]
    assert url.startswith(f"https://www.pinterest.com/resource/{resource}/get/?")
    assert headers == {
        "User-Agent": "agent-reach/1.0",
        "Accept": "application/json",
        "X-Requested-With": "XMLHttpRequest",
        "X-Pinterest-PWS-Handler": handler,
    }
    assert timeout == pytest.approx(5, abs=1)


def test_query_text_cannot_alter_the_url(http):
    http.answers = [(200, _body([]))]
    query = 'café 猫 & x=1&data={}#frag/../"?'
    source = f"/search/pins/?q={query}&rs=typed"
    _get("BaseSearchResource", {"query": query}, source)
    url = http.calls[0][0]
    assert url.isascii() and " " not in url
    parsed = urlsplit(url)
    assert (parsed.netloc, parsed.path, parsed.fragment) == (
        "www.pinterest.com",
        "/resource/BaseSearchResource/get/",
        "",
    )
    params = parse_qs(parsed.query, strict_parsing=True)
    assert params["source_url"] == [source]
    assert len(params["data"]) == 1 and set(params) == {"source_url", "data"}
    assert json.loads(params["data"][0]) == {"options": {"query": query}, "context": {}}
    assert '": ' not in params["data"][0]


@pytest.mark.parametrize(
    "name", ["", "Pin", "../PinResource", "PinResource/", "Pin1Resource", "PinResource\n", "a?PinResource"]
)
def test_invalid_resource_name_is_rejected_before_any_request(http, name):
    with pytest.raises(ReachError) as err:
        _get(name)
    assert err.value.code == "BAD_INPUT"
    assert http.calls == []


def test_malformed_text_is_bad_input_not_an_outage(http):
    with pytest.raises(ReachError) as err:
        _get("BaseSearchResource", {"query": "\ud800"}, "/search/pins/?q=\ud800")
    assert err.value.code == "BAD_INPUT"
    assert http.calls == []


# --- responses ---


def test_success_returns_resource_response(http):
    http.answers = [(200, _body({"id": "1"}, bookmark="b"))]
    response = _get()
    assert response["data"] == {"id": "1"}
    assert response["bookmark"] == "b"


@pytest.mark.parametrize(
    "status, body, code, text",
    [
        (404, _error_body(50, "Pin not found."), "NOT_FOUND", "Pin not found."),
        (404, b"<html>", "NOT_FOUND", "found nothing"),
        (200, _error_body(30, "User not found."), "NOT_FOUND", "User not found."),
        (200, _error_body(40, "Board not found."), "NOT_FOUND", "Board not found."),
        (400, _error_body("6432", "Invalid pin."), "NOT_FOUND", "Invalid pin."),
        (412, _error_body(20, "Login required."), "NEED_LOGIN", "Login required."),
        (401, b"", "NEED_LOGIN", "login"),
        (403, _error_body(20, "Login required."), "NEED_LOGIN", "Login required."),
        (429, b"slow down", "RATE_LIMITED", "429"),
        (403, b"Invalid Resource Request", "UPSTREAM_BROKEN", "HTTP 403"),
        (500, _error_body(None, None), "UPSTREAM_BROKEN", "HTTP 500"),
        (200, b"<html>hello</html>", "UPSTREAM_BROKEN", "unexpected"),
        (200, b"\xff\xfe", "UPSTREAM_BROKEN", "unexpected"),
        (200, b"[]", "UPSTREAM_BROKEN", "unexpected"),
        (200, b"{}", "UPSTREAM_BROKEN", "unexpected"),
        (200, _error_body(float("inf"), "Odd code"), "UPSTREAM_BROKEN", "Odd code"),
        (200, _error_body(99, "Something odd"), "UPSTREAM_BROKEN", "Something odd"),
        (200, _body(status="failure", error="text"), "UPSTREAM_BROKEN", "no reason"),
    ],
)
def test_error_mapping(http, status, body, code, text):
    http.answers = [(status, body)]
    with pytest.raises(ReachError) as err:
        _get(options={"query": "private words"})
    assert err.value.code == code
    assert text in err.value.message
    assert "private" not in err.value.message


def test_login_hint_forbids_logging_in_for_the_user(http):
    http.answers = [(412, _error_body(20, "Login required."))]
    with pytest.raises(ReachError) as err:
        _get()
    assert "never log in" in err.value.hint


def test_upstream_message_is_bounded(http):
    http.answers = [(404, _error_body(50, "x" * 5000))]
    with pytest.raises(ReachError) as err:
        _get()
    assert len(err.value.message) == 200


@pytest.mark.parametrize(
    "exc, code",
    [
        (TimeoutError(), "TIMEOUT"),
        (socket.timeout(), "TIMEOUT"),
        (urllib.error.URLError(TimeoutError()), "TIMEOUT"),
        (urllib.error.URLError("no route"), "UPSTREAM_BROKEN"),
    ],
)
def test_transport_errors(http, exc, code):
    http.answers = [exc]
    with pytest.raises(ReachError) as err:
        _get()
    assert err.value.code == code


# --- the urllib layer ---


class _Response(io.BytesIO):
    status = 200
    headers = Message()


@pytest.mark.parametrize("value, seconds", [
    ("120", 120),
    ("Fri, 15 Jan 2027 08:01:30 GMT", 90),
    ("999999999", 86400),
])
def test_retry_after_is_passed_on(http, value, seconds):
    http.answers = [(429, b"", _headers(Retry_After=value))]
    with pytest.raises(ReachError) as err:
        _get()
    assert err.value.code == "RATE_LIMITED"
    assert f"asked to wait {seconds} seconds" in err.value.hint
    assert "do not switch backends" in err.value.hint


@pytest.mark.parametrize(
    "value", ["", "0", "-5", "soon", "\u00b2", "9" * 5000, "Fri, 15 Jan 2027 07:00:00 GMT"]
)
def test_unusable_retry_after_keeps_the_default_hint(http, value):
    http.answers = [(429, b"", _headers(Retry_After=value))]
    with pytest.raises(ReachError) as err:
        _get()
    assert (err.value.code, err.value.hint) == ("RATE_LIMITED", None)


@pytest.mark.parametrize("status, code", [(429, "RATE_LIMITED"), (404, "NOT_FOUND")])
def test_status_survives_an_unreadable_error_body(monkeypatch, status, code):
    class Broken(io.BytesIO):
        def read1(self, size=-1):
            raise ConnectionResetError

    def refuse(request, timeout):
        raise urllib.error.HTTPError(request.full_url, status, "x", _headers(Retry_After="7"), Broken())

    monkeypatch.setattr(api, "_open", refuse)
    with pytest.raises(ReachError) as err:
        _get()
    assert err.value.code == code


def test_oversize_body_is_refused_without_reading_it_all(monkeypatch):
    monkeypatch.setattr(api, "_MAX_RESPONSE_BYTES", 100)
    resp = _Response(b"x" * 1000)
    read = []
    original = resp.read1
    resp.read1 = lambda n: read.append(n) or original(n)
    monkeypatch.setattr(api, "_open", lambda request, timeout: resp)
    with pytest.raises(ReachError) as err:
        _get()
    assert err.value.code == "UPSTREAM_BROKEN"
    assert "safety limit" in err.value.message
    assert sum(read) == 101


def test_http_error_bodies_are_read(monkeypatch):
    def refuse(request, timeout):
        raise urllib.error.HTTPError(
            request.full_url, 404, "Not Found", Message(), io.BytesIO(_error_body(50, "Pin not found."))
        )

    monkeypatch.setattr(api, "_open", refuse)
    with pytest.raises(ReachError) as err:
        _get()
    assert (err.value.code, err.value.message) == ("NOT_FOUND", "Pin not found.")


def test_slow_body_times_out(monkeypatch):
    monkeypatch.setattr(api, "_pace", lambda remaining: None)
    clock = iter(range(0, 1000, 3))
    monkeypatch.setattr(api.time, "monotonic", lambda: next(clock))
    resp = _Response()
    resp.read1 = lambda n: b"x"
    monkeypatch.setattr(api, "_open", lambda request, timeout: resp)
    with pytest.raises(ReachError) as err:
        _get(timeout=20)
    assert err.value.code == "TIMEOUT"
    assert "upstream" in err.value.message


# --- pacing ---


def _recorded():
    return state.load().get("request_starts", {}).get("pinterest-web")


def test_first_request_does_not_wait_and_is_recorded(http, sleeps):
    http.answers = [(200, _body({}))]
    _get()
    assert sleeps == []
    assert _recorded() == api.time.time()


def test_gap_is_kept_across_processes(http, sleeps, monkeypatch):
    http.answers = [(200, _body({})), (200, _body({}))]
    _get()
    monkeypatch.setattr(api, "_last_start", 0.0)  # a new process knows only the shared state
    _get()
    assert sleeps == [api._MIN_GAP]


@pytest.mark.parametrize("last, waits", [(-0.25, [0.75]), (-60, []), (3600, [1.0])])
def test_wait_is_at_most_one_gap(http, sleeps, last, waits):
    start = api.time.time() + last
    state.mutate(lambda saved: saved.update(request_starts={"pinterest-web": start}))
    http.answers = [(200, _body({}))]
    _get()
    assert sleeps == pytest.approx(waits)


def _raise_oserror(*args, **kwargs):
    raise OSError("broken")


@pytest.mark.parametrize("broken", ["wait_lock", "load", "mutate", "shape"])
def test_broken_shared_state_falls_back_to_the_process_gap(http, sleeps, monkeypatch, broken):
    if broken == "wait_lock":
        monkeypatch.setattr(api, "wait_lock", _raise_oserror)
    elif broken == "shape":
        state.mutate(lambda saved: saved.update(request_starts=["junk"]))
    else:
        monkeypatch.setattr(api.state, broken, _raise_oserror)
    http.answers = [(200, _body({})), (200, _body({}))]
    _get()
    _get()
    assert sleeps == [api._MIN_GAP]
    assert len(http.calls) == 2


def test_no_request_when_the_gap_does_not_fit(http, sleeps):
    http.answers = [(200, _body({}))]
    _get()
    with pytest.raises(ReachError) as err:
        _get(timeout=0.5)
    assert err.value.code == "TIMEOUT"
    assert sleeps == []
    assert len(http.calls) == 1


@pytest.mark.parametrize("timeout", [0, -1])
def test_exhausted_budget_is_a_timeout(http, timeout):
    with pytest.raises(ReachError) as err:
        _get(timeout=timeout)
    assert err.value.code == "TIMEOUT"
    assert http.calls == []


# --- paged ---


def _page(*ids, bookmark=None):
    return 200, _body([{"id": i, "type": "pin"} for i in ids], bookmark=bookmark)


def _paged(options=None, limit=10, timeout=30, **kwargs):
    return api.paged(
        "UserPinsResource", options or {}, "/sample/", limit=limit, timeout=timeout, **kwargs
    )


def _ids(entries):
    return [entry["id"] for entry in entries]


def test_paged_accepts_list_and_results_dict(http):
    http.answers = [
        (200, _body([{"id": 1}, "junk", None], bookmark="b1")),
        (200, _body({"results": [{"id": 2}]})),
    ]
    assert _ids(_paged()) == [1, 2]


@pytest.mark.parametrize("data", [None, "text", {}, {"results": None}, []])
def test_paged_stops_on_a_page_without_entries(http, data):
    http.answers = [(200, _body(data, bookmark="more"))]
    assert _paged() == []
    assert len(http.calls) == 1


def test_paged_passes_bookmarks_and_does_not_mutate_options(http):
    options = {"username": "sample", "page_size": 2}
    http.answers = [_page(1, bookmark="b1"), _page(2, bookmark="b2"), _page(3)]
    assert _ids(_paged(options)) == [1, 2, 3]
    assert options == {"username": "sample", "page_size": 2}
    assert [http.options(i).get("bookmarks") for i in range(3)] == [None, ["b1"], ["b2"]]
    assert all(http.options(i)["page_size"] == 2 for i in range(3))


def test_paged_stops_at_limit_across_pages(http):
    http.answers = [_page(1, 2, bookmark="b1"), _page(3, 4, bookmark="b2")]
    assert _ids(_paged(limit=3)) == [1, 2, 3]
    assert len(http.calls) == 2


def test_paged_without_a_positive_limit_makes_no_request(http):
    assert _paged(limit=0) == []
    assert http.calls == []


def test_paged_keep_filter_continues_past_fully_filtered_pages(http):
    http.answers = [
        (200, _body([{"id": 1, "type": "story"}], bookmark="b1")),
        (200, _body([{"id": 2, "type": "story"}, {"id": 3, "type": "pin"}])),
    ]
    assert _ids(_paged(keep=lambda entry: entry["type"] == "pin")) == [3]


@pytest.mark.parametrize("bookmark", ["-end-", "-end-|abc", "", None, ["b"]])
def test_paged_end_of_feed(http, bookmark):
    http.answers = [_page(1, bookmark=bookmark)]
    assert _ids(_paged()) == [1]


def test_paged_stops_on_repeated_bookmark(http):
    http.answers = [_page(1, bookmark="a"), _page(2, bookmark="b"), _page(3, bookmark="a")]
    assert _ids(_paged()) == [1, 2, 3]


def test_paged_max_pages(http):
    http.answers = [_page(i, bookmark=f"b{i}") for i in range(20)]
    assert len(_paged(limit=100)) == 8
    assert len(_paged(limit=100, max_pages=2)) == 2


def test_paged_first_page_failure_raises(http):
    http.answers = [(429, b"")]
    with pytest.raises(ReachError) as err:
        _paged()
    assert err.value.code == "RATE_LIMITED"


def test_paged_later_failure_returns_partial(http):
    http.answers = [_page(1, bookmark="b1"), (500, b"")]
    assert _ids(_paged()) == [1]


def test_paged_later_failure_raises_when_nothing_was_kept(http):
    http.answers = [(200, _body([{"id": 1, "type": "story"}], bookmark="b1")), (429, b"")]
    with pytest.raises(ReachError) as err:
        _paged(keep=lambda entry: entry["type"] == "pin")
    assert err.value.code == "RATE_LIMITED"


def test_paged_spaces_its_pages(http, sleeps):
    http.answers = [_page(1, bookmark="b1"), _page(2, bookmark="b2"), _page(3)]
    assert _ids(_paged()) == [1, 2, 3]
    assert sleeps == [api._MIN_GAP] * 2


def test_paged_stops_when_the_gap_does_not_fit(http, sleeps, monkeypatch):
    monkeypatch.setattr(api, "_MIN_GAP", 60.0)
    http.answers = [_page(1, bookmark="b1")]
    assert _ids(_paged(timeout=30)) == [1]
    assert sleeps == []


def test_paged_shares_one_deadline(monkeypatch):
    monkeypatch.setattr(api, "_pace", lambda remaining: None)
    now = [100.0]
    timeouts = []

    def slow(url, headers, timeout):
        timeouts.append(timeout)
        now[0] += 4
        status, body = _page(len(timeouts), bookmark=f"b{len(timeouts)}")
        return status, _headers(), body

    monkeypatch.setattr(api.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(api, "_http_get", slow)
    assert _ids(_paged(timeout=10)) == [1, 2, 3]
    assert timeouts == [10, 6, 2]


# --- short links ---

_SHORT = "https://pin.it/abc123"
_REDIRECTOR = "https://api.pinterest.com/url_shortener/abc123/redirect/"


@pytest.fixture
def hops(monkeypatch):
    """Map of URL to (status, Location); records the URLs requested."""

    class Hops(dict):
        """Redirect table with a request log."""

    table = Hops()
    table.requested = []

    def fake(url, headers, timeout):
        table.requested.append(url)
        status, location = table[url]
        return status, _headers(Location=location) if location else _headers(), b""

    monkeypatch.setattr(api, "_http_get", fake)
    return table


def _resolve(url=_SHORT):
    return api.resolve_short_link(url, timeout=5)


def _resolve_error(url=_SHORT):
    with pytest.raises(ReachError) as err:
        _resolve(url)
    return err.value.code


def test_short_link_resolves_over_two_hops(hops):
    hops[_SHORT] = (308, _REDIRECTOR)
    hops[_REDIRECTOR] = (302, "https://www.pinterest.com/pin/1234567890/sent/?invite_code=zz&sfo=1")
    assert _resolve() == "https://www.pinterest.com/pin/1234567890/sent/"
    assert hops.requested == [_SHORT, _REDIRECTOR]


def test_short_link_accepts_regional_host_and_relative_hop(hops):
    hops[_SHORT] = (301, "/other")
    hops["https://pin.it/other"] = (301, "https://www.pinterest.co.uk/pin/42/")
    assert _resolve() == "https://www.pinterest.co.uk/pin/42/"


def test_short_link_accepts_a_location_with_raw_utf8_bytes(hops):
    raw = "/sample/caf\u00e9/".encode().decode("latin-1")
    hops[_SHORT] = (302, "https://www.pinterest.com" + raw)
    assert _resolve() == "https://www.pinterest.com/sample/caf%C3%A9/"


def test_short_link_domains_match_the_parser():
    assert {api._SHORT_HOST, *api._PINTEREST_DOMAINS} == set(parse.DOMAINS)


@pytest.mark.parametrize(
    "location",
    [
        "https://example.com/pin/1/",
        "https://pinterest.com.example.com/pin/1/",
        "https://notpinterest.com/pin/1/",
        "https://pinterest.com@example.com/pin/1/",
        "https://www.pinterest.com:8443/pin/1/",
        "http://www.pinterest.com/pin/1/",
        "http://127.0.0.1/",
        "file:///etc/passwd",
        "https://[bad/",
    ],
)
def test_short_link_refuses_unsafe_hops(hops, location):
    hops[_SHORT] = (302, location)
    assert _resolve_error() == "UPSTREAM_BROKEN"
    assert hops.requested == [_SHORT]


def test_short_link_too_many_hops(hops):
    hops[_SHORT] = (302, _SHORT)
    assert _resolve_error() == "UPSTREAM_BROKEN"
    assert len(hops.requested) == 5


@pytest.mark.parametrize(
    "status, location, code",
    [
        (404, None, "NOT_FOUND"),
        (302, "https://www.pinterest.com/", "NOT_FOUND"),  # what unknown codes really get
        (429, None, "RATE_LIMITED"),
        (200, None, "UPSTREAM_BROKEN"),
        (302, None, "UPSTREAM_BROKEN"),
    ],
)
def test_short_link_dead_ends(hops, status, location, code):
    hops[_SHORT] = (status, location)
    assert _resolve_error() == code


@pytest.mark.parametrize(
    "url",
    [
        "",
        "pin.it/abc",
        "http://pin.it/abc",
        "https://pin.it/",
        "https://pin.it/a b",
        "https://pin.it/abc\n",
        "https://pin.it/caf\u00e9",
        "https://pin.it.example.com/abc",
        "https://www.pinterest.com/pin/1/",
    ],
)
def test_short_link_rejects_other_input(hops, url):
    assert _resolve_error(url) == "BAD_INPUT"
    assert hops.requested == []


def test_short_link_timeout(monkeypatch):
    def fail(url, headers, timeout):
        raise TimeoutError

    monkeypatch.setattr(api, "_http_get", fail)
    assert _resolve_error() == "TIMEOUT"


def test_redirects_are_surfaced_not_followed(monkeypatch):
    """Drive the real opener with a fake HTTPS transport."""
    opened = []

    def https_open(self, request):
        opened.append(request.full_url)
        headers = Message()
        headers["Location"] = "https://example.com/"
        resp = urllib.request.addinfourl(io.BytesIO(), headers, request.full_url, 302)
        resp.msg = "Found"
        return resp

    monkeypatch.setattr(urllib.request.HTTPSHandler, "https_open", https_open)
    status, headers, _ = api._http_get(_SHORT, {}, 5)
    assert (status, headers["Location"]) == (302, "https://example.com/")
    with pytest.raises(ReachError) as err:
        _get()
    assert err.value.code == "UPSTREAM_BROKEN"
    assert len(opened) == 2 and "example.com" not in "".join(opened)
