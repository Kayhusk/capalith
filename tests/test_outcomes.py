from __future__ import annotations

from tests.helpers import isolated_environment

import concurrent.futures
from datetime import datetime, timedelta, timezone
from capalith import filesystem as fcntl
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from capalith.intake import scan_local_source
from capalith.store import Store
from tests.helpers import make_skill

ROOT = Path(__file__).resolve().parents[1]
TASK = "1" * 32
PROOF = "a" * 64
CANDIDATE = "b" * 40


class OutcomeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.config = self.root / "settings.toml"
        self.configure(True)
        self.environment = isolated_environment({"PATH": os.environ["PATH"], "HOME": str(self.root),
                            "CAPALITH_CONFIG": str(self.config), "XDG_DATA_HOME": str(self.root / "data"),
                            "XDG_CONFIG_HOME": str(self.root / "config"), "XDG_CACHE_HOME": str(self.root / "cache")})
        make_skill(self.root / "skills", "outcome-fixture")
        self.database = self.root / "catalog.sqlite3"
        store = Store(self.database)
        store.initialize()
        source = store.add_local_source(self.root / "skills")
        scan_local_source(store, source.id)
        now = datetime.now(timezone.utc)
        self.week = (now.date() - timedelta(days=now.weekday())).isoformat()
        self.started = self.week + "T12:00:00Z"

    def configure(self, enabled, extra=""):
        self.config.write_text(f'[semantic]\nenabled=false\n[usage]\nenabled={str(enabled).lower()}\n' + extra)
        self.config.chmod(0o600)

    def command(self, *args, payload=None):
        return subprocess.run([sys.executable, "-m", "capalith", *args],
                              input=json.dumps(payload) if isinstance(payload, dict) else payload,
                              text=True, encoding="utf-8", errors="strict", capture_output=True, cwd=ROOT, env=self.environment, timeout=10)

    def record(self, event, **fields):
        payload = {"v": 1, "event": event, "task_id": TASK, **fields}
        result = self.command("usage", "record", payload=payload)
        self.assertEqual(0, result.returncode, result.stderr)
        return json.loads(result.stdout), payload

    def task(self):
        return self.record("task", started_at=self.started)

    def suggestion(self):
        result = self.command("suggest", "--db", str(self.database), "--task-id", TASK, payload="outcome-fixture")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("exact:", result.stdout)
        self.assertNotIn(TASK, result.stdout)
        view = self.command("usage", "task", TASK)
        self.assertEqual(0, view.returncode, view.stderr)
        suggestions = json.loads(view.stdout)["suggestions"]
        self.assertEqual(1, len(suggestions))
        suggestion = suggestions[0]
        return {"suggestion_id": suggestion["suggestion_id"]}, suggestion["skills"][0]

    def report(self):
        result = self.command("usage", "weekly", "--week", self.week, "--json")
        self.assertEqual(0, result.returncode, result.stderr)
        return json.loads(result.stdout)

    def review(self, suggestion, skill, **changes):
        fields = {**suggestion, "skill_ref": skill, "revision": 1, "verdict": "pass", "fit": "yes",
                  "candidate_sha": CANDIDATE, "review_sha": PROOF, **changes}
        return self.record("reviewed", **fields)

    def chain(self):
        self.task()
        suggestion, skill = self.suggestion()
        self.record("shown", **suggestion)
        self.record("opened", **suggestion, skill_ref=skill)
        self.review(suggestion, skill)
        return suggestion, skill

    def test_empty_week_is_unknown_not_zero_percent(self):
        result = self.report()
        self.assertEqual(0, result["observed_tasks"])
        self.assertIsNone(result["confirmed_fitting_rate"])

    def test_weekly_number_requires_the_attested_full_chain(self):
        self.task()
        suggestion, skill = self.suggestion()
        self.assertEqual((1, 0), (self.report()["observed_tasks"], self.report()["confirmed_fitting_tasks"]))
        self.record("shown", **suggestion)
        self.record("opened", **suggestion, skill_ref=skill)
        self.assertEqual(0, self.report()["confirmed_fitting_tasks"])
        self.review(suggestion, skill)
        result = self.report()
        self.assertEqual((1, 1, 1.0), (result["observed_tasks"], result["confirmed_fitting_tasks"], result["confirmed_fitting_rate"]))
        self.assertEqual("observed_task_starts", result["denominator"])
        daily = json.loads(self.command("usage", "--json").stdout)
        self.assertEqual(1, sum(day["searches"] for day in daily["days"]))

    def test_replay_and_delivery_order_do_not_inflate_the_week(self):
        task = self.task()[1]
        suggestion, skill = self.suggestion()
        reviewed = self.review(suggestion, skill)[1]
        opened = self.record("opened", **suggestion, skill_ref=skill)[1]
        self.assertEqual(0, self.report()["confirmed_fitting_tasks"], "showing is attested, never inferred")
        shown = self.record("shown", **suggestion)[1]
        for payload in (reviewed, task, shown, opened, reviewed):
            result = self.command("usage", "record", payload=payload)
            self.assertEqual(0, result.returncode, result.stderr)
        result = self.report()
        self.assertEqual((1, 1), (result["observed_tasks"], result["confirmed_fitting_tasks"]))
        self.assertGreater(result["duplicate_events"], 0)

    def test_suggestion_without_task_start_cannot_invent_a_denominator(self):
        suggestion, skill = self.suggestion()
        self.record("shown", **suggestion)
        self.record("opened", **suggestion, skill_ref=skill)
        self.review(suggestion, skill)
        result = self.report()
        self.assertEqual((0, 0), (result["observed_tasks"], result["confirmed_fitting_tasks"]))
        self.assertGreater(result["orphan_events"], 0)

    def test_strict_public_events_reject_text_and_generated_claims(self):
        base = {"v": 1, "event": "task", "task_id": TASK, "started_at": self.started}
        for payload in ({**base, "query": "sensitive-task"}, {**base, "v": 2}, {**base, "task_id": "not-opaque"},
                        {**base, "started_at": "yesterday"}, {**base, "event": "suggested"},
                        {**base, "v": True}):
            with self.subTest(payload=payload):
                result = self.command("usage", "record", payload=payload)
                self.assertEqual(2, result.returncode)
                self.assertNotIn("sensitive-task", result.stderr + result.stdout)
        self.assertFalse((self.root / "data/capalith/usage").exists())

    def test_no_task_text_paths_names_or_account_metadata_in_outcomes(self):
        self.chain()
        records = [json.loads(line) for line in (self.root / "data/capalith/usage/usage.jsonl").read_text().splitlines()]
        outcomes = [r for r in records if "event" in r]
        self.assertEqual({"task", "suggested", "shown", "opened", "reviewed"}, {r["event"] for r in outcomes})
        serialized = json.dumps(outcomes)
        for forbidden in ("outcome-fixture", str(self.root), "SKILL.md", "session_id", "prompt", "query"):
            self.assertNotIn(forbidden, serialized)

    def test_disabled_logging_leaves_no_lifecycle_trace(self):
        self.configure(False)
        receipt, _ = self.task()
        self.assertEqual((False, "disabled"), (receipt["recorded"], receipt["reason"]))
        result = self.command("suggest", "--db", str(self.database), "--task-id", TASK, payload="outcome-fixture")
        self.assertIn("exact:", result.stdout)
        self.assertFalse((self.root / "data/capalith/usage").exists())

    def test_concurrent_replay_counts_one_task(self):
        payload = {"v": 1, "event": "task", "task_id": TASK, "started_at": self.started}
        self.task()
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            results = list(pool.map(lambda _: self.command("usage", "record", payload=payload), range(6)))
        self.assertTrue(all(r.returncode == 0 for r in results))
        self.assertEqual(1, self.report()["observed_tasks"])

    def test_busy_log_reports_an_unconfirmed_write_without_waiting(self):
        self.task()
        descriptor = os.open(self.root / "data/capalith/usage/usage.lock", os.O_RDWR)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = self.command("usage", "record", payload={"v": 1, "event": "task", "task_id": "2" * 32, "started_at": self.started})
            self.assertEqual(1, result.returncode)
            self.assertEqual(False, json.loads(result.stdout)["recorded"])
        finally:
            os.close(descriptor)
        replay = self.command("usage", "record", payload={"v": 1, "event": "task", "task_id": "2" * 32, "started_at": self.started})
        self.assertEqual(0, replay.returncode, replay.stderr)
        self.assertEqual(json.loads(result.stdout)["event_id"], json.loads(replay.stdout)["event_id"])
        self.assertEqual(2, self.report()["observed_tasks"])

    def test_bad_lines_are_reported_and_do_not_become_tasks(self):
        self.task()
        with (self.root / "data/capalith/usage/usage.jsonl").open("a") as log:
            log.write('{"event":"task","prompt":"private"}\nnot json\n')
        report = self.report()
        self.assertEqual(1, report["observed_tasks"])
        self.assertEqual(2, report["invalid_lines"])

    def test_latest_review_revision_wins_independently_of_arrival_order(self):
        self.task()
        suggestion, skill = self.suggestion()
        self.record("shown", **suggestion)
        self.record("opened", **suggestion, skill_ref=skill)
        self.review(suggestion, skill, verdict="fail")
        self.assertEqual(0, self.report()["confirmed_fitting_tasks"])
        self.review(suggestion, skill, revision=2, candidate_sha="c" * 40, review_sha="d" * 64)
        self.review(suggestion, skill, verdict="fail")
        self.assertEqual(1, self.report()["confirmed_fitting_tasks"])
        self.review(suggestion, skill, revision=2, candidate_sha="c" * 40, fit="no", review_sha="e" * 64)
        self.assertEqual((0, 1), (self.report()["confirmed_fitting_tasks"], self.report()["conflicting_tasks"]))

    def test_pass_alone_never_attests_fit_and_a_foreign_skill_cannot_join(self):
        self.task()
        suggestion, skill = self.suggestion()
        self.record("shown", **suggestion)
        self.record("opened", **suggestion, skill_ref=skill)
        self.review(suggestion, skill, fit="unknown")
        self.assertEqual((0, 1), (self.report()["confirmed_fitting_tasks"], self.report()["outcome_unknown_tasks"]))
        self.review(suggestion, "f" * 64, revision=2)
        self.assertEqual(0, self.report()["confirmed_fitting_tasks"])
        self.assertGreater(self.report()["orphan_events"], 0)

    def test_original_start_week_is_used_for_delayed_review(self):
        previous = datetime.strptime(self.week, "%Y-%m-%d") - timedelta(days=7)
        self.started = previous.strftime("%Y-%m-%dT12:00:00Z")
        self.chain()
        self.assertEqual(0, self.report()["observed_tasks"])
        self.week = previous.strftime("%Y-%m-%d")
        self.assertEqual((1, 1), (self.report()["observed_tasks"], self.report()["confirmed_fitting_tasks"]))

    def test_conflicting_task_starts_are_unknown_instead_of_two_tasks(self):
        self.task()
        self.record("task", started_at=self.week + "T13:00:00Z")
        result = self.report()
        self.assertEqual((0, 1), (result["observed_tasks"], result["conflicting_tasks"]))
        self.assertIsNone(result["confirmed_fitting_rate"])

    def test_uncertain_or_hidden_candidates_never_create_generated_suggestions(self):
        self.task()
        for query, extra in (("a completely different task", ""), ("outcome-fixture", "[answer]\nmax_chars=1\n")):
            with self.subTest(query=query):
                self.configure(True, extra)
                result = self.command("suggest", "--db", str(self.database), "--task-id", TASK, payload=query)
                self.assertEqual(0, result.returncode, result.stderr)
                view = json.loads(self.command("usage", "task", TASK).stdout)
                self.assertEqual([], view["suggestions"])

    def test_input_cap_and_week_validation_do_not_echo_values(self):
        self.configure(True, "max_event_bytes=64\n")
        result = self.command("usage", "record", payload="private-needle" * 100)
        self.assertEqual(2, result.returncode)
        self.assertNotIn("private-needle", result.stderr + result.stdout)
        result = self.command("usage", "weekly", "--week", "2026-12-01")
        self.assertEqual(2, result.returncode)

    def test_expired_task_evidence_is_not_reconstructed_from_a_later_open(self):
        self.task()
        suggestion, skill = self.suggestion()
        log = self.root / "data/capalith/usage/usage.jsonl"
        rows = [json.loads(line) for line in log.read_text().splitlines()]
        for row in rows:
            row["t"] = "2000-01-01T00:00:00Z"
        log.write_text("".join(json.dumps(row, separators=(",", ":")) + "\n" for row in rows))
        self.record("opened", **suggestion, skill_ref=skill)
        result = self.report()
        self.assertEqual((0, 0), (result["observed_tasks"], result["confirmed_fitting_tasks"]))
        self.assertGreater(result["orphan_events"], 0)

    def test_duplicate_json_keys_are_not_ambiguous_attestations(self):
        payload = '{"v":2,"v":1,"event":"task","task_id":"' + TASK + '","started_at":"' + self.started + '"}'
        result = self.command("usage", "record", payload=payload)
        self.assertEqual(2, result.returncode)
        self.assertFalse((self.root / "data/capalith/usage").exists())

    def test_identical_suggestion_replay_keeps_its_correlation(self):
        self.task()
        first, skill = self.suggestion()
        second, repeated = self.suggestion()
        self.assertEqual((first, skill), (second, repeated))
        self.assertEqual(1, self.report()["suggested_tasks"])
        self.assertEqual(0, self.report()["shown_tasks"])

    def test_json_hint_receipt_correlates_each_saved_skill_version(self):
        self.task()
        plain = self.command("suggest", "--db", str(self.database), "--task-id", TASK, payload="outcome-fixture")

        def suggest():
            result = self.command("suggest", "--db", str(self.database), "--task-id", TASK,
                                  "--json", payload="outcome-fixture")
            self.assertEqual((0, ""), (result.returncode, result.stderr))
            view = json.loads(result.stdout)
            self.assertEqual({"v", "text", "receipt"}, set(view))
            self.assertEqual(1, view["v"])
            self.assertEqual(plain.stdout, view["text"])
            receipt = view["receipt"]
            self.assertEqual({"task_id", "suggestion_id", "skills"}, set(receipt))
            self.assertEqual(TASK, receipt["task_id"])
            self.assertRegex(receipt["suggestion_id"], r"^[0-9a-f]{64}$")
            self.assertEqual(1, len(receipt["skills"]))
            self.assertRegex(receipt["skills"][0], r"^[0-9a-f]{64}$")
            for private in (str(self.root), "outcome-fixture", "synthetic-private-credential"):
                self.assertNotIn(private, json.dumps(receipt))
            return receipt

        first = suggest()
        skill = self.root / "skills/outcome-fixture/SKILL.md"
        skill.write_text(skill.read_text() + "\nA synthetic-private-credential fixture revision.\n")
        store = Store(self.database)
        scan_local_source(store, store.list_sources()[0].id)
        second = suggest()
        self.assertNotEqual(first["suggestion_id"], second["suggestion_id"])
        self.assertNotEqual(first["skills"], second["skills"])
        self.assertEqual(second, suggest(), "identical retries keep the saved identity")
        observations = json.loads(self.command("usage", "task", TASK).stdout)["suggestions"]
        self.assertEqual(2, len(observations))
        for receipt in (first, second):
            saved = next(row for row in observations if row["suggestion_id"] == receipt["suggestion_id"])
            self.assertEqual(receipt["skills"], saved["skills"])
        self.assertEqual((0, 0), (self.report()["shown_tasks"], self.report()["opened_tasks"]))
        for receipt in (first, second):
            self.record("shown", suggestion_id=receipt["suggestion_id"])
            self.record("opened", suggestion_id=receipt["suggestion_id"], skill_ref=receipt["skills"][0])
        report = self.report()
        self.assertEqual((1, 1, 0, 0), (report["shown_tasks"], report["opened_tasks"],
                                      report["orphan_events"], report["confirmed_fitting_tasks"]))

    def test_json_receipt_is_absent_without_logging_or_a_task_token(self):
        for enabled, args in ((False, ["--task-id", TASK]), (True, [])):
            with self.subTest(logging=enabled, task_token=bool(args)):
                self.configure(enabled)
                plain = self.command("suggest", "--db", str(self.database), *args, payload="outcome-fixture")
                result = self.command("suggest", "--db", str(self.database), "--json", *args, payload="outcome-fixture")
                self.assertEqual((0, ""), (result.returncode, result.stderr))
                self.assertEqual({"v": 1, "text": plain.stdout}, json.loads(result.stdout))
        self.assertEqual([], json.loads(self.command("usage", "task", TASK).stdout)["suggestions"])

    def test_json_receipt_is_absent_when_the_usage_log_is_busy(self):
        self.task()
        descriptor = os.open(self.root / "data/capalith/usage/usage.lock", os.O_RDWR)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = self.command("suggest", "--db", str(self.database), "--task-id", TASK,
                                  "--json", payload="outcome-fixture")
            self.assertEqual(0, result.returncode)
            view = json.loads(result.stdout)
            self.assertEqual({"v", "text"}, set(view))
            self.assertIn("exact:", view["text"])
            self.assertIn("suggestion_observation_unrecorded: 1", result.stderr)
            self.assertNotIn(TASK, result.stderr)
        finally:
            os.close(descriptor)
        self.assertEqual([], json.loads(self.command("usage", "task", TASK).stdout)["suggestions"])

    def test_json_hook_receipt_is_not_a_shown_or_opened_attestation(self):
        self.task()
        result = self.command("suggest", "--db", str(self.database), "--task-id", TASK, "--hook", "--json",
                              payload={"hook_event_name": "UserPromptSubmit", "prompt": "outcome-fixture",
                                       "session_id": "synthetic-private-session"})
        self.assertEqual((0, ""), (result.returncode, result.stderr))
        view = json.loads(result.stdout)
        self.assertEqual(TASK, view["receipt"]["task_id"])
        self.assertNotIn("synthetic-private-session", result.stdout)
        report = self.report()
        self.assertEqual((1, 0, 0), (report["suggested_tasks"], report["shown_tasks"], report["opened_tasks"]))

    def test_json_mode_stays_silent_without_a_confident_hint(self):
        result = self.command("suggest", "--db", str(self.database), "--task-id", TASK,
                              "--json", payload="unrelated synthetic wording")
        self.assertEqual((0, "", ""), (result.returncode, result.stdout, result.stderr))
        self.assertEqual([], json.loads(self.command("usage", "task", TASK).stdout)["suggestions"])

    def test_cached_ai_confidence_is_recorded_without_task_text(self):
        module = self.root / "outcome_provider.py"
        module.write_text('''
def call(body, *, timeout, **context):
    criteria = body["questions"]["which"]["criteria"]
    scores = {key: .001 for key in criteria}
    scores["outcome-fixture"] = 1 - .001 * (len(scores) - 1)
    return {"model":body["model"],"answers":{"which":{"type":"choice","choice":"outcome-fixture","probabilities":scores}}}
''')
        pointer = self.root / "ranking.json"
        pointer.write_text(json.dumps({"transport": "outcome_provider:call", "context": {}, "cache_dir": str(self.root / "ranking-cache")}))
        pointer.chmod(0o600)
        self.environment.update({"CAPALITH_RANKING_CONFIG": str(pointer), "PYTHONPATH": str(self.root)})
        query = "synthetic unrelated task wording"
        with patch.dict(os.environ, self.environment, clear=True):
            self.assertEqual("ai", Store(self.database, read_only=True).discover(query)["ranking"]["path"])
        result = self.command("suggest", "--db", str(self.database), "--task-id", TASK, payload=query)
        self.assertIn("good:", result.stdout)
        observation = json.loads(self.command("usage", "task", TASK).stdout)["suggestions"][0]
        self.assertEqual("ai", observation["path"])
        self.assertEqual({"first": 1.0, "fits": .999, "semantic": None}, observation["confidence"])
        self.assertNotIn(query, json.dumps(observation))

    def test_linked_log_is_refused_and_never_claimed_recorded(self):
        self.task()
        log = self.root / "data/capalith/usage/usage.jsonl"
        preserved = self.root / "preserved.jsonl"
        log.rename(preserved)
        log.symlink_to(preserved)
        before = preserved.read_bytes()
        result = self.command("usage", "record", payload={"v": 1, "event": "task", "task_id": TASK, "started_at": self.started})
        self.assertEqual(1, result.returncode)
        self.assertEqual(False, json.loads(result.stdout)["recorded"])
        self.assertEqual(before, preserved.read_bytes())
        result = self.command("usage", "task", TASK)
        self.assertEqual(1, result.returncode)

    def test_failed_generated_observation_is_counted_without_failing_the_hint(self):
        self.task()
        descriptor = os.open(self.root / "data/capalith/usage/usage.lock", os.O_RDWR)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = self.command("suggest", "--db", str(self.database), "--task-id", TASK, payload="outcome-fixture")
            self.assertEqual(0, result.returncode)
            self.assertIn("exact:", result.stdout)
            self.assertIn("suggestion_observation_unrecorded: 1", result.stderr)
            self.assertNotIn(TASK, result.stderr)
        finally:
            os.close(descriptor)
        self.assertEqual([], json.loads(self.command("usage", "task", TASK).stdout)["suggestions"])
        self.assertEqual((0, 1), (self.report()["confirmed_fitting_tasks"], self.report()["outcome_unknown_tasks"]))

    def test_hash_of_a_durable_host_task_identifier_is_a_valid_token(self):
        token = hashlib.sha256(b"synthetic-first-queue-row").hexdigest()[:32]
        self.record("task", task_id=token, started_at=self.started)
        for _ in range(2):
            result = self.command("suggest", "--db", str(self.database), "--task-id", token, payload="outcome-fixture")
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertIn("exact:", result.stdout)
        suggestions = json.loads(self.command("usage", "task", token).stdout)["suggestions"]
        self.assertEqual(1, len(suggestions))
        self.assertEqual(token, suggestions[0]["task_id"])
        self.assertEqual(1, self.report()["observed_tasks"])


if __name__ == "__main__":
    unittest.main()
