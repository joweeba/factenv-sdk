"""`factenv` command line. Reads FACTENV_URL and FACTENV_TOKEN unless --url/--token are given.

  factenv health
  factenv tasks [--split dynamic]
  factenv prompt vat-invoice-builder
  factenv grade vat-invoice-builder ./build            # directory or .tar.gz; prints the result JSON
  factenv batch build1.tar.gz build2.tar.gz --task vat-invoice-builder --out results.jsonl
  factenv result res_0123...
"""
from __future__ import annotations

import argparse
import json
import os
import sys

from . import FactEnv, FactEnvError


def _print(obj) -> None:
    print(json.dumps(obj, indent=1, ensure_ascii=False))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="factenv", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", help="service URL (default $FACTENV_URL)")
    ap.add_argument("--token", help="bearer token (default $FACTENV_TOKEN; prefer the env var, so it stays out of shell history)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("health")
    p = sub.add_parser("tasks"); p.add_argument("--split")
    p = sub.add_parser("prompt"); p.add_argument("task_id")
    p = sub.add_parser("grade"); p.add_argument("task_id"); p.add_argument("submission")
    p.add_argument("--profile", default="default"); p.add_argument("--metadata", default="{}")
    p.add_argument("--no-browser", action="store_true"); p.add_argument("--no-tests", action="store_true")
    p.add_argument("--summary", action="store_true", help="print only grade, facts and issue counts")
    p = sub.add_parser("batch"); p.add_argument("submissions", nargs="+")
    p.add_argument("--task", help="task_id for every item (default: the '<task_id>__' prefix of each file name)")
    p.add_argument("--profile", default="default"); p.add_argument("--out", help="write every full result here (JSONL)")
    p.add_argument("--no-wait", action="store_true")
    p = sub.add_parser("result"); p.add_argument("result_id")
    a = ap.parse_args(argv)
    try:
        env = FactEnv(a.url, a.token)
        if a.cmd == "health":
            _print(env.health())
        elif a.cmd == "tasks":
            for t in env.tasks(a.split):
                print(f"{t.task_id:44s} {t.kind:4s} {t.title}")
        elif a.cmd == "prompt":
            print(env.reset(a.task_id).prompt)
        elif a.cmd == "grade":
            r = env.grade(a.submission, task_id=a.task_id, reward_profile=a.profile, metadata=json.loads(a.metadata),
                          browser=not a.no_browser, run_tests=not a.no_tests)
            _print({"result_id": r.result_id, "grade": r.grade, "facts": r.facts, "issue_counts": r.get("issue_counts")}
                   if a.summary else r)
        elif a.cmd == "batch":
            items = [{"submission": s, "task_id": a.task or os.path.basename(s.rstrip("/")).split("__")[0]} for s in a.submissions]
            b = env.submit_batch(items, reward_profile=a.profile)
            print(f"batch {b.batch_id}: {b['n']} items", file=sys.stderr)
            if a.no_wait:
                _print(b)
                return 0
            done = env.wait_batch(b.batch_id, on_progress=lambda s: print(f"  {s.get('status_counts')}", file=sys.stderr))
            if a.out:
                with open(a.out, "w", encoding="utf-8") as f:
                    for r in env.batch_results(b.batch_id):
                        f.write(json.dumps(r, ensure_ascii=False) + "\n")
            _print(done.aggregate or done)
        elif a.cmd == "result":
            _print(env.result(a.result_id))
    except (FactEnvError, ValueError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
