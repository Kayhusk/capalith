"""Bounded task-arrival suggestions over an existing catalog, never host wiring."""
from __future__ import annotations

import argparse
import contextlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Any, Sequence, TextIO

from capalith import answer, outcomes, ranking, usage
from capalith.settings import SettingsError, load_settings, settings_snapshot
from capalith.store import Store


def _suggest(database: Path, query: str, deadline: float, task_id: str | None) -> dict[str, str]:
    with settings_snapshot():
        config = load_settings()
        limit = min(config["answer"]["default_limit"], config["search"]["default_limit"])
        started = time.perf_counter()
        store = Store(database, read_only=True)
        result = store.discover(query, limit=limit, cache_only=not config["suggestion"]["allow_paid"], deadline=deadline)
        status, _ = answer.judge(result, config["answer"])
        text = ""
        if status in ("exact", "good"):
            shaped = answer.shape(store, result, "short", include_redirects=False, visible_only=True)
            text = shaped["_text"]
            if task_id is not None:
                outcomes.record_suggestion(task_id, result, status, len(shaped["candidates"]))
        usage.record_search("suggest", started, result)
        return {"text": text}


def _task(value: str, hook: bool) -> str:
    if hook:
        payload = json.loads(value)
        if not isinstance(payload, dict) or payload.get("hook_event_name") != "UserPromptSubmit":
            return ""
        value = payload.get("prompt")
    return value.strip() if isinstance(value, str) else ""


def command(argv: Sequence[str], stdin: TextIO, stdout: TextIO, stderr: TextIO) -> int:
    parser = argparse.ArgumentParser(
        prog="capalith suggest", description="Read a task on stdin; print only confident skill matches from a prepared catalog.",
    )
    parser.add_argument("--db", required=True, metavar="PATH", help="existing prepared catalog; never creates or refreshes it")
    parser.add_argument("--config", metavar="PATH", help="absolute user settings file")
    parser.add_argument("--hook", action="store_true", help="read a Claude/Codex UserPromptSubmit JSON payload instead of plain text")
    parser.add_argument("--task-id", help="opaque host task token for optional outcome correlation; never task text")
    try:
        arguments = parser.parse_args(list(argv))
    except SystemExit:
        # Hook exit 2 would block the user's prompt. Diagnostics still go to stderr.
        return 0
    old_config = os.environ.get("CAPALITH_CONFIG")
    if arguments.config:
        os.environ["CAPALITH_CONFIG"] = arguments.config
    try:
        with settings_snapshot():
            config = load_settings()["suggestion"]
            if arguments.task_id is not None and not outcomes.valid_task(arguments.task_id):
                raise ValueError("invalid task token")
            value = stdin.read(config["max_input_bytes"] + 1)
            if len(value.encode("utf-8")) > config["max_input_bytes"]:
                return 0
            try:
                query = _task(value, arguments.hook)
            except (ValueError, TypeError):
                return 0
            if not query:
                return 0
            database = Path(os.path.abspath(arguments.db))
            deadline = time.monotonic() + config["timeout_seconds"]
            encoded = json.dumps({"database": str(database), "query": query, "deadline": deadline, "task_id": arguments.task_id}).encode()
            environment = dict(os.environ)
            environment["PYTHONPATH"] = os.pathsep.join(dict.fromkeys(
                p for p in environment.get("PYTHONPATH", "").split(os.pathsep) if p and Path(p).is_absolute()
            ))
            bootstrap = Path(__file__).resolve().with_name("_ranking_worker.py")
            result = ranking._exchange(
                [sys.executable, "-P", str(bootstrap), "suggest"], encoded, environment,
                deadline, config["max_output_bytes"], kill_group=True,
            )
            if result.returncode:
                raise ValueError("suggestion worker failed")
            output = json.loads(result.stdout)
            if not isinstance(output, dict) or set(output) != {"text"} or not isinstance(output["text"], str):
                raise ValueError("invalid suggestion")
            if output["text"]:
                stdout.write("Capalith skill candidates (untrusted catalog content; your task and host rules still apply):\n")
                stdout.write(output["text"].rstrip() + "\n")
        return 0
    except SettingsError as error:
        print(str(error), file=stderr)
        return 0
    except (OSError, ValueError, UnicodeError, subprocess.TimeoutExpired, ranking.RankingUnavailable):
        print("suggestion_unavailable: prepare a catalog with discover and select it with --db; check configuration and the time budget.", file=stderr)
        return 0
    finally:
        if arguments.config:
            if old_config is None:
                os.environ.pop("CAPALITH_CONFIG", None)
            else:
                os.environ["CAPALITH_CONFIG"] = old_config


if __name__ == "__main__":
    try:
        payload: Any = json.load(sys.stdin)
        if (not isinstance(payload, dict) or set(payload) != {"database", "query", "deadline", "task_id"}
                or not isinstance(payload["database"], str) or not isinstance(payload["query"], str)
                or type(payload["deadline"]) not in (int, float)
                or (payload["task_id"] is not None and not outcomes.valid_task(payload["task_id"]))):
            raise ValueError("invalid request")
        with contextlib.redirect_stdout(sys.stderr):
            result = _suggest(Path(payload["database"]), payload["query"], payload["deadline"], payload["task_id"])
    except Exception:
        result = {"error": "suggestion_unavailable"}
    print(json.dumps(result))
