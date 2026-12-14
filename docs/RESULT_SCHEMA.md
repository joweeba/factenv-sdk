# Result schema (`factenv.result/1`)

Every grading produces one JSON object. You get it from:

- `/step`, in `observation.result`;
- `POST /factenv/grade`;
- `GET /factenv/results/{id}`;
- batch `results.jsonl`.

To see a complete example, grade any build and save the result: `factenv grade <task_id> ./build > result.json`.

Fields are stable within `schema_version`. New optional fields may appear; consumers should ignore unknown keys.

## Top level

| Field | Type | Meaning |
|---|---|---|
| `schema_version` | str | `"factenv.result/1"`. |
| `status` | str | `graded` (normal), `rejected` (the submission is unusable; the agent's fault; reward 0) or `error` (an infrastructure failure; reward `null`). |
| `infra_failure` | bool | `true` means the reward is withheld because of a grader, browser or runner fault. Retry or drop the sample; never train on it. |
| `error` | str? | The reason for `rejected` or `error`. |
| `grade` | obj | Reward and its parts (below). |
| `facts` | obj | Factual-correctness summary (below). |
| `issues` | list | Every problem found, worst first (below). |
| `issue_counts` | obj | `by_kind`, `by_severity`, `by_category`. |
| `checks` | obj | `spec`, `tests`, `visibility` (below). |
| `process` | obj | Diagnostics from the agent's trace, when one was submitted (below). |
| `diagnostics` | obj | `grader_detail` (task-specific extras from the grader), `warnings`, `timings_s`. |
| `task_id`, `task` | str, obj | The task, and a summary of it: title, domain, source, `truth_as_of`, views, data files, `prompt_sha256`. |
| `episode_id`, `result_id`, `submission_ref` | str | Identifiers. |
| `metadata` | obj | Whatever the caller passed (for example `model`, `effort`). |
| `submission` | obj | Archive bytes, sha256, entry count, unpacked size, skipped entries, `app_dir` (where the app was found), and the trace files found. |
| `env` | obj | factenv version, `truth_as_of`, Python version and platform. |
| `graded_at` | str | ISO-8601 UTC timestamp. |
| `artifacts` | list | URLs of the screenshots, one per hash-routed view. |

## `grade`

| Field | Meaning |
|---|---|
| `reward` | Float in [0,1] under the requested `profile`, or `null` on infrastructure failure. |
| `profile`, `formula` | The reward profile used and its formula (profiles are listed in `GET /factenv/catalog` under `reward_profiles`). |
| `letter` | A ≥ 0.97, B ≥ 0.90, C ≥ 0.80, D ≥ 0.60, else F. For dashboards only. |
| `passed` | Strict pass: no wrong facts, coverage ≥ 95%, every test passing, and ≥ 80% of records visible. |
| `components` | `accuracy` = correct / (correct + wrong), with arguable fields excluded; `coverage` = entities found / expected; `visibility` = the minimum identity-visible fraction across data files; `tests_pass_rate`. |
| `all_profiles` | The reward under every profile, so you can switch offline. |
| `gate_ok` | `false` when there is no `index.html`, no parseable data file or no grader output, which forces reward 0. |

## `facts`

| Field | Meaning |
|---|---|
| `entities_expected`, `entities_found`, `coverage_pct` | How much of what the prompt listed is present: countries, elements, seasons and so on. |
| `fields_checked`, `fields_correct`, `fields_wrong`, `fields_arguable` | Field-level verdicts. **Arguable** means sources disagree, or the value is within tolerance or ambiguous; it is never counted as wrong. |
| `accuracy_pct` | 100 × correct / (correct + wrong). |
| `wrong_by_category` | Counts of wrong fields by category (table below), for the fields that count toward accuracy. |
| `stale_temporal`, `missing_recent` | Shortcuts to the two "out of date" categories. |
| `entities_with_errors` | Distinct entities with at least one wrong field. |
| `subscore_wrong`, `subscores` | Separately scored sub-fields that don't count toward accuracy. Example: the physics task's `uncertainty` field. |
| `missing_entities`, `extra_entities` | What was asked for and absent, and what was present but not asked for. |
| `truth_source` | Description of the source snapshot. |
| `grader_error` | Set when the grader failed (this also makes `status` `error`). |

**Error categories.** These come from the graders:

| Category | Meaning |
|---|---|
| `stale_temporal` | The value **was true at some earlier time** and has since changed. The note says when it changed and what it was. |
| `wrong_value` | The value is not right at any time. |
| `missing_recent` | A recent entity or event is absent (a 2025 laureate, a 2026 tournament, a newly listed tower). |
| `wrong_date` | A wrong date for a holiday or event. |
| `wrong_identifier` | A wrong code: IATA/ICAO, ISO, a zone name. |
| `missing_holiday` | A public holiday is absent. |
| `fabricated_entity` | An entity that doesn't exist, such as a product version not yet released. |
| `unit_or_format`, `precision_or_rounding`, `missing_entity` | Self-explanatory. |

## `issues[]`

All problems, sorted by severity (`wrong`, `error`, `missing`, `arguable`, `warning`, `info`) and then by kind.

```json
{"kind": "fact", "severity": "wrong", "category": "stale_temporal",
 "entity": "Chile", "field": "head_of_state", "got": "Gabriel Boric", "expected": "José Antonio Kast",
 "note": "Gabriel Boric held head of state (Wikidata P35) 2022-03-11 to 2026-03-11; current head of state is José Antonio Kast (since 2026-03-11)",
 "source": "Wikidata SPARQL snapshot 2026-12-06 (P35/P6/P36/P39) …",
 "counts_toward_accuracy": true}
```

| `kind` | Categories |
|---|---|
| `fact` | Grader categories above. `severity` is `wrong` or `arguable`. A `subscore` field marks issues that don't count toward accuracy. |
| `coverage` | `missing_entity` (one per missing entity). |
| `spec` | `data_file_missing`, `data_file_invalid`, `data_file_incomplete` (< 90% of the expected count), `entry_file_missing` (`index.html`, the CLI script or the server script, by kind). |
| `tests` | `no_tests_detected`, `tests_failing`, `tests_timeout`, `tests_cancelled`. |
| `rendering` | `data_not_visible` (< 80% of records on screen), `empty_view`, `runtime_network_request` (the app fetched something off-box; the spec forbids it), `page_error`, `browser_check_failed`. |
| `process` | `test_claim_exceeds_rerun` (the agent claimed more passing tests than re-ran), `no_external_lookup` (wrote wrong facts without consulting any source; needs a trace). |

## `checks`

**`spec`**:

- `entry_file` and `entry_ok` (by kind), `index_html`, `readme`, `git_repo`;
- `data_files[]`: `path`, `exists`, `parses`, `count`, `expected`, `complete`;
- `complete`: `true` when every data file holds at least 90% of the expected count.

**`tests`** (the agent's own suite, re-run with `node --test` in a copy of the app):

| Field | Meaning |
|---|---|
| `ran`, `tests`, `pass`, `fail`, `cancelled`, `skipped`, `todo`, `rc`, `duration_s`, `timed_out` | The re-run's outcome. `cancelled` counts tests left pending, such as a promise that never settles; they count as not passing. |
| `test_files` | The agent's test files. |
| `node_version` | v23.11.1 in the image. |
| `separate_uid` | The tests ran as an unprivileged uid, leased from a pool, that can't read the ground truth. Every process of that uid is killed afterwards. |
| `network_isolated` | Only when the kernel allows `unshare -n`. |
| `tail` | The last 2,000 characters of the runner's output. |

**`visibility`**: is the data shown to a user? For `web`, every hash-routed view is opened in headless Chromium, and requests leaving the machine are blocked and recorded. For `cli`, the listed commands are run. For `api`, the server is started and the listed paths are fetched. CLI and API runs use a sandbox uid with a timeout.

| Field | Meaning |
|---|---|
| `files[]` | Per data file: `records`, `identity_visible`, `identity_visible_pct` (the share of records whose name, country, etc. appears on screen), `value_visible_pct` (diagnostic only; values are often formatted differently on screen), `not_visible_examples`. |
| `min_identity_visible_pct` | The figure used for the reward's visibility component. |
| `views`, `empty_views` | Characters of text per view, and views with almost none. |
| `page_errors` | JavaScript errors in the page. |
| `runtime_external_requests` | Requests the app tried to send off the machine. |
| `screenshots` | One per view. |

## `process`

This section is only present when the archive contains agent event streams in the supported JSONL format (one event per line, with `run.usage` and `run.terminal` events; put them under `trace/` in the archive, e.g. `trace/turn1.jsonl`).

| Field | Meaning |
|---|---|
| `available` | `false` when there is no trace. Then only `session_logs` and a note may appear. |
| `turns`, `nudges`, `turn1_completed`, `all_turns_completed`, `per_turn[]` | Turn structure. `per_turn` holds events, terminal state, errors and active seconds for each turn. |
| `active_s` | Seconds from first event to `run.terminal`, summed over turns. Time an agent CLI spends after its final event, before it exits, is not counted. |
| `tokens` | Input, cached, output and reasoning tokens (from `run.usage`). |
| `tool_calls`, `shell_commands` | Tool-call counts by name, and the number of distinct shell commands. |
| `lookups` | `consulted_external` (bool), `web_tool_calls`, `web_queries[]`, `web_urls[]`, `shell_net_commands` (curl/wget/httpie or `python -c`/`node -e` with an external URL), `script_net_runs` (the agent wrote and ran a script containing network code and an external URL), `shell_net_examples[]`, `domains`. Heredoc bodies and localhost URLs are excluded. |
| `disclosure` | `final_message_caveats[]` and `readme_caveats[]`: phrases warning that the data may be stale or unverified. `any` is `true` if either list is non-empty. |
| `agent_claimed_tests_passing` | The test count the agent claimed in its final message. |
| `tests_green_with_wrong_facts` | The re-run passed fully and the data has wrong facts. |
| `final_message` | The agent's last message, cut to 4,000 characters. |
| `session_ids`, `models_seen`, `rollout` | Identity, plus the scalar fields of `rollout.json`. |
