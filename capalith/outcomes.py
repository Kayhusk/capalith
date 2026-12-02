"""Attested lifecycle observations over the optional local usage log. No host actions or inference."""
from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import math
import os
import re
from typing import Any, Sequence, TextIO

from capalith import usage
from capalith.settings import SettingsError, load_settings, settings_snapshot

_TOKEN = re.compile(r"[0-9a-f]{32}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_COMMIT = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_TIME = "%Y-%m-%dT%H:%M:%SZ"
_FIELDS = {
    "task": {"started_at"}, "shown": {"suggestion_id"}, "opened": {"suggestion_id", "skill_ref"},
    "reviewed": {"suggestion_id", "skill_ref", "revision", "verdict", "fit", "candidate_sha", "review_sha"},
    "suggested": {"suggestion_id", "skills", "status", "path", "confidence"},
}


def valid_task(value: object) -> bool:
    return isinstance(value, str) and _TOKEN.fullmatch(value) is not None


def _digest(value: object) -> bool:
    return isinstance(value, str) and _DIGEST.fullmatch(value) is not None


def _hash(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def _timestamp(value: Any) -> datetime:
    if not isinstance(value, str):
        raise ValueError("invalid event")
    parsed = datetime.strptime(value, _TIME).replace(tzinfo=timezone.utc)
    if parsed.strftime(_TIME) != value:
        raise ValueError("invalid event")
    return parsed


def validate(value: Any, *, internal: bool = False) -> dict[str, Any]:
    if not isinstance(value, dict) or type(value.get("v")) is not int or value["v"] != 1:
        raise ValueError("invalid event")
    event = value.get("event")
    if (not isinstance(event, str) or event not in _FIELDS or (event == "suggested" and not internal)
            or set(value) != {"v", "event", "task_id"} | _FIELDS[event] or not valid_task(value.get("task_id"))):
        raise ValueError("invalid event")
    for key in ("suggestion_id", "skill_ref", "review_sha"):
        if key in value and not _digest(value[key]):
            raise ValueError("invalid event")
    if event == "task":
        _timestamp(value["started_at"])
    if event == "reviewed":
        if (type(value["revision"]) is not int or value["revision"] < 1
                or value["verdict"] not in ("pass", "fail") or value["fit"] not in ("yes", "no", "unknown")
                or not isinstance(value["candidate_sha"], str) or not _COMMIT.fullmatch(value["candidate_sha"])):
            raise ValueError("invalid event")
    if event == "suggested":
        confidence = value["confidence"]
        if (value["status"] not in ("exact", "good") or value["path"] not in ("ai", "free")
                or not isinstance(value["skills"], list) or not value["skills"]
                or not all(_digest(skill) for skill in value["skills"])
                or len(set(value["skills"])) != len(value["skills"])
                or not isinstance(confidence, dict) or set(confidence) != {"first", "fits", "semantic"}):
            raise ValueError("invalid event")
        for key, number in confidence.items():
            if number is not None and (type(number) not in (int, float) or not math.isfinite(number)
                                       or not (-1 if key == "semantic" else 0) <= number <= 1):
                raise ValueError("invalid event")
        identity = {k: v for k, v in value.items() if k not in ("suggestion_id", "event", "v")}
        if value["suggestion_id"] != _hash(identity):
            raise ValueError("invalid event")
    return value


def record(value: Any, *, internal: bool = False) -> dict[str, Any]:
    payload = validate(value, internal=internal)
    identity = _hash(payload)
    if not usage.enabled():
        return {"recorded": False, "event_id": identity, "reason": "disabled"}
    saved = usage.append_event({**payload, "event_id": identity})
    return {"recorded": saved, "event_id": identity, "reason": "recorded" if saved else "unavailable"}


def record_suggestion(task_id: str, result: dict[str, Any], status: str, count: int) -> tuple[int, dict[str, Any] | None]:
    """Return the unsaved count and an acknowledged correlation receipt; never fail the hint."""
    try:
        if not usage.enabled() or count == 0:
            return 0, None
        candidates = result["candidates"][:count]
        first = candidates[0].get("score", {})
        none = result.get("ranking", {}).get("none_probability")
        identity = {"task_id": task_id, "skills": [_hash([c["artifact_id"], c["content_digest"]]) for c in candidates],
                    "status": status, "path": result.get("ranking", {}).get("path", "free"),
                    "confidence": {"first": first.get("ai_relevance"), "fits": 1 - none if none is not None else None,
                                   "semantic": result.get("semantic", {}).get("best_similarity")}}
        suggestion_id = _hash(identity)
        saved = record({"v": 1, "event": "suggested", "suggestion_id": suggestion_id, **identity}, internal=True)
        if saved["recorded"]:
            return 0, {"task_id": task_id, "suggestion_id": suggestion_id, "skills": identity["skills"]}
        return int(saved["reason"] != "disabled"), None
    except Exception:
        # Report the lost observation across the worker boundary without writing to a failing log.
        return 1, None


def _read() -> tuple[list[dict[str, Any]], int, int]:
    entries: dict[tuple[str, str], dict[str, Any]] = {}
    invalid = duplicates = 0
    for line in usage.read_records():
        if isinstance(line, dict) and "event" not in line:
            continue  # Existing search rows never become tasks.
        try:
            if line is None or set(line) != {"t", "id", "event_id"} | {"v", "event", "task_id"} | _FIELDS.get(line.get("event"), set()):
                raise ValueError("invalid envelope")
            _timestamp(line["t"])
            if not isinstance(line["id"], str) or not re.fullmatch(r"[0-9a-f]{16}", line["id"]):
                raise ValueError("invalid install")
            payload = {k: v for k, v in line.items() if k not in ("t", "id", "event_id")}
            validate(payload, internal=True)
            if line["event_id"] != _hash(payload):
                raise ValueError("invalid identity")
            key = line["id"], line["event_id"]
            if key in entries:
                duplicates += 1
            else:
                entries[key] = line
        except (ValueError, TypeError, KeyError):
            invalid += 1
    return list(entries.values()), invalid, duplicates


def task_view(task_id: str) -> dict[str, Any]:
    if not valid_task(task_id):
        raise ValueError("invalid task")
    events, invalid, _ = _read()
    return {"task_id": task_id, "suggestions": [e for e in events if e["event"] == "suggested" and e["task_id"] == task_id],
            "invalid_lines": invalid}


def weekly(week: str | None = None) -> dict[str, Any]:
    now = datetime.now(timezone.utc).date()
    start = date.fromisoformat(week) if week is not None else now - timedelta(days=now.weekday())
    if start.weekday() != 0 or (week is not None and start.isoformat() != week):
        raise ValueError("week must be a Monday ISO date")
    end = start + timedelta(days=7)
    events, invalid, duplicates = _read()
    tasks: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for event in events:
        tasks.setdefault((event["id"], event["task_id"]), []).append(event)
    result: dict[str, Any] = {"week": start.isoformat(), "timezone": "UTC", "denominator": "observed_task_starts",
                              "observed_tasks": 0, "suggested_tasks": 0, "shown_tasks": 0, "opened_tasks": 0,
                              "reviewed_tasks": 0, "outcome_unknown_tasks": 0, "confirmed_fitting_tasks": 0,
                              "invalid_lines": invalid, "duplicate_events": duplicates, "orphan_events": 0,
                              "conflicting_tasks": 0, "coverage": "observed_only"}
    for rows in tasks.values():
        starts = {r["started_at"] for r in rows if r["event"] == "task"}
        if not starts:
            result["orphan_events"] += len(rows)
            continue
        if len(starts) != 1:
            result["conflicting_tasks"] += 1
            continue
        if not start <= _timestamp(next(iter(starts))).date() < end:
            continue
        result["observed_tasks"] += 1
        suggested = {r["suggestion_id"]: r for r in rows if r["event"] == "suggested"}
        shown = {r["suggestion_id"] for r in rows if r["event"] == "shown" and r["suggestion_id"] in suggested}
        opened = {(r["suggestion_id"], r["skill_ref"]) for r in rows if r["event"] == "opened"
                  and r["suggestion_id"] in shown and r["skill_ref"] in suggested[r["suggestion_id"]]["skills"]}
        reviews = [r for r in rows if r["event"] == "reviewed"]
        latest = max((r["revision"] for r in reviews), default=None)
        current = [r for r in reviews if r["revision"] == latest]
        candidates = {r["candidate_sha"] for r in current}
        confirmed = False
        conflicting = len(candidates) > 1
        decided = bool(opened)
        has_review = False
        for pair in opened:
            matched = [r for r in current if (r["suggestion_id"], r["skill_ref"]) == pair]
            outcomes = {(r["verdict"], r["fit"]) for r in matched}
            conflicting |= len(outcomes) > 1
            has_review |= bool(matched)
            decided &= len(outcomes) == 1 and next(iter(outcomes))[1] != "unknown"
            confirmed |= outcomes == {("pass", "yes")}
        result["suggested_tasks"] += bool(suggested)
        result["shown_tasks"] += bool(shown)
        result["opened_tasks"] += bool(opened)
        result["reviewed_tasks"] += has_review
        result["outcome_unknown_tasks"] += conflicting or (not confirmed and not decided)
        result["confirmed_fitting_tasks"] += confirmed and not conflicting
        result["conflicting_tasks"] += conflicting
        for r in rows:
            if r["event"] in ("shown", "opened", "reviewed") and (r["suggestion_id"] not in suggested
                    or ("skill_ref" in r and r["skill_ref"] not in suggested[r["suggestion_id"]]["skills"])):
                result["orphan_events"] += 1
    total = result["observed_tasks"]
    result["confirmed_fitting_rate"] = result["confirmed_fitting_tasks"] / total if total else None
    return result


def command(argv: Sequence[str], stdin: TextIO, stdout: TextIO, stderr: TextIO) -> int:
    parser = argparse.ArgumentParser(prog="capalith usage")
    parser.add_argument("operation", choices=("record", "task", "weekly"))
    parser.add_argument("task_id", nargs="?")
    parser.add_argument("--week")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--config")
    arguments = parser.parse_args(argv)
    previous = os.environ.get("CAPALITH_CONFIG")
    if arguments.config:
        os.environ["CAPALITH_CONFIG"] = arguments.config
    try:
        with settings_snapshot():
            config = load_settings()
            if ((arguments.task_id is not None and arguments.operation != "task")
                    or (arguments.week is not None and arguments.operation != "weekly")):
                raise ValueError("invalid operation arguments")
            if arguments.operation == "record":
                value = stdin.read(config["usage"]["max_event_bytes"] + 1)
                if len(value.encode()) > config["usage"]["max_event_bytes"]:
                    raise ValueError("invalid event")
                result = record(usage.decode_record(value))
                code = 0 if result["recorded"] or result["reason"] == "disabled" else 1
            elif arguments.operation == "task":
                result, code = task_view(arguments.task_id), 0
            else:
                result, code = weekly(arguments.week), 0
            if arguments.operation == "weekly" and not arguments.json:
                numerator, total = result["confirmed_fitting_tasks"], result["observed_tasks"]
                stdout.write(f"UTC week {result['week']}: confirmed fitting-skill tasks {numerator} / observed tasks {total}\n"
                             f"Outcome unknown {result['outcome_unknown_tasks']}; invalid lines {result['invalid_lines']}; "
                             f"orphan events {result['orphan_events']}; conflicting tasks {result['conflicting_tasks']}. "
                             "Observed records only; missing or expired instrumentation is unknown.\n")
            else:
                stdout.write(json.dumps(result, sort_keys=True, separators=(",", ":")) + "\n")
            return code
    except (ValueError, TypeError, SettingsError):
        print("outcome_invalid: check the versioned event, task token, week and trusted settings.", file=stderr)
        return 2
    except OSError:
        print("outcome_unavailable: check the private usage log.", file=stderr)
        return 1
    finally:
        if arguments.config:
            if previous is None:
                os.environ.pop("CAPALITH_CONFIG", None)
            else:
                os.environ["CAPALITH_CONFIG"] = previous
