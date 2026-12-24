"""The embedding model is released after an idle time (`semantic.idle_release_seconds`), and a search never loses it mid-call.

The model is a stand-in that counts how often it is built, and time moves only when a test moves it, so no result depends
on how fast the machine is. Nothing in IdleReleaseTests loads a real model.
"""
from __future__ import annotations

import contextlib
import hashlib
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import call, patch

from capalith import semantic
from capalith.settings import SettingsError, defaults, load_settings
from tests.helpers import isolated_environment


class FakeModel:
    """Deterministic vectors of the configured size; `pause` runs before each document, while the call is in progress."""

    pause = staticmethod(lambda: None)

    def __init__(self, counter: list[int]):
        counter.append(1)

    @staticmethod
    def vector(text: str) -> list[float]:
        digest = hashlib.sha256(text.encode()).digest()
        return [(digest[i % len(digest)] + 1) / 256 for i in range(semantic.dimensions())]

    def query_embed(self, query):
        yield self.vector(query)

    def passage_embed(self, documents, batch_size=1):
        for document in documents:
            self.pause()
            yield self.vector(document)


class Clock:
    """Stands in for `time` and `threading` in the module: timers go off only when a test advances the clock."""

    def __init__(self):
        self.now = 1000.0
        self.waiting: list[object] = []
        self.lock = threading.Lock()
        self.at_next_reading = None         # called once, by whoever reads the clock next

    def monotonic(self) -> float:
        action, self.at_next_reading = self.at_next_reading, None
        if action is not None:
            action()
        return self.now

    def Timer(self, delay, function, args):
        def change(add: bool) -> None:
            with self.lock:
                if add:
                    self.waiting.append(timer)
                elif timer in self.waiting:
                    self.waiting.remove(timer)

        timer = SimpleNamespace(due=self.now + delay, function=function, args=args,
                                start=lambda: change(True), cancel=lambda: change(False))
        return timer

    def advance(self, seconds: float) -> None:
        """Move the time on. Each timer that comes due runs to its end on a thread of its own, as a real one does."""
        with self.lock:
            end = self.now + seconds
        while True:
            with self.lock:
                due = min((timer for timer in self.waiting if timer.due <= end), key=lambda timer: timer.due, default=None)
                self.now = max(self.now, end if due is None else due.due)
                if due is None:
                    return
                self.waiting.remove(due)
            thread = threading.Thread(target=due.function, args=due.args)
            thread.start()
            thread.join()


@contextlib.contextmanager
def configured(idle: float | None, clock: Clock | None = None):
    """Settings with the given idle time and a counted fake model in place of the real build."""
    built: list[int] = []
    with tempfile.TemporaryDirectory() as directory:
        config = Path(directory) / "settings.toml"
        config.write_text("version = 1\n" + ("" if idle is None else f"[semantic]\nidle_release_seconds = {idle}\n"))
        config.chmod(0o600)
        semantic._reset_model_cache()
        with patch.dict(os.environ, {"CAPALITH_CONFIG": str(config)}), \
                patch.object(semantic, "time", clock or time), patch.object(semantic, "threading", clock or threading), \
                patch.object(semantic, "_build_model", lambda *a, **k: FakeModel(built)):
            try:
                yield built
            finally:
                semantic._reset_model_cache()


def set_idle(seconds: float) -> None:
    """The user edits the settings file while the server runs; the next search reads the new value."""
    config = Path(os.environ["CAPALITH_CONFIG"])
    config.write_text(f"version = 1\n[semantic]\nidle_release_seconds = {seconds}\n")
    config.chmod(0o600)


class ModelLibraryTests(unittest.TestCase):
    def test_usage_reporting_is_off_before_the_model_library_loads(self):
        order: list[object] = []

        def load(name):
            order.append((name, os.environ.get("ORT_DISABLE_TELEMETRY")))
            return SimpleNamespace(disable_telemetry_events=lambda: order.append("events off"),
                                   TextEmbedding=lambda **options: order.append("built"))

        for before in ({}, {"ORT_DISABLE_TELEMETRY": "0"}):
            order.clear()
            with self.subTest(before=before), patch.dict(os.environ, before), \
                    patch.object(semantic, "_verify_model_directory", lambda directory: directory), \
                    patch.object(semantic.importlib, "import_module", load):
                if not before:
                    os.environ.pop("ORT_DISABLE_TELEMETRY", None)
                semantic._build_model("/model", "key", "name", 1)
                self.assertEqual([("onnxruntime", "1"), "events off", ("fastembed", "1"), "built"], order)

    def test_a_search_leaves_no_device_record_in_the_home_folder(self):
        try:
            model = semantic._verify_model_directory(semantic.model_directory())
        except semantic.SemanticUnavailable:
            self.skipTest("the search model is not installed here")
        with tempfile.TemporaryDirectory() as home:
            environment = isolated_environment({
                "PATH": os.environ["PATH"], "PYTHONPATH": str(Path(semantic.__file__).parents[1]),
                "HOME": home, "CAPALITH_SEMANTIC_MODEL": str(model),
            })
            done = subprocess.run(
                [sys.executable, "-c", "from capalith import semantic; print(len(semantic.embed_query('tune a violin')))"],
                env=environment, cwd=home, capture_output=True, text=True, timeout=120,
            )
            self.assertEqual((0, str(semantic.dimensions() * 4)), (done.returncode, done.stdout.strip()), done.stderr)
            self.assertEqual([], [str(path) for path in Path(home).rglob("*") if path.is_file()])


class IdleReleaseTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()

    def test_the_default_is_five_minutes_and_zero_turns_it_off(self):
        self.assertEqual(300, defaults()["semantic"]["idle_release_seconds"])
        with configured(0, self.clock) as built:
            semantic.embed_query("alpha")
            self.clock.advance(86400)
            self.assertTrue(semantic._model_is_loaded())
            self.assertEqual(1, len(built))

    def test_the_model_is_dropped_after_the_idle_time_and_built_again_with_the_same_vectors(self):
        with configured(10, self.clock) as built:
            before = semantic.embed_query("alpha")
            documents = semantic.embed_documents(["one", "two"])
            self.assertEqual(1, len(built))
            self.clock.advance(9)
            self.assertTrue(semantic._model_is_loaded(), "kept until the idle time has passed")
            self.clock.advance(1)
            self.assertFalse(semantic._model_is_loaded(), "released after the idle time")
            self.assertEqual(before, semantic.embed_query("alpha"))
            self.assertEqual(documents, semantic.embed_documents(["one", "two"]))
            self.assertEqual(2, len(built), "one build before, one after the release")

    def test_a_real_timer_releases_the_model(self):
        with configured(0.05):
            semantic.embed_query("alpha")
            limit = time.monotonic() + 60            # only stops a broken release from waiting forever
            while semantic._model_is_loaded() and time.monotonic() < limit:
                time.sleep(0.01)
            self.assertFalse(semantic._model_is_loaded())

    def test_use_keeps_the_model_loaded_past_the_idle_time(self):
        with configured(10, self.clock) as built:
            for _ in range(5):
                semantic.embed_query("alpha")
                self.clock.advance(9)                # each use is inside the idle time: the clock starts again
            self.assertTrue(semantic._model_is_loaded())
            self.assertEqual(1, len(built))

    def test_a_search_in_progress_never_loses_its_model(self):
        with configured(10, self.clock) as built:
            semantic.embed_query("alpha")            # its timer goes off while the next call is still running
            loaded: list[bool] = []

            def idle_time_passes():
                self.clock.advance(11)
                loaded.append(semantic._model_is_loaded())

            with patch.object(FakeModel, "pause", staticmethod(idle_time_passes)):
                self.assertEqual(3, len(semantic.embed_documents(["a", "b", "c"])))
            self.assertEqual([True] * 3, loaded, "a release never takes the model from a call in progress")
            self.assertEqual(1, len(built))
            self.assertTrue(semantic._model_is_loaded(), "the idle time starts again when the call ends")
            self.clock.advance(10)
            self.assertFalse(semantic._model_is_loaded(), "released once the call is over and the idle time has passed")

    def test_a_search_that_starts_during_the_release_waits_or_rebuilds_and_never_errors(self):
        with configured(10, self.clock) as built:
            expected = semantic.embed_query("alpha")
            found: list[bytes] = []
            searches: list[threading.Thread] = []

            def start_a_search():
                searches.append(threading.Thread(target=lambda: found.append(semantic.embed_query("alpha"))))
                searches[-1].start()

            # One search starts while the release holds the model (it reads the clock then), one after it let go.
            self.clock.at_next_reading = start_a_search
            with patch.object(semantic.gc, "collect", start_a_search):
                self.clock.advance(10)
            for search in searches:
                search.join(timeout=60)
            self.assertEqual([expected] * 2, found)
            self.assertEqual(2, len(built), "the model was released and rebuilt once")

    def test_searches_and_releases_at_the_same_time_never_error(self):
        with configured(10, self.clock):
            expected = semantic.embed_query("alpha")
            found: list[bytes] = []

            def search():
                for _ in range(12):
                    found.append(semantic.embed_query("alpha"))
                    self.clock.advance(10)           # a release is due while the other threads search

            threads = [threading.Thread(target=search) for _ in range(3)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=60)
            self.assertEqual([expected] * 36, found, "every search answered, and none stopped its thread with an error")

    def test_a_setting_changed_to_zero_keeps_the_model_though_an_earlier_search_started_a_timer(self):
        with configured(10, self.clock) as built:
            semantic.embed_query("alpha")           # arms a timer
            set_idle(0)
            semantic.embed_query("alpha")           # reads 0: the earlier timer must not release the model
            self.clock.advance(86400)
            self.assertTrue(semantic._model_is_loaded())
            self.assertEqual(1, len(built))

    def test_an_old_timer_already_entering_its_callback_does_not_follow_its_old_time_after_a_longer_setting(self):
        with configured(10, self.clock) as built:
            semantic.embed_query("alpha")
            old = semantic._timer
            set_idle(100)
            semantic.embed_query("alpha")
            new = semantic._timer
            self.clock.advance(11)                  # past the first idle time, far from the new one
            old.function(*old.args)                 # a callback that was already running when it was replaced
            self.assertTrue(semantic._model_is_loaded())
            self.assertIs(new, semantic._timer, "the old callback leaves the new timer alone")
            self.assertEqual(1, len(built))

    def test_a_shorter_setting_takes_effect_at_the_next_search(self):
        with configured(100, self.clock) as built:
            semantic.embed_query("alpha")
            set_idle(10)
            semantic.embed_query("alpha")
            self.clock.advance(10)
            self.assertFalse(semantic._model_is_loaded())
            semantic.embed_query("alpha")
            self.assertEqual(2, len(built))

    def test_a_failed_replacement_build_still_lets_the_held_model_expire(self):
        # The settings change to another thread count, so the next search builds a replacement; the old model's timer fires
        # while that build runs (it finds the model busy and leaves the expiry to the end of the call), and the build fails.
        with configured(10, self.clock) as built:
            semantic.embed_query("alpha")
            config = Path(os.environ["CAPALITH_CONFIG"])
            config.write_text("version = 1\n[semantic]\nthreads = 2\nidle_release_seconds = 10\n")
            config.chmod(0o600)

            def failing(*args, **kwargs):
                self.clock.advance(11)
                raise semantic.SemanticUnavailable("local semantic model is unavailable")

            with patch.object(semantic, "_build_model", failing), self.assertRaises(semantic.SemanticUnavailable):
                semantic.embed_query("alpha")
            self.assertTrue(semantic._model_is_loaded(), "the older model is still held right after the failure")
            self.clock.advance(10)
            self.assertFalse(semantic._model_is_loaded(), "and it expires")
            self.assertEqual(1, len(built))

    def test_a_failure_while_giving_memory_back_never_reaches_a_thread_or_a_search(self):
        raised: list[object] = []
        with configured(10, self.clock) as built, \
                patch.object(semantic.gc, "collect", side_effect=RuntimeError("injected")) as collect, \
                patch.object(threading, "excepthook", lambda args: raised.append(args)):
            semantic.embed_query("alpha")
            self.clock.advance(10)
            self.assertFalse(semantic._model_is_loaded(), "released although the cleanup failed")
            collect.assert_called_once_with()
            self.assertEqual([], raised, "no error escaped the timer thread")
            self.assertEqual(semantic.embed_query("alpha"), semantic.embed_query("alpha"))
            self.assertEqual(2, len(built))

    def test_memory_is_given_back_through_the_running_c_library_on_linux_only(self):
        for platform, expected in (("linux", [call(None), call(None).malloc_trim(0)]), ("darwin", []), ("win32", [])):
            with self.subTest(platform=platform), patch.object(semantic.sys, "platform", platform), \
                    patch("ctypes.CDLL") as library:
                semantic._give_memory_back()
                self.assertEqual(expected, library.mock_calls)

    def test_the_setting_is_validated(self):
        for bad in ('"soon"', "-1", "true", "86401"):
            with self.subTest(bad=bad), tempfile.TemporaryDirectory() as directory:
                config = Path(directory) / "settings.toml"
                config.write_text(f"version = 1\n[semantic]\nidle_release_seconds = {bad}\n")
                config.chmod(0o600)
                with patch.dict(os.environ, {"CAPALITH_CONFIG": str(config)}), self.assertRaises(SettingsError):
                    load_settings()
        self.assertNotIn("idle_release_seconds", defaults()["semantic"]["model"], "not part of the index key")


if __name__ == "__main__":
    unittest.main()
