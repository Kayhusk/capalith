"""The free search's status says only what it knows, and three newcomer errors.

Measured on the development sets: with the earlier rule "good" was on a right first result 30 times, a wrong one
24 times and a no-answer case 25 times; no rule that needs only words or only the shipped gate reaches 8 right
in 10, so "good" is shown only where something judged it.
"""
from __future__ import annotations

from tests.helpers import isolated_environment, set_access

from tests.helpers import CATALOG_SETUP_MESSAGE

import copy
import hashlib
import io
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from unittest.mock import patch

import anyio
from mcp import ClientSession, StdioServerParameters, stdio_client

from capalith import answer, mcp_server, semantic
from capalith.onboarding import prepare_catalog
from capalith.settings import SettingsError, _merge, _validate_answer, defaults, load_settings
from capalith.store import Store
from tests.test_answer import CONFIG, FakeStore, candidate, result, skill
from tests.test_newer_catalog import call

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def with_good_from(value):
    return {**CONFIG, "good_from": value}


class StatusTests(unittest.TestCase):
    def test_a_name_or_description_word_is_only_possible_even_with_a_strong_meaning_score(self):
        for similarity in (None, 0.66, 0.9):
            record = result([candidate("pdf-filler", similarity=similarity)])
            self.assertEqual("possible", answer.judge(record, CONFIG)[0], similarity)

    def test_good_needs_strong_ai_signals_or_a_meaning_score_at_the_users_good_from(self):
        def free(similarity):
            return result([candidate("pdf-filler", description="Fill pdf form documents.",
                                     name_hits=1, description_hits=3, similarity=similarity)],
                          query="fill pdf form now")
        record = free(0.70)
        self.assertEqual("good", answer.judge(record, with_good_from(0.70))[0])
        self.assertEqual("possible", answer.judge(free(0.69), with_good_from(0.70))[0])
        self.assertEqual("possible", answer.judge(free(None), with_good_from(0.70))[0])
        # a high score without a word in the name or description is not good either
        bare = candidate("pdf-filler", similarity=0.95, name_hits=0, description_hits=0)
        self.assertEqual("weak", answer.judge(result([bare]), with_good_from(0.70))[0])
        # A strong AI choice stands; merely taking the AI path is not evidence.
        ranked = result([candidate("pdf-filler", similarity=None)])
        ranked["ranking"] = {"path": "ai"}
        self.assertEqual("possible", answer.judge(ranked, CONFIG)[0])
        ranked["candidates"][0]["score"]["ai_relevance"] = 0.95
        ranked["ranking"]["none_probability"] = 0.02
        self.assertEqual("good", answer.judge(ranked, CONFIG)[0])
        # and when it found nothing there is no candidate: no match
        self.assertEqual("no_match", answer.judge({**result([]), "ranking": {"path": "ai", "abstained": True}}, CONFIG)[0])

    def test_exact_and_refusal_keep_their_place_before_any_of_it(self):
        self.assertEqual("exact", answer.judge(result([candidate("pdf-filler", similarity=0.1)], query="pdf filler"), CONFIG)[0])
        refusing = {**CONFIG, "refuse_below": 0.768}
        weak_meaning = result([candidate("pdf-filler")])
        weak_meaning["semantic"]["best_similarity"] = 0.5
        self.assertEqual("no_match", answer.judge(weak_meaning, refusing)[0])

    def test_default_free_confidence_is_enabled_and_explicit_threshold_is_checked(self):
        self.assertGreater(defaults()["answer"]["good_from"], 0.0)
        for bad in (-0.1, 1.5, True, "0.7", None, 1):
            config = copy.deepcopy(CONFIG)
            config["good_from"] = bad
            with self.assertRaises(SettingsError, msg=repr(bad)):
                _validate_answer(config)

    def test_a_common_word_in_a_description_is_not_a_possible_match(self):
        # Outsider run of 0.2.1: "book a dentist appointment" against a violin and a tide skill answered possible, on "a".
        violin = candidate("violin-tuning", description="Tune a violin by ear.", words=("a",), description_hits=1)
        record = result([violin], query="book a dentist appointment")
        self.assertNotEqual("possible", answer.judge(record, CONFIG)[0])
        self.assertNotEqual("good", answer.judge(record, CONFIG)[0])
        self.assertFalse(self.shaped_text(record).startswith("possible"))

    def test_a_distinctive_description_word_alongside_a_common_one_is_still_possible(self):
        booking = candidate("booking", description="Book a dentist appointment.", words=("book", "a", "dentist"), description_hits=3)
        self.assertEqual("possible", answer.judge(result([booking], query="book a dentist appointment"), CONFIG)[0])

    def test_a_hidden_name_word_is_not_evidence_but_an_exact_name_still_is(self):
        named = candidate("how-to-commit", description="Writes commits.", words=("how",), name_hits=1, description_hits=0)
        self.assertEqual("weak", answer.judge(result([named], query="how is it done"), CONFIG)[0])
        self.assertEqual("exact", answer.judge(result([named], query="how to commit"), CONFIG)[0])
        bare = candidate("why", description="Explains reasons.", words=("why",), name_hits=1, description_hits=0)
        self.assertEqual("possible", answer.judge(result([bare], query="why did the build fail"), CONFIG)[0])

    def test_empty_hide_words_keeps_shape_filters_until_the_owner_changes_them(self):
        self.assertIn("a", defaults()["answer"]["hide_words"])
        violin = candidate("violin-tuning", description="Tune a violin by ear.", words=("a",), description_hits=1)
        record = result([violin], query="book a dentist appointment")
        self.assertEqual("weak", answer.judge(record, {**CONFIG, "hide_words": []})[0])
        self.assertEqual("possible", answer.judge(record, {**CONFIG, "hide_words": [], "min_word_length": 1})[0])

    def shaped_text(self, record):
        return answer.shape(FakeStore([]), record, "short")["_text"]


class WordsTests(unittest.TestCase):
    def shaped(self, candidates, **kwargs):
        return answer.shape(FakeStore([]), result(candidates, **kwargs), "short")

    def test_possible_weak_and_no_match_say_what_to_do_in_plain_words(self):
        possible = self.shaped([candidate("pdf-filler")])
        self.assertTrue(possible["_text"].startswith("possible: Possible match."), possible["_text"])
        weak = self.shaped([candidate("pdf-filler", name_hits=0, description_hits=0)])
        first = weak["_text"].splitlines()[0]
        self.assertIn("carry on without a skill", first)
        self.assertIn("body", first)
        self.assertNotIn("instructions text", first)
        nothing = self.shaped([])
        self.assertEqual(1, len(nothing["_text"].splitlines()), nothing["_text"])  # the maintainers' line is not the agent's
        self.assertTrue(nothing["_text"].endswith("Carry on without one."), nothing["_text"])
        self.assertEqual("nothing matched", nothing["signal"])  # the structured record keeps the rule's words for maintainers
        self.assertFalse(any("nearest in the structured" in line for line in nothing["_text"].splitlines()))

    def test_the_weak_line_never_contradicts_its_tag(self):
        # a word found only in the body: the first line used to say "no word of yours is in its name or description"
        body = self.shaped([candidate("pdf-filler", similarity=0.8, words=("task",), name_hits=0, description_hits=0)])
        first = body["_text"].splitlines()[0]
        self.assertEqual("weak", body["status"])
        self.assertEqual("matched by meaning and your words 'task'", body["candidates"][0]["why"])
        self.assertNotIn("no word of yours", first)
        self.assertIn("only in its body or file names", first)
        # only a common word shared: the line says so, and the tag shows no word
        common = self.shaped([candidate("violin-tuning", similarity=0.8, words=("a",), name_hits=0, description_hits=1)], query="book a dentist appointment")
        self.assertEqual("weak", common["status"])
        self.assertEqual("matched by meaning", common["candidates"][0]["why"])
        self.assertIn("common", common["_text"].splitlines()[0])
        # nothing shared: close in meaning only
        none = self.shaped([candidate("pdf-filler", similarity=0.8, words=(), name_hits=0, description_hits=0)])
        self.assertIn("none of your words", none["_text"].splitlines()[0])

    def test_a_word_found_only_in_a_resource_file_name_is_not_called_a_body_word(self):
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory).resolve()
            bundle = temp / "skills/neutral-skill"
            (bundle / "references").mkdir(parents=True)
            (bundle / "SKILL.md").write_text("---\nname: neutral-skill\ndescription: Handles plain things.\n---\n\n# Plain\n\nNothing special here.\n", encoding="utf-8")
            (bundle / "references/saffron.txt").write_text("plain notes\n", encoding="utf-8")
            with patch.dict(os.environ, {"XDG_DATA_HOME": str(temp / "data")}):
                store = Store(prepare_catalog([temp / "skills"]), read_only=True)
                shaped = answer.shape(store, store.discover("saffron"), "short")
            first = shaped["_text"].splitlines()[0]
            self.assertEqual("weak", shaped["status"])
            self.assertIn("file names", first)
            self.assertNotIn("only the skill's body mentions", first)

    def test_the_weak_wording_is_a_setting_with_a_shipped_default_and_is_checked(self):
        signals = defaults()["answer"]["signals"]
        self.assertEqual({"weak_meaning_body", "weak_meaning_common", "weak_meaning", "weak_body", "weak_common"}, set(signals))
        config = copy.deepcopy(CONFIG)
        config["signals"]["weak_body"] = "custom wording"
        record = result([candidate("pdf-filler", name_hits=0, description_hits=0)])
        self.assertEqual("custom wording", answer.judge(record, config)[1])
        for bad in ("", "{missing}", "{signal.x}", 3):
            config = copy.deepcopy(CONFIG)
            config["signals"]["weak_body"] = bad
            with self.assertRaises(SettingsError, msg=repr(bad)):
                _validate_answer(config)

    def test_a_refused_search_is_one_line_for_the_agent_and_keeps_the_near_misses_in_the_record(self):
        record = result([candidate("pdf-filler"), candidate("other-skill")])
        record["semantic"]["best_similarity"] = 0.40
        with patch.object(answer, "load_settings", return_value={"answer": {**CONFIG, "refuse_below": 0.768}}):
            shaped = answer.shape(FakeStore([]), record, "short")
        self.assertEqual("no_match", shaped["status"])
        self.assertEqual(1, len(shaped["_text"].splitlines()), shaped["_text"])
        self.assertIn("pdf-filler", shaped["_text"])  # the nearest, named in the sentence
        self.assertEqual(["pdf-filler", "other-skill"], [entry["name"] for entry in shaped["candidates"]])
        self.assertIn("refuse_below", shaped["signal"])

    def test_the_tags_are_plain_words(self):
        both = self.shaped([candidate("pdf-filler", similarity=0.8, words=("pdf", "form"))], query="fill pdf form")["candidates"][0]["why"]
        self.assertEqual("matched by meaning and your words 'pdf', 'form'", both)
        words = self.shaped([candidate("pdf-filler", words=("pdf",))], query="pdf")["candidates"][0]["why"]
        self.assertEqual("matched by your words 'pdf'", words)
        meaning = self.shaped([candidate("pdf-filler", similarity=0.8, words=(), name_hits=0, description_hits=0)])["candidates"][0]["why"]
        self.assertEqual("matched by meaning", meaning)
        bare = self.shaped([candidate("pdf-filler", words=())])["candidates"][0]["why"]
        self.assertEqual("matched by words only", bare)
        text = self.shaped([candidate("pdf-filler", similarity=0.8, words=("pdf", "form"))], query="fill pdf form")["_text"]
        self.assertIn("(matched by meaning and your words 'pdf', 'form')", text)
        self.assertNotIn("[", text)

    def test_function_words_are_hidden(self):
        hidden = set(defaults()["answer"]["hide_words"])
        self.assertTrue({"up", "over", "who", "long", "on", "in", "to"} <= hidden)

    def test_discover_says_when_to_call_and_keeps_the_maintainers_text_with_the_arguments(self):
        for text in (mcp_server._AUTO_DISCOVER_TOOL.description, mcp_server._WHEN_TO_CALL):
            for trigger in ("new to you", "before building", "when stuck", "second failed fix"):
                self.assertIn(trigger, text)
            self.assertIn("loadout is only part of the library", text)
            self.assertIn("a short answer", text)
            for jargon in ("host_homes", "ranking transport", "snapshot", "TypeSafe"):
                self.assertNotIn(jargon, text)
        properties = mcp_server._AUTO_DISCOVER_TOOL.input_schema["properties"]
        self.assertIn("TypeSafe", mcp_server._INPUT_SCHEMAS["discover"]["properties"]["query"]["description"])
        self.assertIn("when it differs from the server", properties["workspace"]["description"])
        self.assertIn("provider", mcp_server._INPUT_SCHEMAS["discover"]["properties"]["query"]["description"])


class ErrorTests(unittest.TestCase):
    def settings_file(self, root: Path, *, folder_mode: int, file_mode: int) -> Path:
        folder = root / "config/capalith"
        folder.mkdir(parents=True)
        path = folder / "settings.toml"
        path.write_text("version = 1\n")
        set_access(root / "config", 0o700)
        set_access(folder, folder_mode)
        set_access(path, file_mode)
        return path

    def load(self, root: Path):
        with patch.dict(os.environ, isolated_environment({"HOME": str(root), "XDG_CONFIG_HOME": str(root / "config")}), clear=True):
            return load_settings()

    def start(self, root: Path, settings_text: str):
        skills = root / "skills"
        skills.mkdir()
        (skills / "demo").mkdir()
        (skills / "demo/SKILL.md").write_text("---\nname: demo\ndescription: Test skill.\n---\n", encoding="utf-8")
        config = root / "capalith.toml"
        config.write_text(settings_text)
        set_access(config, 0o600)
        set_access(root, 0o700)
        parameters = StdioServerParameters(
            command=sys.executable, args=["-m", "capalith.mcp_server", "--source", str(skills), "--config", str(config)],
            cwd=PROJECT_ROOT,
            env={**os.environ, "XDG_DATA_HOME": str(root / "data")},
        )
        return anyio.run(call, parameters, "discover", {"query": "demo"})

    def test_a_rejected_settings_key_is_named_by_the_running_server(self):
        for text, line in (("[nonsense]\nx = 1\n", "settings_error: unknown key nonsense"),
                           ("[search]\nbogus = 1\n", "settings_error: unknown key search.bogus")):
            with self.subTest(text=text), tempfile.TemporaryDirectory() as directory:
                is_error, message = self.start(Path(directory).resolve(), text)
                self.assertTrue(is_error)
                self.assertEqual(line, message)

    def test_a_rejected_key_with_a_control_character_is_shown_escaped_on_one_line(self):
        with tempfile.TemporaryDirectory() as directory:
            is_error, message = self.start(Path(directory).resolve(), '"bogus\\nFORGED" = "SYNTHETIC_VALUE"\n')
            self.assertTrue(is_error)
            self.assertEqual("settings_error: unknown key bogus\\x0aFORGED", message)
            self.assertNotIn("SYNTHETIC_VALUE", message)
        with self.assertRaises(SettingsError) as raised:   # the same text a running server's call gets
            _merge({"known": 1}, {"bad\u202ekey\n": 1})
        self.assertEqual("settings_error: unknown key bad\\u202ekey\\x0a", str(raised.exception))

    def test_a_setup_failure_that_is_not_the_settings_gets_safe_setup_advice(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            parameters = StdioServerParameters(
                command=sys.executable, args=["-m", "capalith.mcp_server", "--source", str(root / "missing")],
                cwd=PROJECT_ROOT, env={**os.environ, "XDG_DATA_HOME": str(root / "data")})
            is_error, message = anyio.run(call, parameters, "discover", {"query": "demo"})
            self.assertTrue(is_error)
            self.assertEqual(CATALOG_SETUP_MESSAGE, message)

    def test_a_writable_folder_or_file_is_refused_and_the_error_says_which_path_and_the_one_chmod(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            path = self.settings_file(root, folder_mode=0o775, file_mode=0o600)
            with self.assertRaises(SettingsError) as raised:
                self.load(root)
            message = str(raised.exception)
            self.assertTrue(message.startswith("settings_untrusted: directory"), message)
            self.assertIn(str(path.parent), message)
            if os.name == "nt":
                self.assertNotIn("chmod", message)
            else:
                self.assertIn(f"chmod go-w {path.parent}", message)
            set_access(path.parent, 0o755)
            set_access(path, 0o664)
            with self.assertRaises(SettingsError) as raised:
                self.load(root)
            self.assertTrue(str(raised.exception).startswith("settings_untrusted: file"))
            if os.name == "nt":
                self.assertNotIn("chmod", str(raised.exception))
            else:
                self.assertIn(f"chmod go-w {path}", str(raised.exception))
            # the check itself is not loosened: the file is still refused until its mode is fixed
            set_access(path, 0o644)
            self.assertEqual(1, self.load(root)["version"])

    def test_a_link_has_no_chmod_in_its_message_but_says_why(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            path = self.settings_file(root, folder_mode=0o700, file_mode=0o600)
            saved = path.with_name("saved.toml")
            path.rename(saved)
            path.symlink_to(saved)
            with self.assertRaises(SettingsError) as raised:
                self.load(root)
            message = str(raised.exception)
            self.assertTrue(message.startswith("settings_untrusted: file"), message)
            self.assertIn(str(path), message)
            self.assertNotIn("chmod", message)
            self.assertIn("link", message)

    def test_no_skill_sources_says_where_it_looked_from_the_configured_hosts_and_what_to_do(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            for name in ("home", "config/capalith", "data", "cache", "work"):
                (root / name).mkdir(parents=True)
            # Keep this workspace independent of a Git checkout above TMPDIR.
            (root / "work/.git").mkdir()
            set_access(root / "config", 0o700)
            set_access(root / "config/capalith", 0o700)
            custom = root / "elsewhere"
            settings = root / "config/capalith/settings.toml"
            settings.write_text(f'version = 1\n[sources.hosts.claude]\nhome_default = "{custom.as_posix()}"\n')
            set_access(settings, 0o600)
            environment = isolated_environment({"PATH": os.environ["PATH"], "HOME": str(root / "home"), "XDG_CONFIG_HOME": str(root / "config"),
                           "XDG_DATA_HOME": str(root / "data"), "XDG_CACHE_HOME": str(root / "cache")})

            async def exercise():
                params = StdioServerParameters(command=sys.executable, args=["-m", "capalith.mcp_server"], cwd=PROJECT_ROOT, env=environment)
                async with stdio_client(params) as streams:
                    async with ClientSession(*streams) as session:
                        await session.initialize()
                        response = await session.call_tool("discover", {"query": "anything at all", "workspace": str(root / "work")})
                        self.assertTrue(response.is_error)
                        text = response.content[0].text
                        self.assertTrue(text.startswith("no_skill_sources"), text)
                        self.assertIn(str(custom / "skills"), text)           # the configured host home, not a fixed list
                        self.assertIn(str(root / "work/.claude/skills"), text)
                        self.assertNotIn(str(root / "home/.claude/skills"), text)  # the default Claude home was replaced
                        self.assertIn("SKILL.md", text)
                        self.assertIn("--extra-source /absolute/path", text)
            anyio.run(exercise)

    def test_provision_says_what_it_downloads_how_big_and_where_before_it_starts(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            order: list[str] = []
            notices: list[str] = []
            tokens: list[object] = []

            class Hub:
                @staticmethod
                def snapshot_download(**kwargs):
                    order.append("download")
                    tokens.append(kwargs.get("token"))
                    raise RuntimeError("no network in this test")

            with patch.dict(os.environ, isolated_environment({"HOME": str(root), "XDG_CACHE_HOME": str(root / "cache")}), clear=True), \
                    patch.object(semantic.importlib, "import_module", lambda name: Hub):
                with self.assertRaises(semantic.SemanticUnavailable):
                    semantic.provision_model(announce=lambda text: (order.append("announce"), notices.append(text)))
                target = semantic.model_directory()
                megabytes = round(load_settings()["semantic"]["download_bytes"] / 1e6)
            self.assertEqual(["announce", "download"], order)
            self.assertEqual([False], tokens)   # a public model: no saved login is sent
            text = notices[0]
            self.assertIn(f"{megabytes} MB", text)
            self.assertIn(str(target), text)
            self.assertIn("Hugging Face", text)
            self.assertIn(defaults()["semantic"]["model"]["artifact"], text)
            self.assertIn("once", text)
            self.assertGreater(megabytes, 10)

    def provision_into(self, present: dict[str, bytes]):
        """Provision a made-up three-file model into a folder that holds `present`: (error or None, files after, downloads)."""
        published = {"config.json": b"{}", "onnx/model.onnx": b"weights", "vocab.txt": b"words"}
        settings = copy.deepcopy(defaults())
        settings["semantic"]["model"]["files"] = {name: hashlib.sha256(data).hexdigest() for name, data in published.items()}
        downloads = []

        def write(folder, files):
            for name, data in files.items():
                (folder / name).parent.mkdir(parents=True, exist_ok=True)
                (folder / name).write_bytes(data)

        class Hub:
            @staticmethod
            def snapshot_download(**kwargs):
                downloads.append(kwargs["local_dir"])
                write(kwargs["local_dir"], published)

        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory).resolve() / "models/model"
            target.mkdir(parents=True)
            write(target, present)
            error = None
            with patch.dict(os.environ, {"CAPALITH_SEMANTIC_MODEL": str(target)}), \
                    patch.object(semantic, "load_settings", lambda: settings), \
                    patch.object(semantic.importlib, "import_module", lambda name: Hub):
                try:
                    self.assertEqual(target, semantic.provision_model())
                    self.assertFalse(semantic.model_missing())
                except semantic.SemanticUnavailable as refused:
                    error = str(refused)
            self.assertEqual([target], list(target.parent.iterdir()), "no staging folder is left behind")
            after = {path.relative_to(target).as_posix(): path.read_bytes() for path in target.rglob("*") if path.is_file()}
        return error, after, len(downloads)

    def test_provision_completes_a_model_folder_with_missing_files_and_keeps_the_rest(self):
        whole = {"config.json": b"{}", "onnx/model.onnx": b"weights", "vocab.txt": b"words"}
        for label, present in (("one file missing", {"config.json": b"{}", "vocab.txt": b"words", "notes.txt": b"mine"}), ("empty folder", {})):
            with self.subTest(label):
                self.assertEqual((None, {**whole, **present}, 1), self.provision_into(present))

    def test_provision_never_replaces_a_file_and_names_the_one_to_move_away(self):
        present = {"config.json": b"changed", "vocab.txt": b"words"}      # onnx/model.onnx is missing as well
        error, after, downloads = self.provision_into(present)
        self.assertEqual((present, 0), (after, downloads), "nothing is written, and nothing downloaded first")
        self.assertIn("config.json", error)
        self.assertIn("move that file away", error)

    def test_the_command_line_prints_the_notice_to_stderr_and_the_result_to_stdout(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            out, err = io.StringIO(), io.StringIO()
            with patch.dict(os.environ, isolated_environment({"HOME": str(root), "XDG_CACHE_HOME": str(root / "cache")}), clear=True):
                def fake(announce=None):
                    announce("NOTICE TEXT")
                    return root / "model"
                with patch.object(semantic, "provision_model", fake), redirect_stdout(out), redirect_stderr(err):
                    self.assertEqual(0, semantic.main(["provision"]))
            self.assertEqual("NOTICE TEXT\n", err.getvalue())
            self.assertIn('"path"', out.getvalue())
            self.assertNotIn("NOTICE", out.getvalue())

    def test_both_models_carry_their_download_size(self):
        from capalith.settings import profiles
        self.assertGreater(defaults()["semantic"]["download_bytes"], 10_000_000)
        self.assertGreater(profiles()["arctic-embed-s"]["download_bytes"], 10_000_000)
        self.assertNotIn("download_bytes", defaults()["semantic"]["model"])   # the model's identity (and its index key) is unchanged


if __name__ == "__main__":
    unittest.main()
