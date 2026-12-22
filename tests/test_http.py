import pytest
import requests

from scraper.http import HttpClient, HttpError, USER_AGENT


class FakeResp:
    def __init__(self, status, payload=None):
        self.status_code = status
        self._payload = payload
        self.headers = {}
        self.url = "http://x"

    def json(self):
        return self._payload


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.headers = {}
        self.calls = []

    def request(self, method, url, **kw):
        self.calls.append((method, url, kw))
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


class Clock:
    def __init__(self):
        self.t = 0.0
        self.sleeps = []

    def now(self):
        return self.t

    def sleep(self, s):
        self.sleeps.append(s)
        self.t += s


def make(responses):
    clock = Clock()
    sess = FakeSession(responses)
    return HttpClient(session=sess, sleep=clock.sleep, clock=clock.now), sess, clock


def test_user_agent_and_timeout():
    c, sess, _ = make([FakeResp(200, {"a": 1})])
    assert c.get_json("https://h/x") == {"a": 1}
    assert sess.headers["User-Agent"] == USER_AGENT
    assert sess.calls[0][2]["timeout"] == 30


def test_rate_limit_per_host():
    c, _, clock = make([FakeResp(200)] * 3)
    c.get("https://a/1")
    c.get("https://a/2")
    c.get("https://b/1")
    assert clock.sleeps == [0.5]  # second call to host a waits; host b does not


def test_retries_429_and_5xx_with_backoff():
    c, sess, clock = make([FakeResp(429), FakeResp(503), FakeResp(200, [])])
    assert c.get_json("https://a/x") == []
    assert len(sess.calls) == 3
    assert 2.0 in clock.sleeps and 4.0 in clock.sleeps


def test_gives_up_after_three_retries():
    c, sess, _ = make([FakeResp(500)] * 4)
    with pytest.raises(HttpError):
        c.get("https://a/x")
    assert len(sess.calls) == 4


def test_404_not_retried():
    c, sess, _ = make([FakeResp(404)])
    with pytest.raises(HttpError) as e:
        c.get("https://a/x")
    assert e.value.status == 404 and len(sess.calls) == 1


def test_connection_error_retried():
    c, sess, _ = make([requests.ConnectionError("boom"), FakeResp(200)])
    c.get("https://a/x")
    assert len(sess.calls) == 2
