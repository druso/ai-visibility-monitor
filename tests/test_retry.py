"""The paid APIs' retry policy (connectors/retry.py), with a fake session: no network. Run with:
DATABASE_URL= .venv/bin/pytest"""
import pytest
import requests

from connectors import retry


def response(status):
    r = requests.Response()
    r.status_code = status
    r._content = b"{}"
    return r


class Session:
    """Raises or returns each of `script` in turn."""
    def __init__(self, *script):
        self.script, self.calls = list(script), 0

    def request(self, method, url, timeout, **kw):
        self.calls += 1
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr(retry.time, "sleep", lambda s: None)


def test_get_retries_network_errors():
    s = Session(requests.ConnectionError("reset"), requests.ReadTimeout("slow"), response(200))
    assert retry.request(s, "GET", "u").status_code == 200 and s.calls == 3


def test_get_raises_the_last_network_error():
    s = Session(*[requests.ConnectionError("down")] * 2)
    with pytest.raises(requests.ConnectionError):
        retry.request(s, "GET", "u", retries=1)


def test_post_is_not_resent_after_it_may_have_arrived():
    with pytest.raises(requests.ReadTimeout):
        retry.request(Session(requests.ReadTimeout("slow"), response(200)), "POST", "u")
    s = Session(requests.ConnectTimeout("never connected"), response(200))
    assert retry.request(s, "POST", "u").status_code == 200 and s.calls == 2


def test_rejected_key_and_transient():
    with pytest.raises(retry.KeyRejected) as e:
        retry.request(Session(response(401)), "GET", "u")
    assert not retry.transient(e.value)
    assert retry.transient(requests.ConnectionError()) and retry.transient(requests.Timeout())
    assert retry.transient(requests.HTTPError(response=response(503)))
    assert not retry.transient(requests.HTTPError(response=response(404)))
    assert not retry.transient(RuntimeError("job faulted"))
