"""Response types. Each is a dict (the exact JSON the service returned) with typed convenience properties, so nothing
in the payload is hidden and new server fields need no SDK release."""
from __future__ import annotations

from typing import Any, Dict, List, Optional


class _Obj(dict):
    def __repr__(self) -> str:  # short, readable reprs in notebooks
        keys = ", ".join(f"{k}={self.get(k)!r}" for k in self._repr_keys if k in self)
        return f"{type(self).__name__}({keys})"

    _repr_keys: tuple = ()


class Task(_Obj):
    """One task from the catalog."""
    _repr_keys = ("task_id", "kind", "title")

    @property
    def task_id(self) -> str:
        return self["task_id"]

    @property
    def title(self) -> str:
        return self.get("title", "")

    @property
    def kind(self) -> str:
        """'web', 'cli' or 'api' (static tasks are 'web')."""
        return self.get("kind", "web")

    @property
    def prompt(self) -> Optional[str]:
        """Present when the catalog was fetched with include_prompts=True."""
        return self.get("prompt")

    @property
    def data_files(self) -> List[Dict[str, Any]]:
        return self.get("data_files", [])


class Episode(_Obj):
    """The observation returned by reset(): what to give the agent and how to submit."""
    _repr_keys = ("episode_id", "task_id")

    @property
    def episode_id(self) -> str:
        return self["episode_id"]

    @property
    def task_id(self) -> str:
        return self["task_id"]

    @property
    def prompt(self) -> str:
        """The exact prompt to give the coding agent, in an empty working directory."""
        return self["prompt"]

    @property
    def nudge(self) -> str:
        """The fixed follow-up message to send if the agent stops before finishing."""
        return self.get("nudge", "")

    @property
    def data_files(self) -> List[Dict[str, Any]]:
        return self.get("data_files", [])


class Result(_Obj):
    """A grading result (docs/RESULT_SCHEMA.md). status is 'queued', 'running', 'graded', 'rejected' or 'error'."""
    _repr_keys = ("result_id", "task_id", "status", "reward")

    @property
    def result_id(self) -> Optional[str]:
        return self.get("result_id")

    @property
    def status(self) -> str:
        return self.get("status", "")

    @property
    def done(self) -> bool:
        return self.status not in ("queued", "running")

    @property
    def grade(self) -> Dict[str, Any]:
        return self.get("grade") or {}

    @property
    def reward(self) -> Optional[float]:
        """In [0, 1]. None when the service failed (infra_failure): retry, don't train on it."""
        return self.grade.get("reward")

    @property
    def passed(self) -> bool:
        return bool(self.grade.get("passed"))

    @property
    def infra_failure(self) -> bool:
        return bool(self.get("infra_failure"))

    @property
    def facts(self) -> Dict[str, Any]:
        return self.get("facts") or {}

    @property
    def issues(self) -> List[Dict[str, Any]]:
        return self.get("issues") or []


class Batch(_Obj):
    """Batch status from GET /factenv/batches/{id}."""
    _repr_keys = ("batch_id", "n", "done", "status_counts")

    @property
    def batch_id(self) -> str:
        return self["batch_id"]

    @property
    def done(self) -> bool:
        return bool(self.get("done"))

    @property
    def entries(self) -> List[Dict[str, Any]]:
        """Per-item status and reward (the JSON "items" list; named so as not to shadow dict.items)."""
        return self.get("items", [])

    @property
    def aggregate(self) -> Optional[Dict[str, Any]]:
        return self.get("aggregate")
