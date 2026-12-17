import httpx
import pytest

from surge.sources import RetryTransport


class Flaky(httpx.BaseTransport):
    """Fails with the given outcomes in turn, then answers 200."""

    def __init__(self, outcomes):
        self.outcomes, self.calls = list(outcomes), 0

    def handle_request(self, request):
        self.calls += 1
        if self.outcomes:
            o = self.outcomes.pop(0)
            if isinstance(o, Exception):
                raise o
            return httpx.Response(o)
        return httpx.Response(200, text="ok")


def _client(inner, waits=(0, 0, 0, 0)):
    slept = []
    return httpx.Client(transport=RetryTransport(inner, waits=waits, sleep=slept.append)), slept


def test_retries_reset_connection_then_succeeds():
    inner = Flaky([httpx.ReadError("Connection reset by peer"), 503])
    c, slept = _client(inner, waits=(2, 5, 15, 30))
    assert c.get("https://example.test/x").text == "ok"
    assert inner.calls == 3 and slept == [2, 5]


def test_404_is_an_answer_not_retried():
    inner = Flaky([404])
    c, slept = _client(inner)
    assert c.get("https://example.test/x").status_code == 404
    assert inner.calls == 1 and slept == []


def test_gives_up_after_last_retry():
    inner = Flaky([httpx.ReadError("reset")] * 10)
    c, _ = _client(inner)
    with pytest.raises(httpx.ReadError):
        c.get("https://example.test/x")
    assert inner.calls == 5


def test_persistent_server_error_returned_after_retries():
    inner = Flaky([502] * 10)
    c, _ = _client(inner)
    assert c.get("https://example.test/x").status_code == 502
    assert inner.calls == 5
