"""factenv-driver: end-to-end acceptance test of a factenv deployment, through the SDK.

  factenv-driver --url https://<host>                          # token from $FACTENV_TOKEN
  factenv-driver --examples ../../examples                     # also grade real builds and compare with expected.json
  factenv-driver --admin-token-env FACTENV_ADMIN_TOKEN         # also check that client tokens can't reach admin routes
  factenv-driver --load 8                                      # also grade 8 builds concurrently and report latency
                                                               # (the service allows 10 requests in flight per token)
  factenv-driver --json report.json                            # machine-readable report

Every check is read-only apart from grading the driver's own small synthetic builds (and the example builds you point
it at). It never triggers task generation, so it never spends generation budget. Exit status: 0 if every check passed.
"""
from __future__ import annotations

import argparse
import io
import json
import os
import random
import statistics
import sys
import tarfile
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable, List, Optional

import httpx

from . import (AuthenticationError, BadRequestError, FactEnv, NotFoundError, PermissionDeniedError, Result,
               __version__)

RESULT_KEYS = {"schema_version", "task_id", "status", "grade", "facts", "issues", "checks", "diagnostics", "result_id"}


def synthetic_build(task: dict, nonce: str = "") -> bytes:
    """A tiny, deliberately poor build for `task`: an index.html and each data file holding an empty list. It must be
    graded (not rejected) and earn a low reward."""
    files = {"index.html": f"<!doctype html><title>driver {nonce}</title><h1>factenv driver build {nonce}</h1>".encode()}
    for f in task.get("data_files") or []:
        files[f["path"]] = b"[]\n"
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in files.items():
            ti = tarfile.TarInfo(name)
            ti.size, ti.mtime, ti.mode = len(data), int(time.time()), 0o644
            tar.addfile(ti, io.BytesIO(data))
    return buf.getvalue()


class Driver:
    def __init__(self, env: FactEnv, *, url: str, token: Optional[str], admin_token: Optional[str],
                 examples: Optional[Path], load: int, browser: bool, verbose: bool):
        self.env, self.url, self.token, self.admin_token = env, url.rstrip("/"), token, admin_token
        self.examples, self.load, self.browser, self.verbose = examples, load, browser, verbose
        self.checks: List[dict] = []
        self.ctx: dict = {}

    def check(self, name: str, fn: Callable[[], Optional[str]], *, skip: Optional[str] = None) -> None:
        if skip:
            self.checks.append({"check": name, "status": "skip", "detail": skip})
            print(f"  SKIP  {name}: {skip}")
            return
        t0 = time.monotonic()
        try:
            detail = fn() or ""
            st = "pass"
        except AssertionError as e:
            st, detail = "fail", str(e) or "assertion failed"
        except Exception as e:  # noqa: BLE001 - the driver reports every failure
            st, detail = "fail", f"{type(e).__name__}: {e}"
            if self.verbose:
                traceback.print_exc()
        dt = round(time.monotonic() - t0, 2)
        self.checks.append({"check": name, "status": st, "seconds": dt, "detail": detail})
        print(f"  {'PASS' if st == 'pass' else 'FAIL'}  {name} ({dt}s){': ' + detail if detail else ''}")

    def raw(self, method: str, path: str, token: Optional[str], **kw) -> httpx.Response:
        h = {"authorization": f"Bearer {token}"} if token else {}
        return httpx.request(method, self.url + path, headers=h, timeout=60, **kw)

    # ---------------------------------------------------------------- checks
    def c_health(self):
        h = self.env.health()
        assert h.get("status") in ("healthy", "ok"), h
        return f"status={h.get('status')}"

    def c_tls(self):
        assert self.url.startswith("https://"), "service URL is not https"
        r = httpx.get(self.url + "/health", timeout=30)  # default TLS verification
        assert r.status_code == 200, r.status_code
        hsts = r.headers.get("strict-transport-security")
        return f"certificate verified; HSTS={'yes' if hsts else 'no'}"

    def c_http_redirect(self):
        r = httpx.get("http://" + self.url.split("://", 1)[1] + "/health", timeout=30, follow_redirects=False)
        assert r.status_code in (301, 302, 307, 308) and r.headers.get("location", "").startswith("https://"), \
            f"plain HTTP answered {r.status_code} without redirecting to https"
        return f"HTTP {r.status_code} -> https"

    def c_auth_required(self):
        for tok, label in ((None, "no token"), ("x" * 40, "wrong token")):
            r = self.raw("GET", "/factenv/catalog", tok)
            assert r.status_code == 401, f"{label}: expected 401, got {r.status_code}"
        return "401 without a token and with a wrong token"

    def c_catalog(self):
        cat = self.env.catalog()
        tasks = cat["tasks"]
        assert len(tasks) >= 14, f"only {len(tasks)} tasks"
        for s in ("all", "static", "dynamic"):
            assert s in cat["splits"], f"split {s} missing"
        assert set(cat["splits"]["all"]) == {t["task_id"] for t in tasks}
        self.ctx["tasks"] = tasks
        self.ctx["version"] = cat.get("version")
        kinds = sorted({t.get("kind", "web") for t in tasks})
        return (f"version {cat.get('version')}, truth_as_of {cat.get('truth_as_of')}, {len(tasks)} tasks "
                f"({len(cat['splits']['static'])} static, {len(cat['splits']['dynamic'])} dynamic; kinds {kinds})")

    def c_reset(self):
        ep = self.env.reset("vat-invoice-builder" if self._has("vat-invoice-builder") else self.ctx["tasks"][0]["task_id"])
        assert ep.episode_id and len(ep.prompt) > 200 and ep.data_files, ep
        ep2 = self.env.reset(split="dynamic", seed=7) if self.env.splits().get("dynamic") else None
        self.ctx["episode"] = ep
        return f"episode {ep.episode_id} for {ep.task_id}; prompt {len(ep.prompt)} chars" + \
               (f"; dynamic pick {ep2.task_id}" if ep2 else "")

    def c_reject_bad_archive(self):
        try:
            self.env.grade(b"this is not a tar.gz", task_id=self.ctx["tasks"][0]["task_id"])
        except BadRequestError as e:
            return f"rejected with 400: {str(e.detail)[:80]}"
        raise AssertionError("a non-archive was accepted")

    def c_unknown_task(self):
        try:
            self.env.grade(synthetic_build({}), task_id="no-such-task")
        except BadRequestError:
            return "400 for an unknown task_id"
        raise AssertionError("unknown task_id accepted")

    def c_upload_idempotent(self):
        data = synthetic_build(self._task(), "idem")
        a, b = self.env.upload(data), self.env.upload(data)
        assert a == b and a.startswith("sha256:"), (a, b)
        self.ctx["ref"] = a
        return a[:20] + "..."

    def c_grade_episode(self):
        ep = self.ctx["episode"]
        t = self._task(ep.task_id)
        r = self.env.grade(synthetic_build(t, "ep"), episode_id=ep.episode_id, browser=self.browser,
                           metadata={"model": "factenv-driver", "driver_version": __version__})
        self._assert_result(r)
        assert r.status == "graded", f"status {r.status}: {r.get('issues', [])[:2]}"
        assert r.reward is not None and r.reward <= 0.3, f"an empty build earned {r.reward}"
        self.ctx["result"] = r
        return f"{r.result_id}: reward {r.reward}, letter {r.grade.get('letter')}, {len(r.issues)} issues"

    def c_grade_ref_deterministic(self):
        t = self._task()
        r1 = self.env.grade(self.ctx["ref"], task_id=t["task_id"], browser=self.browser)
        r2 = self.env.grade(self.ctx["ref"], task_id=t["task_id"], browser=self.browser)
        assert r1.reward == r2.reward, (r1.reward, r2.reward)
        return f"same reward twice ({r1.reward})"

    def c_result_fetch(self):
        r = self.ctx["result"]
        again = self.env.result(r.result_id)
        assert again.reward == r.reward and again.status == "graded"
        arts = r.get("artifacts") or []
        if arts:
            name = arts[0]["name"] if isinstance(arts[0], dict) else arts[0]
            png = self.env.artifact(r.result_id, os.path.basename(name))
            assert png[:8] == b"\x89PNG\r\n\x1a\n", "artifact is not a PNG"
        try:
            self.env.result("res_" + "0" * 20)
            raise AssertionError("unknown result id returned 200")
        except NotFoundError:
            pass
        return f"result re-read; {len(arts)} screenshot artifact(s)"

    def c_step(self):
        ep = self.env.reset(self.ctx["episode"].task_id)
        out = self.env.step(synthetic_build(self._task(ep.task_id), "step"), episode_id=ep.episode_id, browser=self.browser)
        assert out.get("done") is True and isinstance(out.get("reward"), (int, float)), {k: out.get(k) for k in ("done", "reward")}
        assert out["observation"].get("phase") == "graded", out["observation"].get("phase")
        return f"OpenEnv /step reward {out['reward']}"

    def c_batch(self):
        tasks = random.Random(1).sample(self.ctx["tasks"], k=min(3, len(self.ctx["tasks"])))
        items = [{"submission": synthetic_build(t, f"b{i}"), "task_id": t["task_id"], "metadata": {"i": i}}
                 for i, t in enumerate(tasks)]
        b = self.env.submit_batch(items, metadata={"model": "factenv-driver"}, browser=self.browser)
        done = self.env.wait_batch(b.batch_id, poll_interval=2, timeout=900)
        res = self.env.batch_results(b.batch_id)
        assert len(res) == len(items), f"{len(res)} results for {len(items)} items"
        assert all(r.status == "graded" for r in res), [r.status for r in res]
        assert done.aggregate and done.aggregate["overall"]["n"] == len(items), done.aggregate
        return f"{b.batch_id}: {len(res)} graded, mean reward {done.aggregate['overall']['mean_reward']}"

    def c_examples(self):
        exp_path = self.examples / "expected.json"
        expected = json.loads(exp_path.read_text()) if exp_path.exists() else {}
        archives = sorted(self.examples.glob("*.tar.gz"))
        assert archives, f"no .tar.gz in {self.examples}"
        items = [{"submission": str(a), "task_id": a.name.split("__")[0], "metadata": {"file": a.name}} for a in archives]
        res = self.env.grade_batch(items, timeout=1800)
        lines, bad = [], []
        for a, r in zip(archives, res):
            want = expected.get(a.name)
            ok = r.status == "graded" and (want is None or abs((r.reward or 0) - want) <= 0.02)
            lines.append(f"{a.name}: {r.reward}" + (f" (expected {want})" if want is not None else ""))
            if not ok:
                bad.append(lines[-1] + f" status={r.status}")
        assert not bad, "; ".join(bad)
        return "; ".join(lines)

    def c_admin_boundary(self):
        probes = [("GET", "/factenv/ledger"), ("GET", f"/factenv/tasks/{self._dyn_id()}/package"),
                  ("POST", "/factenv/generate")]
        for m, p in probes:
            r = self.raw(m, p, self.token, json={} if m == "POST" else None)
            assert r.status_code == 403, f"client token on {m} {p}: expected 403, got {r.status_code}"
        r = self.raw("GET", "/factenv/ledger", self.admin_token)
        assert r.status_code == 200, f"admin token on ledger: {r.status_code} {r.text[:200]}"
        led = r.json()
        return f"client token gets 403 on admin routes; admin ledger: {json.dumps(led)[:160]}"

    def c_load(self):
        t = self._task()
        lat = []

        def one(i):
            t0 = time.monotonic()
            r = self.env.grade(synthetic_build(t, f"load{i}-{time.time()}"), task_id=t["task_id"], browser=self.browser)
            lat.append(time.monotonic() - t0)
            return r.status
        t0 = time.monotonic()
        with ThreadPoolExecutor(max_workers=self.load) as ex:
            sts = list(ex.map(one, range(self.load)))
        wall = time.monotonic() - t0
        assert all(s == "graded" for s in sts), sts
        return (f"{self.load} concurrent gradings in {wall:.1f}s; latency median {statistics.median(lat):.1f}s, "
                f"max {max(lat):.1f}s")

    # ---------------------------------------------------------------- helpers
    def _has(self, tid):
        return any(t["task_id"] == tid for t in self.ctx.get("tasks", []))

    def _task(self, tid=None):
        ts = self.ctx["tasks"]
        tid = tid or ("vat-invoice-builder" if self._has("vat-invoice-builder") else ts[0]["task_id"])
        return next(t for t in ts if t["task_id"] == tid)

    def _dyn_id(self):
        d = [t["task_id"] for t in self.ctx.get("tasks", []) if t.get("batch") == "dynamic"]
        return d[0] if d else "any-task"

    @staticmethod
    def _assert_result(r: Result):
        missing = RESULT_KEYS - set(r)
        assert not missing, f"result lacks {sorted(missing)}"
        g = r.grade
        assert g.get("reward") is None or 0.0 <= g["reward"] <= 1.0, g
        assert set(g.get("all_profiles", {})) == {"default", "facts", "strict"}, g.get("all_profiles")

    def run(self) -> bool:
        print(f"factenv-driver {__version__} -> {self.url}")
        self.check("health", self.c_health)
        if self.url.startswith("https://"):
            self.check("tls certificate", self.c_tls)
            self.check("http redirects to https", self.c_http_redirect)
        else:
            self.check("tls certificate", lambda: None, skip="URL is not https")
        self.check("auth required", self.c_auth_required, skip=None if self.token else "no token given (service is open?)")
        self.check("catalog", self.c_catalog)
        if "tasks" not in self.ctx:
            return False
        self.check("reset (OpenEnv)", self.c_reset)
        self.check("bad archive rejected", self.c_reject_bad_archive)
        self.check("unknown task rejected", self.c_unknown_task)
        self.check("upload is content-addressed", self.c_upload_idempotent)
        self.check("grade with episode_id", self.c_grade_episode, skip=None if "episode" in self.ctx else "reset failed")
        self.check("grade by ref is deterministic", self.c_grade_ref_deterministic, skip=None if "ref" in self.ctx else "upload failed")
        self.check("result + artifact fetch", self.c_result_fetch, skip=None if "result" in self.ctx else "grade failed")
        self.check("step (OpenEnv)", self.c_step, skip=None if "episode" in self.ctx else "reset failed")
        self.check("batch", self.c_batch)
        self.check("example builds", self.c_examples, skip=None if self.examples else "no --examples dir")
        self.check("admin boundary", self.c_admin_boundary,
                   skip=None if (self.admin_token and self.token) else "needs a client token and --admin-token-env")
        self.check(f"load x{self.load}", self.c_load, skip=None if self.load else "--load not set")
        n = {s: sum(1 for c in self.checks if c["status"] == s) for s in ("pass", "fail", "skip")}
        print(f"\n{n['pass']} passed, {n['fail']} failed, {n['skip']} skipped")
        return n["fail"] == 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="factenv-driver", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", default=os.environ.get("FACTENV_URL"))
    ap.add_argument("--token-env", default="FACTENV_TOKEN", help="env var holding the client token (default FACTENV_TOKEN)")
    ap.add_argument("--admin-token-env", help="env var holding the admin token, to test the admin boundary")
    ap.add_argument("--examples", type=Path, help="directory of <task_id>__*.tar.gz builds (+ optional expected.json)")
    ap.add_argument("--load", type=int, default=0, help="also grade N builds concurrently")
    ap.add_argument("--no-browser", action="store_true", help="skip the Chromium check in the driver's own gradings (faster)")
    ap.add_argument("--json", help="write the report here")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args(argv)
    if not a.url:
        ap.error("--url or FACTENV_URL is required")
    token = os.environ.get(a.token_env)
    admin = os.environ.get(a.admin_token_env) if a.admin_token_env else None
    with FactEnv(a.url, token=token, grade_timeout=1500) as env:
        d = Driver(env, url=a.url, token=token, admin_token=admin, examples=a.examples, load=a.load,
                   browser=not a.no_browser, verbose=a.verbose)
        ok = d.run()
    if a.json:
        Path(a.json).write_text(json.dumps({"url": a.url, "driver_version": __version__, "service_version": d.ctx.get("version"),
                                            "ok": ok, "checks": d.checks}, indent=1))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
