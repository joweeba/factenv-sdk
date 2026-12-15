from __future__ import annotations

import json
import os
import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Union

import httpx

from . import __version__
from ._archive import read_submission
from ._errors import APIError, GradingTimeout, RateLimitError, TransportError, from_status
from ._models import Batch, Episode, Result, Task

Submission = Union[str, "os.PathLike[str]", bytes]
REWARD_PROFILES = ("default", "facts", "strict")
_RETRY_STATUS = {502, 503, 504}


class FactEnv:
    """Client for a factenv grading service.

    >>> env = FactEnv("https://factenv.example.com", token="...")      # or set FACTENV_URL / FACTENV_TOKEN
    >>> ep = env.reset("vat-invoice-builder")                          # ep.prompt goes to your coding agent
    >>> r = env.grade("./build", episode_id=ep.episode_id)             # a directory, a .tar.gz path or bytes
    >>> r.reward, r.passed, r.facts["fields_wrong"]

    Thread-safe: one instance can be shared by many threads.
    """

    def __init__(self, base_url: Optional[str] = None, token: Optional[str] = None, *, timeout: float = 60.0,
                 grade_timeout: float = 1500.0, max_retries: int = 3, verify: Union[bool, str] = True,
                 http_client: Optional[httpx.Client] = None, max_inflight: int = 10):
        """
        base_url:      service root, e.g. https://34-1-2-3.sslip.io (default: $FACTENV_URL)
        token:         bearer token issued to you (default: $FACTENV_TOKEN)
        timeout:       seconds for ordinary calls
        grade_timeout: seconds for the synchronous grade()/step() calls (the server allows up to 20 minutes)
        max_retries:   retries for connection failures and 502/503/504 on calls that are safe to repeat
        verify:        TLS verification (True, False, or a CA bundle path)
        max_inflight:  requests this instance sends at once (the service allows 10 per token); extra calls from other
                       threads wait here for a free slot, within the call's timeout (else RateLimitError). 0 = no local cap. A 429 (the token's other users filled the
                       service's slots) is retried on every call, after Retry-After, until the call's own timeout is
                       used up; it does not count against max_retries. max_retries=0 turns that off too.
        """
        url = base_url or os.environ.get("FACTENV_URL")
        if not url:
            raise ValueError("base_url is required (or set FACTENV_URL)")
        self.base_url = url.rstrip("/")
        self.token = token if token is not None else os.environ.get("FACTENV_TOKEN")
        self.timeout, self.grade_timeout, self.max_retries = timeout, grade_timeout, max_retries
        self._cap = max_inflight
        self._slots = threading.BoundedSemaphore(max_inflight) if max_inflight and max_inflight > 0 else None
        headers = {"user-agent": f"factenv-sdk/{__version__}", "accept": "application/json"}
        if self.token:
            headers["authorization"] = f"Bearer {self.token}"
        self._own = http_client is None
        self._http = http_client or httpx.Client(base_url=self.base_url, headers=headers, verify=verify,
                                                 timeout=httpx.Timeout(timeout, connect=15.0), follow_redirects=False)
        if not self._own:
            self._http.headers.update(headers)

    # ------------------------------------------------------------------ plumbing
    def close(self) -> None:
        if self._own:
            self._http.close()

    def __enter__(self) -> "FactEnv":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _send(self, method: str, path: str, deadline: float, **kw) -> httpx.Response:
        if self._slots is None:
            return self._http.request(method, path, **kw)
        if not self._slots.acquire(timeout=max(0.0, deadline - time.monotonic())):
            raise RateLimitError(429, f"no free slot in this client within the call's timeout: {self._cap} requests "
                                      "of this FactEnv are already in flight", method, path)
        try:
            return self._http.request(method, path, **kw)
        finally:
            self._slots.release()

    def _request(self, method: str, path: str, *, idempotent: bool, timeout: Optional[float] = None, **kw) -> httpx.Response:
        """Send with retries. Non-idempotent calls are retried only when the connection was never established, or on
        429, which the service sends before doing anything. 429 retries have their own budget: the call's timeout."""
        attempt, limited = 0, 0
        budget = timeout or self.timeout
        deadline = time.monotonic() + budget
        while True:
            try:
                r = self._send(method, path, deadline, timeout=budget, **kw)
            except (httpx.ConnectError, httpx.ConnectTimeout) as e:
                err: Exception = e
                retry = True
            except httpx.TransportError as e:
                err, retry = e, idempotent
            else:
                if r.status_code < 400:
                    return r
                err = from_status(r.status_code, _detail(r), method, path)
                if r.status_code == 429 and self.max_retries > 0:
                    limited += 1
                    wait = max(_retry_after(r) or 1.0, min(5.0, 1.25 ** (limited - 1))) + random.random()
                    if time.monotonic() + wait > deadline:
                        raise err
                    time.sleep(wait)
                    continue
                if not (r.status_code in _RETRY_STATUS and idempotent):
                    raise err
                retry = True
            if not retry or attempt >= self.max_retries:
                if isinstance(err, APIError):
                    raise err
                raise TransportError(f"{method} {path}: {type(err).__name__}: {err}") from err
            attempt += 1
            time.sleep(min(30.0, 0.5 * 2 ** attempt) * (0.5 + random.random()))

    def _json(self, method: str, path: str, *, idempotent: bool = True, **kw) -> Any:
        return self._request(method, path, idempotent=idempotent, **kw).json()

    # ------------------------------------------------------------------ discovery
    def health(self) -> Dict[str, Any]:
        """GET /health (needs no token)."""
        return self._json("GET", "/health")

    def catalog(self, include_prompts: bool = False) -> Dict[str, Any]:
        """Service version, truth snapshot date, splits, reward profiles and every task."""
        return self._json("GET", "/factenv/catalog", params={"include_prompts": str(include_prompts).lower()})

    def tasks(self, split: Optional[str] = None, include_prompts: bool = False) -> List[Task]:
        """Tasks, optionally only those in a split ('all', 'static', 'core', 'batch_b', 'dynamic')."""
        cat = self.catalog(include_prompts)
        if split and split not in cat["splits"]:
            raise ValueError(f"unknown split {split!r}; known: {sorted(cat['splits'])}")
        ids = set(cat["splits"][split]) if split else None
        return [Task(t) for t in cat["tasks"] if ids is None or t["task_id"] in ids]

    def task(self, task_id: str) -> Task:
        """One task, with its prompt."""
        for t in self.tasks(include_prompts=True):
            if t.task_id == task_id:
                return t
        raise ValueError(f"unknown task_id {task_id!r}")

    def splits(self) -> Dict[str, List[str]]:
        return self.catalog()["splits"]

    # ------------------------------------------------------------------ episodes (OpenEnv)
    def reset(self, task_id: Optional[str] = None, *, split: Optional[str] = None, index: Optional[int] = None,
              seed: Optional[int] = None) -> Episode:
        """Start an episode. Give task_id, or split (+ index or seed) to have one picked. Returns the prompt."""
        body = {k: v for k, v in dict(task_id=task_id, split=split, index=index, seed=seed).items() if v is not None}
        return Episode(self._json("POST", "/reset", json=body, idempotent=False)["observation"])

    def reset_batch(self, task_ids: Optional[Sequence[str]] = None, *, split: str = "all", repeats: int = 1,
                    seed: Optional[int] = None) -> List[Episode]:
        """Start one episode per task in task_ids (or in split), each repeated `repeats` times."""
        out = self._json("POST", "/factenv/reset_batch", idempotent=False,
                         json={"task_ids": list(task_ids) if task_ids else None, "split": split, "repeats": repeats, "seed": seed})
        return [Episode(e["observation"] if "observation" in e else e) for e in out["episodes"]]

    def step(self, submission: Submission, *, episode_id: Optional[str] = None, task_id: Optional[str] = None,
             reward_profile: str = "default", browser: bool = True, run_tests: bool = True,
             include_result: bool = True) -> Dict[str, Any]:
        """OpenEnv /step: uploads the build, then grades it. Returns {"observation", "reward", "done"}.
        grade() returns the same result with less wrapping; use whichever fits your trainer."""
        ref = self.upload(submission)
        action = {"submission_ref": ref, "episode_id": episode_id, "task_id": task_id, "reward_profile": reward_profile,
                  "browser": browser, "run_tests": run_tests, "include_result": include_result}
        return self._json("POST", "/step", json={"action": {k: v for k, v in action.items() if v is not None}},
                          idempotent=False, timeout=self.grade_timeout)

    # ------------------------------------------------------------------ uploads and grading
    def upload(self, submission: Submission) -> str:
        """Upload a build (directory, .tar.gz path or bytes). Returns its content address 'sha256:<hex>'.
        Uploading the same bytes twice is harmless, so this call is retried."""
        data, _ = read_submission(submission)
        return self._json("POST", "/factenv/submissions", content=data, headers={"content-type": "application/gzip"},
                          timeout=max(self.timeout, 300.0))["submission_ref"]

    def grade(self, submission: Submission, *, task_id: Optional[str] = None, episode_id: Optional[str] = None,
              reward_profile: str = "default", browser: bool = True, run_tests: bool = True,
              metadata: Optional[Mapping[str, Any]] = None) -> Result:
        """Grade one build and wait for the result (typically 5-40 s). Needs task_id or episode_id.

        submission: a directory (archived for you), a .tar.gz/.tgz/.tar path, bytes, or a 'sha256:...' ref from upload().
        metadata:   free-form JSON copied into the result (model, run id, ...); 'model' and 'effort' drive batch breakdowns.
        """
        if not (task_id or episode_id):
            raise ValueError("give task_id or episode_id")
        _check_profile(reward_profile)
        if isinstance(submission, str) and submission.startswith("sha256:"):
            body = {"task_id": task_id, "episode_id": episode_id, "submission_ref": submission, "reward_profile": reward_profile,
                    "browser": browser, "run_tests": run_tests, "metadata": dict(metadata or {})}
            return Result(self._json("POST", "/factenv/grade", json=body, idempotent=False, timeout=self.grade_timeout))
        data, name = read_submission(submission)
        fields = {"task_id": task_id, "episode_id": episode_id, "reward_profile": reward_profile,
                  "browser": str(browser).lower(), "run_tests": str(run_tests).lower(), "metadata": json.dumps(dict(metadata or {}))}
        return Result(self._json("POST", "/factenv/grade", idempotent=False, timeout=self.grade_timeout,
                                 data={k: v for k, v in fields.items() if v is not None},
                                 files={"file": (name, data, "application/gzip")}))

    def result(self, result_id: str) -> Result:
        return Result(self._json("GET", f"/factenv/results/{result_id}"))

    def artifact(self, result_id: str, name: str) -> bytes:
        """A screenshot listed in result['artifacts'] (its path or bare file name). Returns PNG bytes."""
        name = name.rsplit("/", 1)[-1]
        return self._request("GET", f"/factenv/results/{result_id}/artifacts/{name}", idempotent=True).content

    # ------------------------------------------------------------------ batches
    def submit_batch(self, items: Iterable[Mapping[str, Any]], *, reward_profile: str = "default", browser: bool = True,
                     run_tests: bool = True, metadata: Optional[Mapping[str, Any]] = None, upload_workers: int = 4) -> Batch:
        """Queue many builds for grading and return at once.

        items: dicts with 'submission' (directory, archive path, bytes or 'sha256:' ref) and 'task_id' or 'episode_id',
               plus optional per-item 'metadata'. Builds are uploaded in parallel first, so a failed upload never leaves a
               half-created batch.
        """
        items = [dict(i) for i in items]
        if not items:
            raise ValueError("no items")
        _check_profile(reward_profile)
        for n, it in enumerate(items):
            if "submission" not in it or not (it.get("task_id") or it.get("episode_id")):
                raise ValueError(f"item {n}: needs 'submission' and 'task_id' or 'episode_id'")

        def ref(it):
            s = it["submission"]
            return s if isinstance(s, str) and s.startswith("sha256:") else self.upload(s)
        with ThreadPoolExecutor(max_workers=max(1, upload_workers)) as ex:
            refs = list(ex.map(ref, items))
        body = {"items": [{"submission_ref": r, "task_id": it.get("task_id"), "episode_id": it.get("episode_id"),
                           "metadata": dict(it.get("metadata") or {})} for r, it in zip(refs, items)],
                "reward_profile": reward_profile, "browser": browser, "run_tests": run_tests, "metadata": dict(metadata or {})}
        created = self._json("POST", "/factenv/batches", json=body, idempotent=False)
        return Batch({**created, "done": False})

    def batch(self, batch_id: str, include_results: bool = False) -> Batch:
        """Status counts, per-item reward and, once done, aggregates (accuracy, wrong-by-category, by model ...)."""
        return Batch(self._json("GET", f"/factenv/batches/{batch_id}",
                                params={"include": "results" if include_results else "summary"}))

    def wait_batch(self, batch_id: str, *, poll_interval: float = 5.0, timeout: float = 7200.0, on_progress=None) -> Batch:
        """Poll until every item is graded (or failed). Raises GradingTimeout after `timeout` seconds."""
        t0, b = time.monotonic(), None
        while True:
            try:
                b = self.batch(batch_id)
            except RateLimitError:  # every slot busy (e.g. long grade() calls in other threads): keep polling
                if time.monotonic() - t0 > timeout:
                    raise GradingTimeout(f"batch {batch_id} not done after {timeout:.0f}s", last=None)
                time.sleep(poll_interval)
                continue
            if on_progress:
                on_progress(b)
            if b.done:
                return b
            if time.monotonic() - t0 > timeout:
                raise GradingTimeout(f"batch {batch_id} not done after {timeout:.0f}s", last=b)
            time.sleep(poll_interval)

    def batch_results(self, batch_id: str) -> List[Result]:
        """Every full result of a batch, in submission order."""
        text = self._request("GET", f"/factenv/batches/{batch_id}/results.jsonl", idempotent=True).text
        return [Result(json.loads(ln)) for ln in text.splitlines() if ln.strip()]

    def grade_batch(self, items: Iterable[Mapping[str, Any]], *, timeout: float = 7200.0, **kw) -> List[Result]:
        """submit_batch + wait_batch + batch_results."""
        b = self.submit_batch(items, **kw)
        self.wait_batch(b.batch_id, timeout=timeout)
        return self.batch_results(b.batch_id)


def _check_profile(p: str) -> None:
    if p not in REWARD_PROFILES:
        raise ValueError(f"reward_profile must be one of {REWARD_PROFILES}")


def _retry_after(r: httpx.Response) -> Optional[float]:
    """Seconds from a numeric Retry-After header (capped at 60), else None."""
    try:
        return min(60.0, max(0.0, float(r.headers.get("retry-after", ""))))
    except ValueError:
        return None


def _detail(r: httpx.Response) -> Any:
    try:
        j = r.json()
        return j.get("detail", j) if isinstance(j, dict) else j
    except ValueError:
        return r.text[:500]
