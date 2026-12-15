"""Unit tests for factenv_sdk with a mocked transport (no network). Run: pytest sdk/python/tests"""
import io
import json
import tarfile

import httpx
import pytest

from factenv_sdk import (AuthenticationError, BadRequestError, FactEnv, PermissionDeniedError, RateLimitError,
                         ServerError, TransportError, pack_dir)

CATALOG = {"version": "0.3.0", "truth_as_of": "2026-12-03", "splits": {"all": ["a", "b"], "static": ["a"], "dynamic": ["b"]},
           "reward_profiles": {}, "tasks": [{"task_id": "a", "title": "A", "data_files": [{"path": "data/a.json"}]},
                                            {"task_id": "b", "title": "B", "kind": "cli", "batch": "dynamic"}]}
RESULT = {"result_id": "res_1", "task_id": "a", "status": "graded", "grade": {"reward": 0.5, "passed": False}, "facts": {}}


def make(handler, **kw):
    return FactEnv("https://svc.test", token="t" * 32, http_client=httpx.Client(base_url="https://svc.test",
                                                                                transport=httpx.MockTransport(handler)), **kw)


def test_auth_header_and_catalog():
    seen = {}

    def h(req):
        seen["auth"] = req.headers.get("authorization")
        seen["ua"] = req.headers.get("user-agent")
        return httpx.Response(200, json=CATALOG)
    env = make(h)
    assert [t.task_id for t in env.tasks()] == ["a", "b"]
    assert [t.task_id for t in env.tasks("dynamic")] == ["b"]
    assert env.tasks("dynamic")[0].kind == "cli"
    assert seen["auth"] == "Bearer " + "t" * 32 and seen["ua"].startswith("factenv-sdk/")
    with pytest.raises(ValueError):
        env.tasks("nope")


def test_errors_map_to_types():
    for code, exc in ((401, AuthenticationError), (403, PermissionDeniedError), (400, BadRequestError), (500, ServerError)):
        env = make(lambda req, c=code: httpx.Response(c, json={"detail": "x"}), max_retries=0)
        with pytest.raises(exc) as ei:
            env.result("res_1")
        assert ei.value.status == code and ei.value.detail == "x"


def test_idempotent_get_retries_on_503_then_succeeds(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda s: None)
    n = {"c": 0}

    def h(req):
        n["c"] += 1
        return httpx.Response(503) if n["c"] < 3 else httpx.Response(200, json=RESULT)
    assert make(h).result("res_1").reward == 0.5 and n["c"] == 3


def test_grade_is_not_retried_after_a_502(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda s: None)
    n = {"c": 0}

    def h(req):
        n["c"] += 1
        return httpx.Response(502)
    with pytest.raises(ServerError):
        make(h).grade(b"\x1f\x8b", task_id="a")
    assert n["c"] == 1  # grading is not idempotent: never sent twice


def test_429_is_retried_after_retry_after_even_for_grade(monkeypatch):
    slept = []
    monkeypatch.setattr("time.sleep", slept.append)
    n = {"c": 0}

    def h(req):
        n["c"] += 1
        if n["c"] < 3:
            return httpx.Response(429, headers={"retry-after": "2"}, json={"detail": "too many requests in flight"})
        return httpx.Response(200, json=RESULT)
    assert make(h).grade(b"\x1f\x8b", task_id="a").reward == 0.5
    assert n["c"] == 3  # refused before any work, so even grading is resent
    assert len(slept) == 2 and all(s >= 2 for s in slept)


def test_429_retries_until_the_calls_timeout_then_raises(monkeypatch):
    clock = {"t": 1000.0}
    monkeypatch.setattr("time.monotonic", lambda: clock["t"])
    monkeypatch.setattr("time.sleep", lambda s: clock.__setitem__("t", clock["t"] + s))
    n = {"c": 0}

    def h(req):
        n["c"] += 1
        return httpx.Response(429, headers={"retry-after": "1"}, json={"detail": "too many requests in flight"})
    with pytest.raises(RateLimitError) as ei:
        make(h, timeout=30).reset("a")
    assert ei.value.status == 429
    assert 5 <= n["c"] <= 30 and clock["t"] - 1000.0 <= 30  # kept trying for the call's timeout, no longer
    n["c"] = 0
    with pytest.raises(RateLimitError):
        make(h, max_retries=0).reset("a")
    assert n["c"] == 1  # max_retries=0: no retries at all


def test_max_inflight_caps_concurrent_requests_per_instance():
    import threading
    import time as _t
    from concurrent.futures import ThreadPoolExecutor
    lock, now, peak = threading.Lock(), {"n": 0}, {"n": 0}

    def h(req):
        with lock:
            now["n"] += 1
            peak["n"] = max(peak["n"], now["n"])
        _t.sleep(0.05)
        with lock:
            now["n"] -= 1
        return httpx.Response(200, json=RESULT)
    env = make(h)  # default max_inflight=10
    with ThreadPoolExecutor(25) as ex:
        assert all(r.reward == 0.5 for r in ex.map(lambda _: env.result("res_1"), range(50)))
    assert peak["n"] == 10
    peak["n"] = 0
    env = make(h, max_inflight=3)
    with ThreadPoolExecutor(10) as ex:
        list(ex.map(lambda _: env.result("res_1"), range(20)))
    assert peak["n"] == 3


def test_waiting_for_a_local_slot_respects_the_calls_timeout():
    import threading
    import time as _t
    release = threading.Event()

    def h(req):
        if req.url.path.endswith("slow"):
            release.wait(5)
        return httpx.Response(200, json=RESULT)
    env = make(h, max_inflight=1)
    t = threading.Thread(target=lambda: env.result("slow"))
    t.start()
    _t.sleep(0.1)
    t0 = _t.monotonic()
    with pytest.raises(RateLimitError) as ei:
        env._request("GET", "/factenv/results/res_1", idempotent=True, timeout=0.3)
    assert 0.25 <= _t.monotonic() - t0 < 2 and "no free slot" in str(ei.value)
    release.set()
    t.join()
    assert env.result("res_1").reward == 0.5  # the slot came back


def test_wait_batch_keeps_polling_through_rate_limits(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda s: None)
    n = {"c": 0}
    BATCH = {"batch_id": "b1", "status": "done", "done": True, "counts": {}, "items": []}

    def h(req):
        n["c"] += 1
        if n["c"] <= 2:
            return httpx.Response(429, json={"detail": "busy"})
        return httpx.Response(200, json=BATCH)
    assert make(h, max_retries=0).wait_batch("b1", poll_interval=0).done
    assert n["c"] == 3


def test_connect_error_retried_then_transport_error(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda s: None)
    n = {"c": 0}

    def h(req):
        n["c"] += 1
        raise httpx.ConnectError("refused", request=req)
    with pytest.raises(TransportError):
        make(h, max_retries=2).grade(b"x", task_id="a")
    assert n["c"] == 3  # connection never established, so retrying is safe even for grade


def test_grade_multipart_fields_and_result():
    got = {}

    def h(req):
        got["ct"] = req.headers["content-type"]
        got["body"] = req.read()
        return httpx.Response(200, json=RESULT)
    r = make(h).grade(b"ARCHIVE", task_id="a", metadata={"model": "m"}, browser=False)
    assert r.reward == 0.5 and r.status == "graded" and not r.passed
    assert got["ct"].startswith("multipart/form-data")
    assert b'name="task_id"' in got["body"] and b"ARCHIVE" in got["body"] and b'{"model": "m"}' in got["body"]
    assert b'name="browser"\r\n\r\nfalse' in got["body"]


def test_grade_by_ref_uses_json():
    got = {}

    def h(req):
        got.update(json.loads(req.read()))
        return httpx.Response(200, json=RESULT)
    make(h).grade("sha256:" + "0" * 64, episode_id="ep_1")
    assert got["submission_ref"].startswith("sha256:") and got["episode_id"] == "ep_1"


def test_grade_requires_task_or_episode():
    with pytest.raises(ValueError):
        make(lambda r: httpx.Response(200)).grade(b"x")


def test_submit_batch_uploads_then_creates(monkeypatch):
    calls = []

    def h(req):
        calls.append((req.method, req.url.path))
        if req.url.path == "/factenv/submissions":
            return httpx.Response(200, json={"submission_ref": "sha256:" + str(len(req.read())).zfill(64)})
        body = json.loads(req.read())
        assert len(body["items"]) == 2 and body["items"][1]["task_id"] == "b"
        return httpx.Response(202, json={"batch_id": "batch_1", "n": 2, "items": []})
    b = make(h).submit_batch([{"submission": b"one", "task_id": "a"}, {"submission": b"three", "task_id": "b"}])
    assert b.batch_id == "batch_1" and not b.done
    assert calls.count(("POST", "/factenv/submissions")) == 2 and calls[-1] == ("POST", "/factenv/batches")


def test_reset_returns_episode():
    obs = {"episode_id": "ep_1", "task_id": "a", "prompt": "build it", "data_files": []}
    ep = make(lambda r: httpx.Response(200, json={"observation": obs, "reward": None, "done": False})).reset("a")
    assert ep.episode_id == "ep_1" and ep.prompt == "build it"
    assert json.loads(json.dumps(ep)) == obs  # models stay plain JSON


def test_pack_dir_skips_git_node_modules_links(tmp_path):
    (tmp_path / "data").mkdir()
    (tmp_path / "index.html").write_text("<h1>x</h1>")
    (tmp_path / "data" / "a.json").write_text("[]")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "HEAD").write_text("ref")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "x.js").write_text("1")
    (tmp_path / "._index.html").write_text("apple")
    (tmp_path / "link").symlink_to(tmp_path / "index.html")
    with tarfile.open(fileobj=io.BytesIO(pack_dir(tmp_path)), mode="r:gz") as t:
        names = sorted(t.getnames())
    assert names == ["data/a.json", "index.html"]
