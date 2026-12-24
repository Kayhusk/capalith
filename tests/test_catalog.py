import os
from capalith import filesystem as fs
import sqlite3
from contextlib import closing
import struct
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

import yaml

from capalith.catalog import CatalogError, _parse_frontmatter, _recommend, build_discovery, extract_catalog
from capalith.identity import artifact_id, hash_bundle
from capalith.intake import scan_local_source
from capalith.store import SCHEMA_VERSION, Store, StoreError
from tests.helpers import current_artifact


def make_catalog_skill(
    root: Path,
    name: str,
    *,
    bundle_path: str | None = None,
    body: str = "",
    description: str | None = None,
    metadata: dict[str, str] | None = None,
) -> Path:
    bundle = root / (bundle_path or name)
    bundle.mkdir(parents=True)
    metadata_text = ""
    if metadata:
        metadata_text = "metadata:\n" + "".join(
            f"  {key}: {value}\n" for key, value in metadata.items()
        )
    (bundle / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {description or f'{name.title()} skill.'}\n"
        f"{metadata_text}---\n# {name.title()}\n{body}",
        encoding="utf-8",
    )
    return bundle


def catalog_observation(bundle: Path):
    manifest = hash_bundle(bundle)
    descriptor = fs.open(bundle, fs.O_RDONLY | fs.O_DIRECTORY | fs.O_NOFOLLOW)
    try:
        return extract_catalog(descriptor, manifest)
    finally:
        os.close(descriptor)


@patch.dict(
    os.environ,
    {"CAPALITH_SEMANTIC_MODEL": "/missing-capalith-test-model"},
)
class CatalogTests(unittest.TestCase):
    def test_hyphenated_exact_name_precedes_incidental_body_matches(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            make_catalog_skill(root / "skills", "check-layout", body="irrelevant " * 2000)
            make_catalog_skill(root / "skills", "incidental", body="check layout " * 20)
            store = Store(root / "catalog.sqlite3")
            store.initialize()
            source = store.add_local_source(root / "skills")
            scan_local_source(store, source.id)
            for query in ("check-layout", "CHECK-LAYOUT", "check layout"):
                result = store.discover(query)
                self.assertEqual("check-layout", result["candidates"][0]["name"])

    def test_a_long_list_of_required_skills_is_resolved_promptly(self) -> None:
        key = ("artifact", "digest")
        entry = {"artifact_id": key[0], "content_digest": key[1], "name": "planner", "source_id": "source"}
        relationships = [
            {"relationship_type": "requires", "target_name": f"step-{number}", "evidence_line": 4,
             "evidence_path": "SKILL.md", "metadata_key": "capalith.requires"}
            for number in range(40000)
        ]
        counts = {"missing": {"count": 0}, "invalid": {"count": 0}}
        started = time.perf_counter()
        result = _recommend(key, {key: entry}, {"planner": [entry]}, {key: relationships * 2}, counts)
        self.assertLess(time.perf_counter() - started, 2.0)
        self.assertEqual("blocked", result["status"])
        self.assertEqual([f"missing required skill 'step-{number}' declared by 'planner'" for number in range(40000)],
                         result["uncertainty"])

    def test_an_empty_selection_is_refused_rather_than_answered(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            bundle = make_catalog_skill(root / "skills", "violin-tuning")
            store = Store(root / "catalog.sqlite3")
            store.initialize()
            source = store.add_local_source(root / "skills")
            scan_local_source(store, source.id)
            artifact, digest = artifact_id(source.id, bundle.name), hash_bundle(bundle).digest
            for call in (
                lambda: store.discover("violin", source_ids=()),
                lambda: store.traverse(artifact, digest, source_ids=()),
                lambda: store.traverse(artifact, digest, relationship_types=()),
            ):
                with self.assertRaisesRegex(StoreError, "invalid_request"):
                    call()

    def test_hyphenated_exact_name_keeps_its_semantic_bypass_below_the_gate(self) -> None:
        document = struct.pack("<384f", 1.0, *([0.0] * 383))
        query = struct.pack("<384f", 0.0, 1.0, *([0.0] * 382))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            make_catalog_skill(root / "skills", "check-layout")
            store = Store(root / "catalog.sqlite3")
            store.initialize()
            source = store.add_local_source(root / "skills")
            with patch("capalith.semantic.embed_documents", side_effect=lambda texts: tuple(document for _ in texts)):
                scan_local_source(store, source.id)
            with patch("capalith.store._semantic_query_vector", return_value=query):
                result = store.discover("check-layout")
            self.assertEqual("check-layout", result["candidates"][0]["name"])
            self.assertEqual(0.0, result["candidates"][0]["score"]["semantic_similarity"])

    def test_invalid_skill_metadata_is_not_admitted(self) -> None:
        cases = (
            (
                "null relationship",
                "---\nname: alpha\ndescription: Alpha.\nmetadata:\n"
                "  capalith.requires: null\n---\n",
                "invalid_relationship",
            ),
            (
                "unsafe yaml value",
                "---\nname: alpha\ndescription: 2026-13-01\n---\n",
                "invalid_frontmatter",
            ),
            (
                "duplicate relationship key",
                "---\nname: alpha\ndescription: Alpha.\nmetadata:\n"
                "  capalith.requires: beta\n  capalith.requires: gamma\n---\n",
                None,
            ),
        )
        for label, skill_text, reason in cases:
            with self.subTest(label=label), tempfile.TemporaryDirectory() as directory:
                bundle = Path(directory) / "alpha"
                bundle.mkdir()
                (bundle / "SKILL.md").write_text(skill_text, encoding="utf-8")

                observation = catalog_observation(bundle)

                self.assertEqual("invalid", observation.status)
                self.assertEqual((), observation.relationships)
                if reason is not None:
                    self.assertEqual(reason, observation.reason)

    def test_a_scan_names_each_skill_it_cannot_use_and_what_to_do(self) -> None:
        top = "---\nname: alpha\n"
        cases = (
            ("colon", f"{top}description: Use when: the user asks\n---\n",
             "line 3 has a colon inside the description; put the description in quotes"),
            ("colon on a later line", f"{top}description: Use this\n  when: the user asks\n---\n",
             "line 4 has a colon inside the description, or a wrong indent; put the description in quotes or correct the indent"),
            ("colon elsewhere", f"{top}description: Help.\nlicense: MIT: free\n---\n",
             "line 4 has a colon inside a value; put the value in quotes"),
            ("tab", f"{top}description: Help.\nmetadata:\n\tkey: value\n---\n", "line 5 is indented with a tab; use spaces"),
            ("special character", f"{top}description: @team help\n---\n",
             "line 3 is not valid YAML; if the description holds special characters, put it in quotes"),
            ("emphasis", f"{top}description: *Always* help\n---\n",
             "line 3 is not valid YAML; if the description holds special characters, put it in quotes"),
            ("alias", f"{top}description: Help.\nmetadata:\n  one: &text words\n  two: *text\n---\n",
             "line 6 repeats another value with an alias (*); write the value itself"),
            ("merge key", f"{top}description: Help.\nmetadata:\n  <<: {{one: words}}\n---\n",
             "line 5 has a merge key (<<); write its keys and values themselves"),
            ("unreadable value", f"{top}description: 2026-13-01\n---\n",
             "the lines between --- are not valid YAML; put values with special characters in quotes"),
            ("no description", f"{top}---\n", "it has no description; add one between the --- lines"),
            ("empty description", f"{top}description:\n---\n", "it has no description; add one between the --- lines"),
            ("no name", "---\ndescription: Help.\n---\n", "it has no name; add one between the --- lines"),
            ("name style", "---\nname: My Skill\ndescription: Help.\n---\n",
             "the name may hold only lowercase letters, digits and single hyphens between them, at most 64 characters"),
            ("name is a number", "---\nname: 2026\ndescription: Help.\n---\n", "the name is not text; put it in quotes"),
            ("list as description", f"{top}description: [draft]\n---\n", "the description is not text; put it in quotes"),
            ("half an emoji", f'{top}description: "Half \\ud83d"\n---\n',
             "the description holds a broken character escape; write the character itself"),
            ("not closed", f"{top}description: Help.\n# Alpha\n", "it has no closing --- line after the description; add it"),
            ("no front matter", "# Alpha\n", "its first line must be ---, followed by a name, a description and another ---"),
            ("not a mapping", "---\n- name\n- description\n---\n",
             "the lines between --- must read like name: my-skill and description: what it does"),
            ("same key twice", f"{top}name: alpha\ndescription: Help.\n---\n", "a key is there twice; keep one"),
            ("metadata", f"{top}description: Help.\nmetadata: none\n---\n", "metadata must hold indented key: value lines"),
            ("relationship", f"{top}description: Help.\nmetadata:\n  capalith.requires: Not Valid\n---\n",
             "capalith.requires must be skill names separated by commas"),
            ("not text", b"\xff\xfe", "it is not UTF-8 text; save it as UTF-8"),
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            make_catalog_skill(root / "skills", "good").joinpath("notes.md").write_text("---\ntitle: a: b\n---\n")
            (root / "skills/README.md").write_text("---\ntitle: a: b\n---\n")     # plain Markdown is nobody's broken skill
            (root / "skills/notes").mkdir()
            (root / "skills/notes/today.md").write_text("# Today\n")
            expected = []
            for label, content, problem in cases:
                file = root / "skills" / label.replace(" ", "-") / "SKILL.md"
                file.parent.mkdir()
                file.write_bytes(content if isinstance(content, bytes) else content.encode())
                expected.append(f"cannot use {file}: {problem}")
            store = Store(root / "catalog.sqlite3")
            store.initialize()
            source = store.add_local_source(root / "skills")
            for scan in ("first", "unchanged"):
                with self.subTest(scan=scan):
                    self.assertEqual(sorted(expected), sorted(scan_local_source(store, source.id).skipped))
            self.assertEqual(["good"], [found["name"] for found in store.discover("skill good alpha help")["candidates"]])

    def test_front_matter_that_repeats_values_is_refused_before_any_value_is_built(self) -> None:
        top = "---\nname: alpha\ndescription: Help.\nmetadata:\n"
        for lines, built in (("  one: &text words\n  two: *text\n", False), ("  <<: {one: words}\n", False),
                             ("  one: &text words\n  two: '<<'\n", True)):        # a mark nobody refers to, and plain text
            with self.subTest(lines=lines), patch.object(
                    yaml.SafeLoader, "construct_document", autospec=True, side_effect=yaml.SafeLoader.construct_document) as build:
                parsed = _parse_frontmatter(f"{top}{lines}---\n")
                self.assertEqual((built, built), (build.called, not isinstance(parsed, str)), parsed)
        self.assertEqual({"one": "words", "two": "<<"}, parsed[0]["metadata"])

    def test_literal_block_description_is_normalized_and_admitted(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            bundle = Path(directory) / "humanizer"
            bundle.mkdir()
            bundle.joinpath("SKILL.md").write_text(
                "---\n"
                "name: humanizer\n"
                "description: |\n"
                "  Rewrite AI-sounding text without changing its meaning.\n"
                "  Use when editing prose for stock language or filler.\n"
                "---\n"
                "# Humanizer\n",
                encoding="utf-8",
            )

            observation = catalog_observation(bundle)

            self.assertEqual("ready", observation.status)
            self.assertEqual(
                "Rewrite AI-sounding text without changing its meaning.\n"
                "Use when editing prose for stock language or filler.",
                observation.description,
            )

    def test_catalog_publication_failure_preserves_prior_results(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            source_root = temp / "source"
            bundle = make_catalog_skill(source_root, "alpha", body="nebula evidence\n")
            store = Store(temp / "catalog.sqlite3")
            store.initialize()
            source = store.add_local_source(source_root)
            scan_local_source(store, source.id)
            identifier = artifact_id(source.id, "alpha")
            before_artifact = current_artifact(store, identifier)
            before_discovery = cast(dict[str, Any], store.discover("nebula"))

            bundle.joinpath("SKILL.md").write_text(
                "---\nname: alpha\ndescription: Alpha.\n---\nquasar evidence\n",
                encoding="utf-8",
            )
            with closing(sqlite3.connect(store.path)) as connection, connection:
                connection.execute(
                    "CREATE TRIGGER fail_catalog_publication "
                    "BEFORE INSERT ON catalog_resources "
                    "BEGIN SELECT RAISE(ABORT,'catalog failure'); END"
                )

            with self.assertRaises(sqlite3.Error):
                scan_local_source(store, source.id)

            self.assertEqual(before_artifact, current_artifact(store, identifier))
            self.assertEqual(before_discovery, store.discover("nebula"))
            self.assertEqual([], store.discover("quasar")["candidates"])

    def test_discovery_treats_query_syntax_as_data(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            source_root = temp / "source"
            make_catalog_skill(source_root, "alpha", body="nebula evidence\n")
            store = Store(temp / "catalog.sqlite3")
            store.initialize()
            source = store.add_local_source(source_root)
            scan_local_source(store, source.id)

            result = cast(
                dict[str, Any],
                store.discover('nebula" OR "drop table catalog_entries'),
            )

            self.assertEqual("alpha", result["candidates"][0]["name"])
            self.assertEqual(["alpha"], [item["bundle_path"] for item in store.list_artifacts()])
            self.assertEqual("alpha", store.discover("nebula")["candidates"][0]["name"])

    def test_hostile_skill_text_is_data_even_with_fts_syntax_and_large_unicode_body(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            source_root = temp / "source"
            make_catalog_skill(source_root, "alpha", body="nebula evidence\n")
            make_catalog_skill(source_root, "beta", body="planet evidence\n")
            store = Store(temp / "catalog.sqlite3")
            store.initialize()
            source = store.add_local_source(source_root)
            scan_local_source(store, source.id)
            before = [item["name"] for item in store.discover("nebula")["candidates"]]
            make_catalog_skill(source_root, "hostile", body=('\" OR NOT NEAR(alpha beta) body:* -path:SKILL.md\n' + '漢字 e\u0301 \u200d 🚀\n' * 20000))
            scan_local_source(store, source.id)
            after = [item["name"] for item in store.discover("nebula")["candidates"]]
            self.assertEqual(before, after)
            self.assertEqual("alpha", store.discover("alpha")["candidates"][0]["name"])
            self.assertEqual(3, len(store.list_artifacts()))

    def test_discovery_skips_nested_hidden_bundles_but_accepts_hidden_root(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            shared_root = temp / "shared"
            profile_root = temp / "profile"
            archive_root = profile_root / ".archive"
            make_catalog_skill(shared_root, "collision", body="live evidence\n")
            make_catalog_skill(
                profile_root,
                "collision",
                bundle_path=".archive/old",
                body="archived evidence\n",
            )

            store = Store(temp / "catalog.sqlite3")
            store.initialize()
            shared = store.add_local_source(shared_root)
            profile = store.add_local_source(profile_root)
            explicit = store.add_local_source(archive_root)

            self.assertEqual(1, scan_local_source(store, shared.id).observed)
            self.assertEqual(0, scan_local_source(store, profile.id).observed)
            self.assertEqual(1, scan_local_source(store, explicit.id).observed)

            collision = cast(
                dict[str, Any],
                store.discover(
                    "collision",
                    source_ids=(profile.id, shared.id),
                ),
            )["candidates"][0]
            explicitly_selected = cast(
                dict[str, Any],
                store.discover(
                    "archived evidence",
                    source_ids=(explicit.id,),
                ),
            )["candidates"][0]

            self.assertEqual(shared.id, collision["source_id"])
            self.assertEqual("collision", collision["bundle_path"])
            self.assertEqual(explicit.id, explicitly_selected["source_id"])
            self.assertEqual("old", explicitly_selected["bundle_path"])

    def test_discovery_scope_precedence_and_continuation_are_stable(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            base_root = temp / "base"
            overlay_root = temp / "overlay"
            excluded_root = temp / "excluded"
            changed = make_catalog_skill(base_root, "shadow", body="nebula base\n")
            for index in range(6):
                make_catalog_skill(base_root, f"skill-{index}", body="nebula evidence\n")
            make_catalog_skill(overlay_root, "shadow", body="nebula overlay\n")
            make_catalog_skill(excluded_root, "excluded", body="nebula evidence\n")

            store = Store(temp / "catalog.sqlite3")
            store.initialize()
            base = store.add_local_source(base_root)
            overlay = store.add_local_source(overlay_root)
            excluded = store.add_local_source(excluded_root)
            for source in (base, overlay, excluded):
                scan_local_source(store, source.id)

            scope = (overlay.id, base.id)
            full = cast(
                dict[str, Any],
                store.discover("nebula", source_ids=scope, limit=20),
            )
            first = cast(
                dict[str, Any],
                store.discover("nebula", source_ids=scope, limit=3),
            )
            first_retrieval = cast(dict[str, Any], first["retrieval"])
            second = cast(
                dict[str, Any],
                store.discover(
                    "nebula",
                    source_ids=scope,
                    limit=20,
                    offset=3,
                    view_id=str(first_retrieval["view_id"]),
                ),
            )
            candidates = cast(list[dict[str, Any]], full["candidates"])

            self.assertEqual(
                candidates,
                first["candidates"] + second["candidates"],
            )
            self.assertEqual(
                first_retrieval["view_id"],
                cast(dict[str, Any], second["retrieval"])["view_id"],
            )
            self.assertEqual(overlay.id, next(item for item in candidates if item["name"] == "shadow")["source_id"])
            self.assertNotIn(excluded.id, {item["source_id"] for item in candidates})
            self.assertEqual(len(candidates), len({item["name"] for item in candidates}))

            changed.joinpath("SKILL.md").write_text(
                "---\nname: shadow\ndescription: Changed.\n---\nnebula changed\n",
                encoding="utf-8",
            )
            scan_local_source(store, base.id)
            with self.assertRaisesRegex(StoreError, "^stale_view$"):
                store.discover(
                    "nebula",
                    source_ids=scope,
                    view_id=str(first_retrieval["view_id"]),
                )

    def test_discovery_lexical_bound_does_not_cap_continuation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            source_root = temp / "source"
            make_catalog_skill(source_root, "alpha", body="nebula evidence\n")
            make_catalog_skill(source_root, "beta", body="nebula evidence\n")
            store = Store(temp / "catalog.sqlite3")
            store.initialize()
            source = store.add_local_source(source_root)
            scan_local_source(store, source.id)

            # search.lexical_candidates is kept for compatibility and no longer limits the word search: every match is read
            config = temp / "settings.toml"
            config.write_text("version = 1\n[search]\nlexical_candidates = 1\n")
            config.chmod(0o600)
            with patch.dict(os.environ, {"CAPALITH_CONFIG": str(config)}):
                result = cast(dict[str, Any], store.discover("nebula", limit=20))

            self.assertEqual(
                ["alpha", "beta"],
                sorted(candidate["name"] for candidate in result["candidates"]),
            )

    def test_discovery_scope_isolated_from_excluded_source_ranking(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            included_root = temp / "included"
            excluded_root = temp / "excluded"
            make_catalog_skill(included_root, "alpha", body="rare rare\n")
            make_catalog_skill(included_root, "beta", body="common\n")
            store = Store(temp / "catalog.sqlite3")
            store.initialize()
            included = store.add_local_source(included_root)
            scan_local_source(store, included.id)
            before = cast(
                dict[str, Any],
                store.discover("rare common", source_ids=(included.id,), limit=20),
            )

            for index in range(20):
                make_catalog_skill(
                    excluded_root,
                    f"excluded-{index}",
                    body="rare evidence\n",
                )
            excluded = store.add_local_source(excluded_root)
            scan_local_source(store, excluded.id)
            after = cast(
                dict[str, Any],
                store.discover("rare common", source_ids=(included.id,), limit=20),
            )

            self.assertEqual(before["candidates"], after["candidates"])
            self.assertEqual(
                cast(dict[str, Any], before["retrieval"])["view_id"],
                cast(dict[str, Any], after["retrieval"])["view_id"],
            )

    def test_discovery_schema_change_invalidates_continuation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            source_root = temp / "source"
            make_catalog_skill(source_root, "alpha", body="rare common\n")
            make_catalog_skill(source_root, "beta", body="rare common\n")
            store = Store(temp / "catalog.sqlite3")
            store.initialize()
            source = store.add_local_source(source_root)
            scan_local_source(store, source.id)
            first = cast(dict[str, Any], store.discover("rare", limit=1))
            retrieval = cast(dict[str, Any], first["retrieval"])

            with patch("capalith.store.SCHEMA_VERSION", SCHEMA_VERSION + 1):
                with self.assertRaisesRegex(StoreError, "^stale_view$"):
                    store.discover(
                        "rare",
                        limit=1,
                        offset=1,
                        view_id=str(retrieval["view_id"]),
                    )

    def test_v5_migration_rebuilds_active_search_and_preserves_history(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            lower_root = temp / "lower"
            preferred_root = temp / "preferred"
            disabled_root = temp / "disabled"
            make_catalog_skill(lower_root, "shadow", body="rare shadowed\n")
            make_catalog_skill(preferred_root, "alpha", body="rare rare\n")
            make_catalog_skill(preferred_root, "beta", body="common\n")
            make_catalog_skill(preferred_root, "shadow", body="neutral\n")
            history = make_catalog_skill(preferred_root, "history", body="neutral\n")
            make_catalog_skill(disabled_root, "disabled-hit", body="rare disabled\n")
            database = temp / "catalog.sqlite3"
            store = Store(database)
            store.initialize()
            lower = store.add_local_source(lower_root)
            preferred = store.add_local_source(preferred_root)
            disabled = store.add_local_source(disabled_root)
            for source in (lower, preferred, disabled):
                scan_local_source(store, source.id)
            store.set_source_status(disabled.id, "disabled")

            history.joinpath("SKILL.md").write_text(
                "---\nname: history\ndescription: History skill.\n---\nrare stale\n",
                encoding="utf-8",
            )
            scan_local_source(store, preferred.id)
            history_id = artifact_id(preferred.id, "history")
            historical_digest = current_artifact(store, history_id)["current_digest"]
            history.joinpath("SKILL.md").write_text(
                "---\nname: history\ndescription: History skill.\n---\nneutral\n",
                encoding="utf-8",
            )
            scan_local_source(store, preferred.id)

            with closing(sqlite3.connect(database)) as connection, connection:
                preserved_counts = tuple(
                    connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                    for table in ("artifact_versions", "catalog_entries", "catalog_fts")
                )
                connection.execute("DROP TABLE catalog_search_fts")
                connection.execute("DROP TABLE artifact_git_revisions")
                connection.execute("DROP TABLE current_git_revisions")
                connection.execute("PRAGMA user_version=5")

            migrated = Store(database)
            migrated.initialize()
            first = cast(dict[str, Any], migrated.discover("rare common", limit=1))
            retrieval = cast(dict[str, Any], first["retrieval"])
            continued = cast(
                dict[str, Any],
                migrated.discover(
                    "rare common",
                    limit=20,
                    offset=1,
                    view_id=str(retrieval["view_id"]),
                ),
            )
            inspection = current_artifact(migrated, history_id)

            self.assertEqual(
                ["alpha", "beta"],
                [item["name"] for item in first["candidates"] + continued["candidates"]],
            )
            self.assertIn(
                historical_digest,
                {version["digest"] for version in inspection["versions"]},
            )
            with closing(sqlite3.connect(database)) as connection, connection:
                self.assertEqual(
                    {"artifact_git_revisions", "current_git_revisions"},
                    {
                        row[0]
                        for row in connection.execute(
                            "SELECT name FROM sqlite_master "
                            "WHERE type='table' AND name IN (?,?)",
                            ("artifact_git_revisions", "current_git_revisions"),
                        )
                    },
                )
                self.assertEqual(
                    SCHEMA_VERSION,
                    connection.execute("PRAGMA user_version").fetchone()[0],
                )
                self.assertEqual(
                    preserved_counts,
                    tuple(
                        connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                        for table in ("artifact_versions", "catalog_entries", "catalog_fts")
                    ),
                )
                self.assertEqual(
                    {preferred.id},
                    {
                        row[0]
                        for row in connection.execute(
                            "SELECT DISTINCT a.source_id FROM catalog_search_fts AS f "
                            "JOIN artifacts AS a ON a.id=f.artifact_id"
                        )
                    },
                )
                self.assertEqual(
                    0,
                    connection.execute(
                        "SELECT COUNT(*) FROM catalog_search_fts "
                        "WHERE artifact_id=? AND content_digest=?",
                        (history_id, historical_digest),
                    ).fetchone()[0],
                )

    def test_discovery_history_does_not_change_frozen_continuation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            source_root = temp / "source"
            make_catalog_skill(source_root, "alpha", body="rare rare\n")
            make_catalog_skill(source_root, "beta", body="common\n")
            noise = make_catalog_skill(source_root, "noise", body="neutral\n")
            store = Store(temp / "catalog.sqlite3")
            store.initialize()
            source = store.add_local_source(source_root)
            scan_local_source(store, source.id)
            first = cast(dict[str, Any], store.discover("rare common", limit=1))
            retrieval = cast(dict[str, Any], first["retrieval"])

            for index in range(40):
                noise.joinpath("SKILL.md").write_text(
                    "---\nname: noise\ndescription: Noise skill.\n---\n# Noise\n"
                    f"rare history {index}\n",
                    encoding="utf-8",
                )
                scan_local_source(store, source.id)
            noise.joinpath("SKILL.md").write_text(
                "---\nname: noise\ndescription: Noise skill.\n---\n# Noise\nneutral\n",
                encoding="utf-8",
            )
            scan_local_source(store, source.id)

            continued = cast(
                dict[str, Any],
                store.discover(
                    "rare common",
                    limit=20,
                    offset=1,
                    view_id=str(retrieval["view_id"]),
                ),
            )

            self.assertEqual(["alpha"], [item["name"] for item in first["candidates"]])
            self.assertEqual(
                ["beta"], [item["name"] for item in continued["candidates"]]
            )

    def test_discovery_full_scope_ranks_after_precedence_collapse(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            lower_root = temp / "lower"
            preferred_root = temp / "preferred"
            make_catalog_skill(preferred_root, "alpha", body="rare rare\n")
            make_catalog_skill(preferred_root, "beta", body="common\n")
            for index in range(40):
                name = f"noise-{index}"
                make_catalog_skill(lower_root, name, body="rare shadowed\n")
                make_catalog_skill(preferred_root, name, body="neutral\n")

            store = Store(temp / "catalog.sqlite3")
            store.initialize()
            lower = store.add_local_source(lower_root)
            scan_local_source(store, lower.id)
            preferred = store.add_local_source(preferred_root)
            scan_local_source(store, preferred.id)

            preferred_only = cast(
                dict[str, Any],
                store.discover(
                    "rare common", source_ids=(preferred.id,), limit=20
                ),
            )
            full_scope = cast(
                dict[str, Any], store.discover("rare common", limit=20)
            )

            self.assertEqual(
                ["alpha", "beta"],
                [item["name"] for item in preferred_only["candidates"]],
            )
            self.assertEqual(
                preferred_only["candidates"], full_scope["candidates"]
            )

    def test_discovery_uses_one_snapshot_during_source_transition(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            alpha_root = temp / "alpha-source"
            beta_root = temp / "beta-source"
            make_catalog_skill(alpha_root, "alpha", body="nebula evidence\n")
            make_catalog_skill(beta_root, "beta", body="nebula evidence\n")
            database = temp / "catalog.sqlite3"
            store = Store(database)
            store.initialize()
            alpha_source = store.add_local_source(alpha_root)
            beta_source = store.add_local_source(beta_root)
            scan_local_source(store, alpha_source.id)
            scan_local_source(store, beta_source.id)
            with closing(sqlite3.connect(database)) as connection, connection:
                connection.execute("PRAGMA journal_mode=WAL")
            before = cast(dict[str, Any], store.discover("nebula"))

            transitioned = False

            def disable_beta(*arguments: Any) -> dict[str, object]:
                nonlocal transitioned
                Store(database).set_source_status(beta_source.id, "disabled")
                transitioned = True
                return build_discovery(*arguments)

            with patch(
                "capalith.store.build_discovery",
                side_effect=disable_beta,
            ):
                during = cast(dict[str, Any], store.discover("nebula"))

            self.assertTrue(transitioned)
            self.assertEqual(before, during)
            after = cast(dict[str, Any], Store(database).discover("nebula"))
            self.assertEqual(
                ["alpha"],
                [candidate["name"] for candidate in after["candidates"]],
            )

    def test_relationships_explain_search_and_expand_only_requirements(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            source_root = temp / "source"
            alpha = make_catalog_skill(
                source_root,
                "alpha",
                metadata={
                    "capalith.requires": "beta",
                    "capalith.complements": "delta",
                },
            )
            (alpha / "references").mkdir()
            (alpha / "references" / "guide.txt").write_text(
                "The nebula answer is here.\n", encoding="utf-8"
            )
            make_catalog_skill(
                source_root,
                "beta",
                metadata={"capalith.requires": "gamma"},
            )
            make_catalog_skill(source_root, "gamma")
            make_catalog_skill(source_root, "delta")
            store = Store(temp / "catalog.sqlite3")
            store.initialize()
            source = store.add_local_source(source_root)
            scan_local_source(store, source.id)

            result = cast(dict[str, Any], store.discover("nebula"))
            candidate = cast(list[dict[str, Any]], result["candidates"])[0]
            recommendation = cast(dict[str, Any], result["recommendation"])

            self.assertEqual("alpha", candidate["name"])
            self.assertEqual(hash_bundle(alpha).digest, candidate["content_digest"])
            self.assertEqual("references/guide.txt", candidate["matches"][0]["path"])
            self.assertEqual("The nebula answer is here.", candidate["matches"][0]["excerpt"])
            self.assertEqual(["complements", "requires"], [item["type"] for item in candidate["relationships"]])
            self.assertTrue(all(item["resolution"]["status"] == "resolved" for item in candidate["relationships"]))
            self.assertTrue(all(item["evidence"]["path"] == "SKILL.md" for item in candidate["relationships"]))
            self.assertEqual("ready", recommendation["status"])
            self.assertEqual(["gamma", "beta", "alpha"], [item["name"] for item in recommendation["skills"]])
            self.assertTrue(
                all(
                    item["source_id"] == source.id and item["skill_path"] == "SKILL.md"
                    for item in recommendation["skills"]
                )
            )


    def test_traversal_is_cycle_safe_and_keeps_unresolved_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            source_root = temp / "source"
            alpha = make_catalog_skill(
                source_root,
                "alpha",
                metadata={
                    "capalith.alternatives": "ghost",
                    "capalith.requires": "beta",
                },
            )
            beta = make_catalog_skill(
                source_root,
                "beta",
                metadata={"capalith.requires": "alpha"},
            )
            store = Store(temp / "catalog.sqlite3")
            store.initialize()
            source = store.add_local_source(source_root)
            scan_local_source(store, source.id)

            result = cast(
                dict[str, Any],
                store.traverse(
                    artifact_id(source.id, "alpha"),
                    hash_bundle(alpha).digest,
                    depth=3,
                ),
            )
            relationships = cast(list[dict[str, Any]], result["relationships"])

            self.assertEqual(3, len(relationships))
            self.assertEqual(
                {
                    (1, "alpha", "ghost"),
                    (1, "alpha", "beta"),
                    (2, "beta", "alpha"),
                },
                {
                    (
                        item["distance"],
                        item["declared_by"]["name"],
                        item["target_name"],
                    )
                    for item in relationships
                },
            )
            ghost = next(item for item in relationships if item["target_name"] == "ghost")
            self.assertEqual("missing", ghost["resolution"]["status"])
            self.assertNotIn("artifact_id", ghost["resolution"])
            inbound = cast(
                dict[str, Any],
                store.traverse(
                    artifact_id(source.id, "beta"),
                    hash_bundle(beta).digest,
                    relationship_types=("requires",),
                    direction="inbound",
                    depth=1,
                ),
            )
            self.assertEqual(
                [("alpha", "beta")],
                [
                    (item["declared_by"]["name"], item["target_name"])
                    for item in cast(list[dict[str, Any]], inbound["relationships"])
                ],
            )

    def test_unresolved_requirements_and_conflicts_block_recommendation(self) -> None:
        cases = (
            (
                "missing",
                [("alpha", "alpha", {"capalith.requires": "ghost"}, "nebula")],
                ("ghost",),
                "missing",
            ),
            (
                "ambiguous",
                [
                    ("alpha", "alpha", {"capalith.requires": "shared"}, "nebula"),
                    ("one", "shared", {}, ""),
                    ("two", "shared", {}, ""),
                ],
                ("shared",),
                "ambiguous",
            ),
            (
                "selected conflict",
                [
                    (
                        "alpha",
                        "alpha",
                        {
                            "capalith.requires": "beta",
                            "capalith.conflicts": "beta",
                        },
                        "nebula",
                    ),
                    ("beta", "beta", {}, ""),
                ],
                ("alpha", "beta"),
                "resolved",
            ),
        )
        for label, skills, uncertainty_terms, resolution_status in cases:
            with self.subTest(label=label), tempfile.TemporaryDirectory() as directory:
                temp = Path(directory)
                source_root = temp / "source"
                for bundle_path, name, metadata, body in skills:
                    make_catalog_skill(
                        source_root,
                        name,
                        bundle_path=bundle_path,
                        metadata=metadata,
                        body=f"{body}\n" if body else "",
                    )
                store = Store(temp / "catalog.sqlite3")
                store.initialize()
                source = store.add_local_source(source_root)
                scan_local_source(store, source.id)

                result = cast(dict[str, Any], store.discover("nebula"))
                recommendation = cast(dict[str, Any], result["recommendation"])
                candidates = cast(list[dict[str, Any]], result["candidates"])

                self.assertEqual("blocked", recommendation["status"])
                self.assertTrue(
                    any(
                        all(term in message for term in uncertainty_terms)
                        for message in recommendation["uncertainty"]
                    )
                )
                relationship = next(
                    item
                    for item in candidates[0]["relationships"]
                    if item["resolution"]["status"] == resolution_status
                )
                if resolution_status != "resolved":
                    self.assertNotIn("artifact_id", relationship["resolution"])

    def test_catalog_rejects_bytes_changed_after_hashing(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            bundle = Path(directory) / "alpha"
            bundle.mkdir()
            skill = bundle / "SKILL.md"
            skill.write_text(
                "---\nname: alpha\ndescription: Alpha.\n---\n# Alpha\n",
                encoding="utf-8",
            )
            manifest = hash_bundle(bundle)
            skill.write_text("changed after hashing\n", encoding="utf-8")
            descriptor = fs.open(bundle, fs.O_RDONLY | fs.O_DIRECTORY | fs.O_NOFOLLOW)
            try:
                with self.assertRaises(CatalogError):
                    extract_catalog(descriptor, manifest)
            finally:
                os.close(descriptor)


if __name__ == "__main__":
    unittest.main()
