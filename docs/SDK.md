# factenv Python SDK

`factenv-sdk` is the Python client for the factenv grading service. You send it the app your coding agent built for one of our tasks; it returns a reward in [0, 1] and a structured report of what was right and wrong.

## Contents

1. [What you get from us](#1-what-you-get-from-us)
2. [Install](#2-install)
3. [Quick start](#3-quick-start)
4. [Concepts](#4-concepts)
5. [An RL rollout loop](#5-an-rl-rollout-loop)
6. [Grading many builds](#6-grading-many-builds)
7. [Reading a result](#7-reading-a-result)
8. [Errors, retries and timeouts](#8-errors-retries-and-timeouts)
9. [Command line](#9-command-line)
10. [Checking your setup: the test driver](#10-checking-your-setup-the-test-driver)
11. [API reference](#11-api-reference)
12. [Limits and good practice](#12-limits-and-good-practice)

## 1. What you get from us

| Item | Example |
|---|---|
| Service URL | `https://34-123-45-67.sslip.io` |
| Your token | a 64-character hex string, sent over a secure channel |
| The SDK | this repository (or a wheel file from us) |

Your token identifies your organisation:

- Keep it out of source control and logs.
- If it leaks, tell us: we revoke it within seconds and issue a new one.

## 2. Install

Python 3.9 or newer. The only dependency is `httpx`.

```bash
pip install "git+https://github.com/joweeba/factenv-sdk.git"
```

Set the URL and token in the environment. The SDK and both command-line tools read them automatically.

```bash
export FACTENV_URL=https://34-123-45-67.sslip.io
export FACTENV_TOKEN=...          # your token
```

## 3. Quick start

```python
from factenv_sdk import FactEnv

env = FactEnv()                                   # or FactEnv("https://...", token="...")
print(env.health())                               # {'status': 'healthy'}

for t in env.tasks():
    print(t.task_id, t.kind, t.title)

ep = env.reset("vat-invoice-builder")             # start an episode
print(ep.prompt)                                  # give this to your coding agent

# ... create ./workdir with `git init workdir`, then your agent builds the app in it ...

result = env.grade("./workdir", episode_id=ep.episode_id)
print(result.reward, result.passed)               # e.g. 0.93 False
print(result.facts["fields_wrong"], "wrong values")
for issue in result.issues[:5]:
    print(issue["category"], issue.get("entity"), issue.get("field"), issue.get("got"), "->", issue.get("expected"))
```

`grade()` accepts any of these:

- a **directory**: the SDK archives it for you, skipping `.git`, `node_modules` and symlinks;
- a path to a `.tar.gz`, `.tgz` or `.tar`;
- raw archive **bytes**;
- a `sha256:` reference returned by `upload()`.

**Start each agent in a new, empty git repository.** Every prompt ends with "commit everything to git. The repository is already initialised.", so run `git init` in the working directory before the agent starts; otherwise the agent may stop on the missing repository or spend its turn creating one. The grader ignores `.git`, so the commit history isn't graded.

## 4. Concepts

**Task.** A prompt that asks a coding agent to build a small application around real-world facts. Examples:

- a VAT invoice builder with every EU country's current rates;
- flashcards of current heads of government;
- a CLI or an API reference with exchange-rate policy data.

Each task also names the data files the app must contain, such as `data/vat-rates.json`. The grader checks every value in them against verified ground truth. `task.kind` says what the agent builds: `web`, `cli` or `api`.

**Splits.** Named groups of task ids: `all`, `static` (the fixed set), `dynamic` (tasks we generate and verify continuously; the set grows), `core` and `batch_b`. Use them for train/eval separation:

```python
env.splits()                       # {'all': [...], 'static': [...], 'dynamic': [...], ...}
env.tasks(split="dynamic")
```

**Episode.** One task and one submission. `reset()` returns an `Episode` with these fields:

| Field | What it is |
|---|---|
| `prompt` | The exact text to give your agent. |
| `nudge` | The fixed follow-up to send if the agent stops before finishing. |
| `data_files` | The files the app must contain. |
| `episode_id` | Pass it to `grade()`. |

The episode remembers the task and the task's version, so passing `episode_id` grades against exactly what the agent was shown. You can also grade without an episode by passing `task_id`.

**Submission.** The agent's whole output directory. The grader finds the app by locating the shallowest folder that holds `index.html`, or the task's entry file, together with the data files.

Optionally include the agent's trace next to the app:

```
app/            everything the agent produced
trace/          the agent's event log, if you have one
rollout.json    {"model": "...", "effort": "..."}, copied into the result
```

With a trace in the supported event format (see `process` in [RESULT_SCHEMA.md](RESULT_SCHEMA.md)), the result also reports whether the agent looked facts up. Traces in other formats are kept but not analysed.

**Reward profiles.** Every result carries all three profiles in `result.grade["all_profiles"]`. `reward_profile` only chooses which one becomes `result.reward`.

| Profile | Formula | Use |
|---|---|---|
| `default` | 0.8 × accuracy × coverage + 0.1 × visibility + 0.1 × tests | General training signal. |
| `facts` | accuracy × coverage | Only the facts. |
| `strict` | 1 if every graded value is right and the app works, else 0 | Pass/fail evaluation. |

**What the reward measures.** The reward is about facts:

- every value in the task's data files is checked against ground truth (accuracy and coverage);
- the grader opens the running app and checks that those facts are actually shown (visibility);
- the agent's own tests must pass (tests).

It does not check that each feature behaves as the prompt describes. For example, a holiday planner with all the right holidays scores 1.0 even if its suggested leave plan isn't the best one. If behaviour matters for your training, add your own checks and combine them with the reward.

**How many tasks to run.** A single episode tells you little. Tasks differ a lot in how hard they are for a given agent:

- Some can be built correctly from memory or calculation. A strong agent scores 1.0 on them every time, so they give no learning signal.
- Others depend on facts that change, such as tax rates, exchange-rate policy or office holders. These separate agents clearly.

Before training:

1. Run a pilot: 3 to 5 episodes per task with your current agent. `env.reset_batch(split="dynamic", repeats=3)` starts them, and a batch (section 6) grades them.
2. Look at the spread of rewards per task. Drop or down-weight tasks where every run scores 1.0, or every run scores near 0.
3. Train on many different tasks rather than many repeats of a few. The `dynamic` split grows over time; `reset(split="dynamic", index=n)` walks through it in order.
4. Keep a separate split, such as `static`, for evaluation.

**Grading is deterministic.** The same archive graded against the same task version gets the same reward.

## 5. An RL rollout loop

```python
from factenv_sdk import FactEnv

env = FactEnv()

def rollout(policy, task_id=None, split="dynamic", seed=None):
    ep = env.reset(task_id, split=None if task_id else split, seed=seed)
    workdir = policy.run(ep.prompt, nudge=ep.nudge)          # your agent, started in a new `git init` directory; returns it
    r = env.grade(workdir, episode_id=ep.episode_id,
                  metadata={"model": policy.name, "run": policy.run_id})
    if r.reward is None:                                     # service-side failure, not your agent's fault
        raise RuntimeError(f"grading failed: {r.get('diagnostics')}")
    return r.reward, r
```

If your trainer speaks the OpenEnv protocol, `env.step(submission, episode_id=...)` returns `{"observation", "reward", "done"}` from `POST /step`. It is the same grading as `grade()`.

The service also speaks OpenEnv natively at `/reset`, `/step` and `/ws`, so OpenEnv clients work with just the URL and the `Authorization` header.

## 6. Grading many builds

`grade()` blocks until its result is ready, typically 3–40 seconds. For many builds, queue a batch:

```python
items = [{"submission": f"runs/{i}/out", "task_id": t, "metadata": {"seed": i}} for i, t in enumerate(task_ids)]

batch = env.submit_batch(items, metadata={"model": "my-model-v3"})   # uploads in parallel, then returns
done = env.wait_batch(batch.batch_id, on_progress=lambda b: print(b["status_counts"]))
print(done.aggregate["overall"])         # n, mean_reward, accuracy_pct, fields_wrong, runs_passed_strict
print(done.aggregate["by_task"])         # the same block per task; also by_model, by_effort, wrong_by_category

for r in env.batch_results(batch.batch_id):
    print(r["metadata"]["seed"], r.reward)
```

- `grade_batch(items)` does all three steps in one call.
- Batches survive service restarts: queued items are graded when it comes back.
- You can also call `grade()` from your own thread pool. One `FactEnv` instance is thread-safe.

## 7. Reading a result

A `Result` is the JSON the service returned, as a `dict`, with convenience properties.

| Property or key | Meaning |
|---|---|
| `result.reward` | The reward under the requested profile; `None` means a service-side failure (`infra_failure`). Retry; don't train on it. |
| `result.passed` | Strict pass: every graded value right and the app works. |
| `result.status` | `graded`, `rejected` (unusable archive) or `error`. |
| `result.grade` | `reward`, `letter`, `components` (accuracy, coverage, visibility, tests_pass_rate), `all_profiles`, `formula`. |
| `result.facts` | `fields_checked`, `fields_correct`, `fields_wrong`, `accuracy_pct`, `coverage_pct`, `wrong_by_category`, `missing_entities`. |
| `result.issues` | One entry per problem found, with `kind` (`fact`, `coverage`, `spec`, `tests`, `rendering`, `process`), `category` (e.g. `stale_temporal`, `title_mismatch`, `missing_entity`, `tests_failing`, `no_external_lookup`), `severity` and, for facts, `entity`, `field`, `got`, `expected` and a `note`. |
| `result["checks"]` | Spec checks, the re-run of the agent's own tests, and the headless-browser visibility check. |
| `result["process"]` | From the trace when present: turns, tool calls, whether external sources were consulted. |
| `result["diagnostics"]` | Timings and warnings. |
| `result["artifacts"]` | Screenshot paths. Fetch one with `env.artifact(result.result_id, path)`. |

The full schema is in [RESULT_SCHEMA.md](RESULT_SCHEMA.md). Results are kept on the server, and `env.result(result_id)` fetches one again later.

## 8. Errors, retries and timeouts

Every SDK exception subclasses `factenv_sdk.FactEnvError`:

| Exception | When |
|---|---|
| `AuthenticationError` (401) | No token, or a wrong or revoked one. |
| `PermissionDeniedError` (403) | A route your token may not use. |
| `BadRequestError` (400/422) | Not a gzip/tar archive, an unsafe archive (links, `..` paths), an unknown `task_id`, a bad option. |
| `PayloadTooLargeError` (413) | The archive is over the upload limit (512 MB). |
| `NotFoundError` (404) | Unknown result, batch or artifact. |
| `RateLimitError` (429) | More than 10 of your token's requests were in flight at once, and the slot didn't free up within the call's timeout. |
| `ServerError` (5xx) | The service or its proxy failed. |
| `TransportError` | Couldn't connect, TLS failure or timeout, after retries. |
| `GradingTimeout` | `wait_batch` gave up. The batch keeps running; call `wait_batch` again. |

API errors carry `.status`, `.detail`, `.method` and `.path`.

**Retries.**

- Calls that are safe to repeat (all `GET`s and `upload`) are retried on connection errors and 502/503/504, with exponential backoff and jitter, `max_retries` times (default 3).
- `grade`, `step`, `reset` and `submit_batch` are retried only when the connection was never established, so a build is never graded twice by accident.
- **429 (too many requests in flight)** is retried on every call, including `grade`, because the service refuses it before doing anything. The client waits for the server's `Retry-After` (at least 1 s, growing to 5 s, honouring a longer `Retry-After` up to 60 s) and keeps trying until the call's own timeout is used up; then it raises `RateLimitError`. These retries don't count against `max_retries`; `max_retries=0` turns them off as well.

**Timeouts.** `FactEnv(timeout=60, grade_timeout=1500)`: ordinary calls get 60 s; `grade` and `step` get 25 minutes, which is above the server's 20-minute cap per grading.

## 9. Command line

```bash
factenv health
factenv tasks --split dynamic
factenv prompt vat-invoice-builder > prompt.md
git init workdir                  # then run your agent in ./workdir with prompt.md
factenv grade vat-invoice-builder ./workdir --summary
factenv batch runs/*.tar.gz --task vat-invoice-builder --out results.jsonl
factenv result res_0123456789abcdef0123
```

`python -m factenv_sdk ...` works too.

## 10. Checking your setup: the test driver

`factenv-driver` runs an end-to-end acceptance check of the service through the SDK. Run it when you first get access, and whenever something seems off.

```bash
factenv-driver                       # uses FACTENV_URL and FACTENV_TOKEN
factenv-driver --load 4              # also grades 4 builds concurrently and reports latency
factenv-driver --json report.json    # machine-readable report; exit status 0 means every check passed
```

What it checks:

- TLS and the HTTP-to-HTTPS redirect;
- authentication;
- the catalog and `reset`;
- that a bad archive or an unknown task is rejected;
- content-addressed upload;
- grading by episode and by reference, and that grading is deterministic;
- fetching a result and its screenshot;
- OpenEnv `step`;
- a 3-item batch.

The builds it submits are tiny synthetic ones made for the purpose. It never changes anything except adding its own results.

## 11. API reference

`FactEnv(base_url=None, token=None, *, timeout=60, grade_timeout=1500, max_retries=3, verify=True, http_client=None, max_inflight=10)`

`max_inflight` caps the requests one `FactEnv` instance sends at once; calls from further threads wait in the client for a free slot, but no longer than the call's own timeout (then `RateLimitError`). Set it to 0 for no local cap.

| Method | Returns |
|---|---|
| `health()` | `{"status": "healthy"}` |
| `catalog(include_prompts=False)` | version, `truth_as_of`, splits, reward profiles, tasks |
| `tasks(split=None, include_prompts=False)` | `list[Task]` |
| `task(task_id)` | `Task`, with its prompt |
| `splits()` | `dict[str, list[str]]` |
| `reset(task_id=None, *, split=None, index=None, seed=None)` | `Episode` |
| `reset_batch(task_ids=None, *, split="all", repeats=1, seed=None)` | `list[Episode]` |
| `upload(submission)` | `"sha256:<hex>"` |
| `grade(submission, *, task_id=None, episode_id=None, reward_profile="default", browser=True, run_tests=True, metadata=None)` | `Result` |
| `step(submission, *, episode_id=None, task_id=None, reward_profile="default", browser=True, run_tests=True, include_result=True)` | OpenEnv `{"observation", "reward", "done"}` |
| `result(result_id)` | `Result` |
| `artifact(result_id, name_or_path)` | PNG bytes |
| `submit_batch(items, *, reward_profile="default", browser=True, run_tests=True, metadata=None, upload_workers=4)` | `Batch` (queued) |
| `batch(batch_id, include_results=False)` | `Batch` |
| `wait_batch(batch_id, *, poll_interval=5, timeout=7200, on_progress=None)` | `Batch` (done) |
| `batch_results(batch_id)` | `list[Result]` |
| `grade_batch(items, *, timeout=7200, **submit_batch_options)` | `list[Result]` |
| `close()` / context manager | |

Notes:

- `browser=False` skips the headless-browser visibility check, which makes grading faster. That component then counts as full marks, and a warning is added.
- `run_tests=False` skips re-running the agent's own tests. They then count as passing.
- `pack_dir(directory, include_git=False)` returns the archive bytes that `grade()` would send for a directory.

## 12. Limits and good practice

- **Upload size:** 512 MB per archive. Leave out `node_modules` and build caches; `pack_dir` does this for you.
- **Batch size:** up to 500 items per batch and 1,000 episodes per `reset_batch`; split larger runs.
- **What your build may do while graded:** its tests get 180 s, each CLI command or API server start 30 s, about 3 GB of memory, 256 processes and 256 MB per file, and only the first 8 MB of output is read. A build that exceeds these is stopped, and the check that ran it fails.
- **`status` values:** `graded` (reward is meaningful), `rejected` (the archive could not be used: fix the build or packaging; retrying won't help), `error` (the grader failed: retry later).
- **Requests in flight:** at most 10 per token at a time; the 11th gets HTTP 429 with `Retry-After`. A request counts until the service has finished with it, so a synchronous `grade()` or `step()` holds its slot for the whole grading, even if you disconnect. WebSocket sessions are counted separately, also 10 per token. The SDK keeps one `FactEnv` within the limit by itself (`max_inflight=10`). If several processes share a token, they share the 10 slots, and the SDK retries 429s for them.
- **Concurrency:** the service grades a few builds at a time and queues the rest. For more than about 4 at once, use batches rather than many parallel `grade()` calls: a batch is one short request however many items it has, while 10 parallel `grade()` calls use up all your slots, so even `result()` and polling wait for one to finish.
- **Synchronous calls:** a single grading is capped at 20 minutes on the server.
- **Versioning:**
  - `result["env"]["version"]` and `result["env"]["truth_as_of"]` identify what graded a build.
  - Don't mix results across versions in one analysis.
  - Dynamic tasks are versioned; an episode always grades against the version it was started on.
- **Privacy:** the archives you upload and their results are stored on the service, and only someone who knows their ids can fetch them back. Don't put secrets in builds or metadata.
