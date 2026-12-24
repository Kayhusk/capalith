from __future__ import annotations

from tests.helpers import isolated_environment

from capalith import filesystem as fcntl
import errno
import json
import os
import subprocess
import sys
import tempfile
import unittest
from importlib.resources import files
from pathlib import Path
from unittest.mock import patch

import anyio
from mcp import ClientSession, StdioServerParameters, stdio_client
from mcp.shared.exceptions import MCPError
from mcp_types import TextResourceContents

from capalith.identity import BundleEntryError, hash_bundle
from capalith.onboarding import prepare_catalog
from capalith.store import Store, StoreError
from capalith.textsafe import visible
from tests.helpers import CATALOG_SETUP_MESSAGE, make_skill, open_descriptors, skipped_line
from tests.test_intake import git, make_git_remote


async def managed_call(args, environment, name="discover", arguments=None):
    parameters = StdioServerParameters(
        command=sys.executable, args=["-m", "capalith.mcp_server", *args], env=environment,
    )
    async with stdio_client(parameters) as streams:
        async with ClientSession(*streams) as session:
            await session.initialize()
            return await session.call_tool(name, {"query": "onboarding"} if arguments is None else arguments)


class OnboardingTests(unittest.TestCase):
    def test_failed_managed_setup_keeps_tools_available_and_requires_reconnect(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "skills"
            environment = {**os.environ, "XDG_DATA_HOME": str(root / "data")}
            args = ["--source", str(source)]

            async def exercise() -> None:
                parameters = StdioServerParameters(
                    command=sys.executable, args=["-m", "capalith.mcp_server", *args], env=environment,
                )
                async with stdio_client(parameters) as streams:
                    async with ClientSession(*streams) as session:
                        await session.initialize()
                        failed = await session.call_tool("discover", {"query": "new-marker"})
                        self.assertTrue(failed.is_error)
                        self.assertEqual(CATALOG_SETUP_MESSAGE, failed.content[0].text)
                        self.assertFalse((root / "data").exists())
                        make_skill(source, "new-marker")
                        repeated = await session.call_tool("discover", {"query": "new-marker"})
                        self.assertTrue(repeated.is_error)
                        self.assertEqual(failed.content, repeated.content)
                        self.assertFalse((root / "data").exists())
                        self.assertEqual(4, len((await session.list_tools()).tools))
                        report = await session.call_tool("config_show", {})
                        self.assertFalse(report.is_error)
                        self.assertEqual("setup_failed", report.structured_content["catalog"]["state"])
                        self.assertIsNone(report.structured_content["catalog"]["database_path"])
                result = await managed_call(args, environment, arguments={"query": "new-marker", "detail": "full"})
                self.assertFalse(result.is_error)
                self.assertEqual(["new-marker"], [c["name"] for c in result.structured_content["candidates"]])

            anyio.run(exercise)

    def test_source_connection_lists_tools_while_catalog_is_locked(self) -> None:
        """Index contention must never keep a host from discovering the tools."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "skills"
            make_skill(source, "startup-marker")
            environment = {**os.environ, "XDG_DATA_HOME": str(root / "data")}
            with patch.dict(os.environ, environment):
                database = prepare_catalog([source])
            before = database.read_bytes()

            async def exercise() -> None:
                with database.with_suffix(".lock").open("rb") as lock:
                    fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
                    try:
                        parameters = StdioServerParameters(
                            command=sys.executable,
                            args=["-m", "capalith.mcp_server", "--source", str(source)],
                            env=environment,
                        )
                        async with stdio_client(parameters) as streams:
                            async with ClientSession(*streams) as session:
                                with anyio.fail_after(60):     # the lock is never released: any wait for it ends here
                                    await session.initialize()
                                    listed = await session.list_tools()
                                self.assertEqual(
                                    ["discover", "inspect", "traverse", "config_show"],
                                    [tool.name for tool in listed.tools],
                                )
                                self.assertEqual(before, database.read_bytes())
                    finally:
                        fcntl.flock(lock.fileno(), fcntl.LOCK_UN)

            anyio.run(exercise)

    def test_discover_prepares_current_host_catalog_without_setup_calls(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            profile = root / "profile"
            bundle = make_skill(profile / "skills", "native-marker")
            before = hash_bundle(bundle)
            workspaces = [root / name for name in ("first", "second")]
            for workspace in workspaces:
                make_skill(workspace / ".agents/skills", workspace.name + "-marker")

            async def exercise() -> None:
                parameters = StdioServerParameters(
                    command=sys.executable, args=["-m", "capalith.mcp_server"],
                    env=isolated_environment({"PATH": os.environ["PATH"], "HOME": str(root),
                         "HERMES_HOME": str(profile), "XDG_DATA_HOME": str(root / "data")}),
                )
                async with stdio_client(parameters) as streams:
                    async with ClientSession(*streams) as session:
                        await session.initialize()
                        tools = {t.name: t for t in (await session.list_tools()).tools}
                        rejected = await session.call_tool("discover", {"query": "   "})
                        self.assertTrue(rejected.is_error)
                        self.assertFalse((root / "data").exists())
                        for workspace in workspaces:
                            result = await session.call_tool("discover", {
                                "query": "marker", "workspace": str(workspace), "limit": 1,
                            })
                            self.assertFalse(result.is_error, result)
                            page = result.structured_content
                            report = await session.call_tool("config_show", {})
                            self.assertEqual("context_change_only", report.structured_content["capabilities"]["automatic_refresh"])
                            database = Path(report.structured_content["catalog"]["database_path"])
                            stored = database.read_bytes()
                            next_page = await session.call_tool("discover", {
                                "query": "marker", "workspace": str(workspace), "limit": 1,
                                "view_id": page["retrieval"]["view_id"],
                                "offset": page["retrieval"]["next_offset"],
                            })
                            self.assertFalse(next_page.is_error, next_page)
                            self.assertEqual({"native-marker", workspace.name + "-marker"},
                                             {c["name"] for c in page["candidates"] + next_page.structured_content["candidates"]})
                            for invalid in ({"workspace": "relative"}, {"host_homes": {"hermes": "relative"}}, {"limit": 0}):
                                rejected = await session.call_tool("discover", {"query": "marker", **invalid})
                                self.assertTrue(rejected.is_error)
                            again = await session.call_tool("discover", {"query": "marker"})
                            self.assertFalse(again.is_error, again)
                            self.assertEqual(stored, database.read_bytes())
                        assert tools["discover"].annotations is not None
                        assert tools["inspect"].annotations is not None
                        self.assertFalse(tools["discover"].annotations.read_only_hint)
                        self.assertFalse(tools["discover"].annotations.destructive_hint)
                        self.assertTrue(tools["inspect"].annotations.read_only_hint)
            anyio.run(exercise)
            self.assertEqual(before, hash_bundle(bundle))

    def test_extra_sources_extend_defaults_and_can_be_cleared(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            native = make_skill(root / "profile/skills", "native-marker")
            extra = make_skill(root / "extra", "extra-marker")
            before = [hash_bundle(p) for p in (native, extra)]
            alias = root / "alias"
            alias.symlink_to(root / "extra", target_is_directory=True)

            async def exercise() -> None:
                parameters = StdioServerParameters(
                    command=sys.executable, args=["-m", "capalith.mcp_server"],
                    cwd=str(root),
                    env=isolated_environment({"PATH": os.environ["PATH"], "PYTHONPATH": str(Path.cwd()),
                         "HOME": str(root), "HERMES_HOME": str(root / "profile"),
                         "XDG_DATA_HOME": str(root / "data")}),
                )
                async with stdio_client(parameters) as streams:
                    async with ClientSession(*streams) as session:
                        await session.initialize()
                        result = await session.call_tool("discover", {
                            "query": "marker", "extra_source_paths": [str(root / "extra"), str(alias)],
                        })
                        self.assertFalse(result.is_error, result)
                        self.assertEqual({"native-marker", "extra-marker"},
                                         {c["name"] for c in result.structured_content["candidates"]})
                        report = await session.call_tool("config_show", {})
                        self.assertEqual(2, len(report.structured_content["sources"]))
                        database = Path(report.structured_content["catalog"]["database_path"])
                        stored = database.read_bytes()
                        for name in ("discover", "index_skills"):
                            mixed: dict[str, object] = {"source_paths": [str(root / "extra")], "extra_source_paths": []}
                            if name == "discover":
                                mixed["query"] = "marker"
                            rejected = await session.call_tool(name, mixed)
                            self.assertTrue(rejected.is_error)
                        rejected = await session.call_tool("discover", {"query": "marker", "extra_source_paths": ["relative"]})
                        self.assertTrue(rejected.is_error)
                        again = await session.call_tool("discover", {"query": "marker"})
                        self.assertEqual(2, len(again.structured_content["candidates"]))
                        self.assertEqual(stored, database.read_bytes())
                        cleared = await session.call_tool("discover", {"query": "marker", "extra_source_paths": []})
                        self.assertEqual(["native-marker"], [c["name"] for c in cleared.structured_content["candidates"]])
                        for arguments in (
                            {"source_paths": [str(root / "extra")]},
                            {"extra_source_paths": [str(root / "missing")]},
                        ):
                            result = await session.call_tool("index_skills", arguments)
                            if "source_paths" in arguments:
                                self.assertFalse(result.is_error, result)
                                explicit = await session.call_tool("discover", {"query": "marker"})
                                self.assertEqual(["extra-marker"], [c["name"] for c in explicit.structured_content["candidates"]])
                            else:
                                self.assertTrue(result.is_error)
                                blocked = await session.call_tool("discover", {"query": "marker"})
                                self.assertTrue(blocked.is_error)
                                report = await session.call_tool("config_show", {})
                                self.assertIn("source_unavailable:extra", report.structured_content["source_discovery"]["warnings"])
                        recovered = await session.call_tool("discover", {"query": "marker", "extra_source_paths": []})
                        self.assertEqual(["native-marker"], [c["name"] for c in recovered.structured_content["candidates"]])
            anyio.run(exercise)
            self.assertEqual(before, [hash_bundle(p) for p in (native, extra)])

    def test_connection_extra_sources_remain_lazy_across_reconnects(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            make_skill(root / "profile/skills", "native-marker")
            extra = make_skill(root / "extra", "extra-marker")
            data = root / "data"
            parameters = StdioServerParameters(
                command=sys.executable,
                args=["-m", "capalith.mcp_server", "--extra-source", str(extra.parent)],
                cwd=str(root),
                env=isolated_environment({"PATH": os.environ["PATH"], "PYTHONPATH": str(Path.cwd()),
                     "HOME": str(root), "HERMES_HOME": str(root / "profile"), "XDG_DATA_HOME": str(data)}),
            )

            async def exercise() -> None:
                for connection in range(2):
                    async with stdio_client(parameters) as streams:
                        async with ClientSession(*streams) as session:
                            await session.initialize()
                            if not connection:
                                self.assertFalse(data.exists())
                            result = await session.call_tool("discover", {"query": "marker"})
                            self.assertFalse(result.is_error, result)
                            self.assertEqual({"native-marker", "extra-marker"},
                                             {c["name"] for c in result.structured_content["candidates"]})
                self.assertEqual(1, len(list(data.rglob("*.sqlite3"))))
            anyio.run(exercise)

    def test_agent_can_connect_index_and_refresh_without_server_restart(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "skills"
            bundle = make_skill(source, "agent-first", b"first")
            before = hash_bundle(bundle)
            data = root / "data"

            async def exercise() -> None:
                parameters = StdioServerParameters(
                    command=sys.executable, args=["-m", "capalith.mcp_server"],
                    env=isolated_environment({"PATH": os.environ["PATH"], "HOME": str(root), "HERMES_HOME": str(root / "hermes"),
                         "XDG_DATA_HOME": str(data), "XDG_CONFIG_HOME": str(root/"config"), "XDG_CACHE_HOME": str(root/"cache")}),
                )
                async with stdio_client(parameters) as streams:
                    async with ClientSession(*streams) as session:
                        await session.initialize()
                        listed = {t.name: t for t in (await session.list_tools()).tools}
                        assert listed["index_skills"].annotations is not None
                        self.assertFalse(listed["index_skills"].annotations.read_only_hint)
                        report = await session.call_tool("config_show", {})
                        self.assertEqual("not_indexed", report.structured_content["catalog"]["state"])
                        self.assertFalse(data.exists())
                        missing = await session.call_tool("discover", {"query": "agent-first"})
                        self.assertTrue(missing.is_error)
                        indexed = await session.call_tool("index_skills", {"source_paths": [str(source)]})
                        self.assertFalse(indexed.is_error, indexed)
                        database = Path(indexed.structured_content["catalog"]["database_path"])
                        self.assertTrue(database.is_file())
                        self.assertEqual(before, hash_bundle(bundle))
                        for invalid in ({"source_paths": ["relative-skills"]}, {"workspace": "relative-workspace"}):
                            rejected = await session.call_tool("index_skills", invalid)
                            self.assertTrue(rejected.is_error)
                            retry = await session.call_tool("index_skills", {})
                            self.assertFalse(retry.is_error, retry)
                            self.assertEqual(str(database), retry.structured_content["catalog"]["database_path"])
                        first = await session.call_tool("discover", {"query": "agent-first", "detail": "full"})
                        self.assertFalse(first.is_error)
                        original = first.structured_content["candidates"][0]
                        (bundle / "references/data.bin").write_bytes(b"second")
                        refreshed = await session.call_tool("index_skills", {"source_paths": [str(source)]})
                        self.assertFalse(refreshed.is_error)
                        second = await session.call_tool("discover", {"query": "agent-first", "detail": "full"})
                        updated = second.structured_content["candidates"][0]
                        self.assertEqual(original["artifact_id"], updated["artifact_id"])
                        self.assertNotEqual(original["content_digest"], updated["content_digest"])
                        failed = await session.call_tool("index_skills", {"source_paths": [str(root / "missing")]})
                        self.assertTrue(failed.is_error)
                        unavailable = await session.call_tool("discover", {"query": "agent-first"})
                        self.assertTrue(unavailable.is_error)
                        self.assertEqual("index_required", unavailable.content[0].model_dump()["text"])
            anyio.run(exercise)

    def test_agent_automatically_indexes_host_locations_and_configured_roots(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            home, workspace = root / "home", root / "workspace"
            sources = [home / ".agents/skills", root / "claude/skills",
                       root / "hermes/skills", root / "external",
                       workspace / ".claude/skills", workspace / ".agents/skills",
                       workspace / ".hermes/skills", root / "hermes/created"]
            bundles = [make_skill(source, f"host-{i}") for i, source in enumerate(sources)]
            before = [hash_bundle(bundle) for bundle in bundles]
            (workspace / ".git").mkdir()
            (root / "hermes/config.yaml").write_text(
                "skills:\n  create_dir: created\n  external_dirs:\n    - ${EXTRA_SKILLS}\n"
            )
            # Host roots and linked bundles resolve to explicit canonical intake roots.
            (home / ".codex").mkdir()
            (home / ".codex/skills").symlink_to(sources[0], target_is_directory=True)
            linked = make_skill(root / "linked", "linked-skill")
            category = root / "category"
            categorized = make_skill(category, "categorized-skill")
            (sources[0] / "category").symlink_to(category, target_is_directory=True)
            (category / "nested").mkdir()
            (category / "nested/linked-skill").symlink_to(linked, target_is_directory=True)
            (category / "cycle").symlink_to(sources[0], target_is_directory=True)
            (category / "broken").symlink_to(root / "missing", target_is_directory=True)
            make_skill(root / "unrelated", "not-selected")

            async def exercise() -> None:
                parameters = StdioServerParameters(
                    command=sys.executable, args=["-m", "capalith.mcp_server"], cwd=str(workspace),
                    env=isolated_environment({**os.environ, "PYTHONPATH": str(Path.cwd()), "HOME": str(home),
                         "HERMES_HOME": str(root / "hermes"), "CLAUDE_CONFIG_DIR": str(root / "claude"),
                         "CODEX_HOME": str(home / ".codex"), "EXTRA_SKILLS": "../external",
                         "XDG_DATA_HOME": str(root / "data")}),
                )
                async with stdio_client(parameters) as streams:
                    async with ClientSession(*streams) as session:
                        await session.initialize()
                        status = await session.call_tool("config_show", {})
                        self.assertFalse(status.is_error, status)
                        self.assertFalse((root / "data").exists())
                        indexed = await session.call_tool("index_skills", {})
                        self.assertFalse(indexed.is_error, indexed)
                        content = indexed.structured_content
                        self.assertEqual({str(p) for p in sources} | {str(category), str(linked)},
                                         {s["locator"] for s in content["sources"]})
                        self.assertEqual(len(sources) + 2, len(content["sources"]))
                        self.assertEqual([], content["source_discovery"]["warnings"])
                        report = await session.call_tool("discover", {"query": "host", "limit": 20})
                        self.assertEqual(len(sources), len(report.structured_content["candidates"]))
                        absent = await session.call_tool("discover", {"query": "not-selected"})
                        self.assertEqual([], absent.structured_content["candidates"])
                        for skill in (linked, categorized):
                            match = await session.call_tool("discover", {"query": skill.name})
                            self.assertEqual(skill.name, match.structured_content["candidates"][0]["name"])
            anyio.run(exercise)
            self.assertEqual(before, [hash_bundle(bundle) for bundle in bundles])

    def test_agent_context_overrides_server_cwd_and_survives_project_switch(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            server_cwd, first, second = [root / p for p in ("installation", "first", "second")]
            home, profile = root / "home", root / "custom-profile"
            profile_skill = make_skill(profile / "created", "profile-marker")
            profile.joinpath("config.yaml").write_text("skills:\n  create_dir: created\n")
            decoy = make_skill(home / ".hermes/skills", "wrong-profile")
            homes = {"hermes": str(profile), "claude": str(root / "custom-claude"),
                     "codex": str(root / "custom-codex")}
            other_roots = [Path(homes[host]) / "skills" for host in ("claude", "codex")]
            for source in other_roots:
                make_skill(source, source.parent.name + "-marker")
            make_skill(server_cwd / ".agents/skills", "wrong-workspace")
            for workspace in (first, second):
                make_skill(workspace / ".agents/skills", workspace.name + "-marker")
            before = hash_bundle(profile_skill)

            async def exercise() -> None:
                parameters = StdioServerParameters(
                    command=sys.executable, args=["-m", "capalith.mcp_server"], cwd=str(server_cwd),
                    env=isolated_environment({"PATH": os.environ["PATH"], "PYTHONPATH": str(Path.cwd()),
                         "HOME": str(home), "XDG_DATA_HOME": str(root / "data")}),
                )
                async with stdio_client(parameters) as streams:
                    async with ClientSession(*streams) as session:
                        await session.initialize()
                        for workspace in (first, second):
                            arguments: dict[str, object] = {"workspace": str(workspace)}
                            if workspace == first:
                                arguments["host_homes"] = homes
                            indexed = await session.call_tool("index_skills", arguments)
                            self.assertFalse(indexed.is_error, indexed)
                            result = indexed.structured_content
                            self.assertEqual(str(workspace), result["source_discovery"]["workspace"])
                            self.assertEqual(homes, result["source_discovery"]["host_homes"])
                            self.assertEqual(
                                {str(profile / "created"), str(workspace / ".agents/skills"),
                                 *(str(p) for p in other_roots)},
                                {s["locator"] for s in result["sources"]},
                            )
                            found = await session.call_tool("discover", {"query": "marker", "limit": 10})
                            self.assertEqual({"profile-marker", workspace.name + "-marker",
                                              "custom-claude-marker", "custom-codex-marker"},
                                             {c["name"] for c in found.structured_content["candidates"]})
                            database = result["catalog"]["database_path"]
                            rejected = await session.call_tool("index_skills", {
                                "host_homes": {"hermes": "relative-profile"},
                            })
                            self.assertTrue(rejected.is_error)
                            refreshed = await session.call_tool("index_skills", {})
                            self.assertFalse(refreshed.is_error, refreshed)
                            self.assertEqual(database, refreshed.structured_content["catalog"]["database_path"])
                        stale = await session.call_tool("discover", {"query": "first"})
                        self.assertEqual([], stale.structured_content["candidates"])
            anyio.run(exercise)
            self.assertEqual(before, hash_bundle(profile_skill))
            self.assertTrue(decoy.is_dir())

    def test_native_project_context_precedes_server_cwd_but_not_explicit_workspace(self) -> None:
        from capalith.onboarding import discover_sources

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            native, explicit = root / "native", root / "explicit"
            for workspace in (native, explicit):
                make_skill(workspace / ".agents/skills", workspace.name)
            with patch.dict(os.environ, isolated_environment({"HOME": str(root), "HERMES_HOME": str(root / "hermes"),
                                         "CLAUDE_CONFIG_DIR": str(root / "claude"),
                                         "CODEX_HOME": str(root / "codex"),
                                         "CLAUDE_PROJECT_DIR": str(native)})):
                self.assertEqual(str(native), discover_sources()["workspace"])
                self.assertEqual(str(explicit), discover_sources(explicit)["workspace"])

    def test_project_links_stay_inside_the_project_or_the_users_skill_folders(self) -> None:
        from capalith.onboarding import discover_sources

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            project, other, elsewhere = root / "project", root / "other-project", root / "elsewhere"
            (project / ".git").mkdir(parents=True)
            (other / ".git").mkdir(parents=True)
            skills = project / ".claude/skills"
            make_skill(skills, "own-skill")
            shared = make_skill(project / "shared", "shared-skill")
            personal = make_skill(root / "home/.claude/skills", "personal-skill")
            developed = make_skill(root / "development", "developed-skill")
            make_skill(elsewhere, "elsewhere-skill")
            for link, target in (
                (skills / "shared", shared), (skills / "personal", personal), (skills / "developed", developed),
                (skills / "elsewhere", elsewhere), (personal.parent / "developed", developed),
            ):
                link.symlink_to(target, target_is_directory=True)
            (other / ".claude").mkdir()
            (other / ".claude/skills").symlink_to(elsewhere, target_is_directory=True)
            homes = {host: root / "home" / f".{host}" for host in ("hermes", "claude", "codex")}
            with patch.dict(os.environ, isolated_environment({"HOME": str(root / "home")})):
                found = discover_sources(project, homes)
                self.assertEqual({str(p) for p in (skills, shared, personal, developed, personal.parent)},
                                 {source["path"] for source in found["sources"]})
                self.assertEqual([f"project_link_skipped: cannot use {skills / 'elsewhere'}: "
                                  "it links outside the project and your own skill folders"], found["warnings"])
                found = discover_sources(other, homes)
                self.assertNotIn(str(elsewhere), {source["path"] for source in found["sources"]})
                self.assertEqual([f"project_link_skipped: cannot use {other / '.claude/skills'}: "
                                  "it links outside the project and your own skill folders"], found["warnings"])

    def test_discovery_does_not_promote_bundle_support_links_to_sources(self) -> None:
        from capalith.onboarding import discover_sources

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            bundle = make_skill(root / "source", "primary")
            outside = make_skill(root / "outside", "support-not-installed")
            (bundle / "references/other").symlink_to(outside, target_is_directory=True)
            (bundle / "other").symlink_to(outside, target_is_directory=True)
            (root / ".agents").mkdir()
            (root / ".agents/skills").symlink_to(bundle, target_is_directory=True)
            with patch.dict(os.environ, isolated_environment({"HOME": str(root), "HERMES_HOME": str(root / "hermes"),
                                         "CLAUDE_CONFIG_DIR": str(root / "claude"),
                                         "CODEX_HOME": str(root / "codex")})):
                for marker_is_directory in (False, True):
                    if marker_is_directory:
                        (bundle / "SKILL.md").unlink()
                        (bundle / "SKILL.md").mkdir()
                    with self.subTest(marker_is_directory=marker_is_directory):
                        found = discover_sources(root)
                        sources = found["sources"]
                        assert isinstance(sources, list)
                        self.assertEqual([str(bundle)], [s["path"] for s in sources])

    def test_setup_directory_swaps_do_not_write_selected_sources(self) -> None:
        for phase in ("mkdir", "lock"):
            with self.subTest(phase=phase), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                selected = root / "selected"
                bundle = make_skill(selected)
                before = hash_bundle(bundle)
                paths = sorted(p.relative_to(bundle) for p in bundle.rglob("*"))
                data = root / "data"
                data.mkdir()
                swapped = False
                from capalith import filesystem as fs
                original_open, original_mkdir = fs.open, fs.mkdir

                def swap() -> None:
                    nonlocal swapped
                    target = data if phase == "mkdir" else data / "capalith/catalogs"
                    # Windows pins held directory names and refuses the swap itself.
                    swapped = True
                    target.rename(root / "parked")
                    target.symlink_to(bundle, target_is_directory=True)

                def open_at(path, *args, **kwargs):
                    if phase == "lock" and str(path).endswith(".lock") and not swapped:
                        swap()
                    return original_open(path, *args, **kwargs)

                def mkdir_at(path, *args, **kwargs):
                    if phase == "mkdir" and Path(path).name == "capalith" and not swapped:
                        swap()
                    return original_mkdir(path, *args, **kwargs)

                descriptors = open_descriptors()
                with patch.dict(os.environ, {"XDG_DATA_HOME": str(data)}), \
                     patch("capalith.filesystem.open", side_effect=open_at), \
                     patch("capalith.filesystem.mkdir", side_effect=mkdir_at):
                    with self.assertRaises((OSError, StoreError)):
                        prepare_catalog([selected])
                self.assertTrue(swapped)
                self.assertEqual(descriptors, open_descriptors())
                self.assertEqual(paths, sorted(p.relative_to(bundle) for p in bundle.rglob("*")))
                self.assertEqual(before, hash_bundle(bundle))

    def test_failed_refresh_preserves_the_previous_source_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            selected = root / "selected"
            make_skill(selected)
            with patch.dict(os.environ, {"XDG_DATA_HOME": str(root / "data")}):
                database = prepare_catalog([selected])
                before = database.read_bytes()
                shortage = OSError(errno.EMFILE, os.strerror(errno.EMFILE))
                with patch("capalith.identity._hash_file", side_effect=shortage), self.assertRaises(BundleEntryError):
                    prepare_catalog([selected])
                self.assertEqual(before, database.read_bytes())
                self.assertEqual(database, prepare_catalog([selected]))
                self.assertEqual(1, len(Store(database, read_only=True).list_sources()))

    def test_search_finds_the_other_skills_and_names_the_one_left_out(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source = root / "skills"
            make_skill(source, "kept-skill")
            bundle = make_skill(source, "linked-skill")
            (bundle / "references/linked").symlink_to(bundle / "SKILL.md")
            link, reason = bundle / "references/linked", "symbolic links are not supported"
            homes = {host: str(root / host) for host in ("hermes", "claude", "codex")}

            async def exercise() -> None:
                for extra, arguments in ((["--source", str(source)], {}),
                                         ([], {"source_paths": [str(source)], "host_homes": homes})):
                    with self.subTest(mode=extra or "automatic"):
                        parameters = StdioServerParameters(
                            command=sys.executable, args=["-m", "capalith.mcp_server", *extra],
                            env={**os.environ, "XDG_DATA_HOME": str(root / "data")},
                        )
                        async with stdio_client(parameters) as streams:
                            async with ClientSession(*streams) as session:
                                await session.initialize()
                                found = await session.call_tool("discover", {"query": "kept-skill", **arguments})
                                self.assertFalse(found.is_error, found.content)
                                content = found.structured_content
                                self.assertEqual("kept-skill", content["candidates"][0]["name"])
                                self.assertEqual(skipped_line(link, reason), content["skipped"])
                                self.assertTrue(found.content[0].text.endswith(content["skipped"]))
                                report = await session.call_tool("config_show", {})
                                self.assertEqual([f"cannot use {link}: {reason}"], report.structured_content["catalog"]["skipped_skills"])
            anyio.run(exercise)

    def test_a_skill_with_invalid_front_matter_is_named_until_it_is_corrected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            make_skill(root / "skills", "kept-skill")
            broken = make_skill(root / "skills", "broken-skill") / "SKILL.md"
            broken.write_text("---\nname: broken-skill\ndescription: Use when: the user asks\n---\n")
            reason = "line 3 has a colon inside the description; put the description in quotes"

            async def exercise() -> None:
                parameters = StdioServerParameters(command=sys.executable, args=["-m", "capalith.mcp_server"],
                                                   env={**os.environ, "XDG_DATA_HOME": str(root / "data")})
                async with stdio_client(parameters) as streams:
                    async with ClientSession(*streams) as session:
                        await session.initialize()
                        found = await session.call_tool("discover", {
                            "query": "broken-skill", "source_paths": [str(root / "skills")],
                            "host_homes": {host: str(root / host) for host in ("hermes", "claude", "codex")}})
                        self.assertEqual(skipped_line(broken, reason), found.structured_content["skipped"])
                        self.assertTrue(found.content[0].text.endswith(found.structured_content["skipped"]))
                        for tool in ("config_show", "index_skills"):
                            report = await session.call_tool(tool, {})
                            self.assertEqual([f"cannot use {broken}: {reason}"], report.structured_content["catalog"]["skipped_skills"], tool)
                        broken.write_text('---\nname: broken-skill\ndescription: "Use when: the user asks"\n---\n')
                        report = await session.call_tool("index_skills", {})
                        self.assertNotIn("skipped_skills", report.structured_content["catalog"])
                        found = await session.call_tool("discover", {"query": "broken-skill"})
                        self.assertEqual("exact", found.structured_content["status"])
                        self.assertNotIn("skipped", found.structured_content)
            anyio.run(exercise)

    def test_source_option_follows_skill_links_and_source_paths_names_them(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source = root / "skills"
            make_skill(source, "real-skill")
            linked = make_skill(root / "elsewhere", "linked-skill")
            (source / "linked-skill").symlink_to(linked, target_is_directory=True)
            environment = {**os.environ, "XDG_DATA_HOME": str(root / "data")}
            query = {"query": "linked-skill"}
            for arguments, selection in ((["--source", str(source)], {}),
                                         ([], {"source_paths": [str(source), str(linked.parent)]})):
                with self.subTest(arguments=arguments, selection=selection):
                    result = anyio.run(managed_call, arguments, environment, "discover", {**query, **selection})
                    self.assertFalse(result.is_error, result.content)
                    self.assertEqual("exact", result.structured_content["status"], result.content)
                    self.assertEqual(str(linked / "SKILL.md"), result.structured_content["candidates"][0]["read"])
                    self.assertNotIn("skipped", result.structured_content)
            result = anyio.run(managed_call, [], environment, "discover", {**query, "source_paths": [str(source)]})
            self.assertNotEqual("exact", result.structured_content["status"])
            self.assertEqual(skipped_line(source / "linked-skill", "it links outside the folders in source_paths; "
                                          "add its target there to search it"), result.structured_content["skipped"])

    @unittest.skipIf(os.name == "nt" or getattr(os, "geteuid", lambda: 0)() == 0, "POSIX non-root folder permissions")
    def test_a_folder_that_cannot_be_read_is_named_and_the_other_skills_are_found(self) -> None:
        # 0600 can be listed but not entered, 0 not even listed.
        for mode in (0o600, 0):
            for selection in ("source", "extra", "host", "host folder itself", "plain folder"):
                with self.subTest(mode=oct(mode), selection=selection), tempfile.TemporaryDirectory() as directory:
                    root = Path(directory).resolve()
                    home, project = root / "home", root / "project"
                    (project / ".git").mkdir(parents=True)
                    skills = home / ".claude/skills" if selection.startswith("host") else root / "skills"
                    make_skill(skills, "kept-skill")
                    if selection == "host folder itself":
                        closed = named = home / ".codex/skills"
                        make_skill(closed, "closed-skill")
                    elif selection == "plain folder":           # not a link: a category folder of the source
                        closed = skills / "category"
                        inside = make_skill(closed, "closed-skill")
                        named = inside if mode else closed
                    else:
                        closed, named = make_skill(root / "elsewhere", "closed-skill"), skills / "linked-skill"
                        named.symlink_to(closed, target_is_directory=True)
                    arguments = {"source": ["--source", str(skills)], "extra": ["--extra-source", str(skills)],
                                 "plain folder": ["--extra-source", str(skills)]}.get(selection, [])
                    query = {"query": "kept-skill", **({} if selection == "source" else {"workspace": str(project)})}
                    environment = isolated_environment({"PATH": os.environ["PATH"], "HOME": str(home), "XDG_DATA_HOME": str(root / "data")})
                    closed.chmod(mode)
                    try:
                        result = anyio.run(managed_call, arguments, environment, "discover", query)
                    finally:
                        closed.chmod(0o700)
                    self.assertFalse(result.is_error, result.content)
                    self.assertEqual("exact", result.structured_content["status"])
                    self.assertEqual(skipped_line(named, "Permission denied"), result.structured_content.get("skipped"))

    @unittest.skipUnless(sys.platform == "linux", "a folder name that is not UTF-8 needs Linux")
    def test_a_folder_whose_name_is_not_text_is_named_and_the_other_skills_are_found(self) -> None:
        reason = "its real path is not valid UTF-8"
        for selection in ("project", "project folder itself", "project path", "host", "source", "extra"):
            with self.subTest(selection=selection), tempfile.TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                home, project = root / "home", root / ("project-\udcff" if selection == "project path" else "project")
                (project / ".git").mkdir(parents=True)
                make_skill(home / ".claude/skills", "kept-skill")
                skills = {"project": project / ".claude/skills", "host": home / ".claude/skills"}.get(selection, root / "skills")
                if selection == "project folder itself":
                    make_skill(project / "shared-\udcff", "odd-skill")
                    named = project / ".claude/skills"
                    named.parent.mkdir()
                    named.symlink_to(project / "shared-\udcff", target_is_directory=True)
                elif selection == "project path":
                    named = project / ".claude/skills"
                    make_skill(named, "odd-skill")
                else:
                    make_skill(project / "shared-\udcff", "odd-skill")
                    if selection != "host":
                        make_skill(skills, "kept-skill")
                    named = skills / "shared"
                    named.symlink_to(project / "shared-\udcff", target_is_directory=True)
                arguments = {"source": ["--source", str(skills)], "extra": ["--extra-source", str(skills)]}.get(selection, [])
                environment = isolated_environment({"PATH": os.environ["PATH"], "HOME": str(home), "XDG_DATA_HOME": str(root / "data"),
                                                    "CLAUDE_PROJECT_DIR": str(project)})
                result = anyio.run(managed_call, arguments, environment, "discover", {"query": "kept-skill"})
                self.assertFalse(result.is_error, result.content)
                self.assertEqual("exact", result.structured_content["status"])
                self.assertEqual(skipped_line(named, reason), result.structured_content.get("skipped"))
                if not arguments:           # the same report as config_show, once the catalog is there
                    report = anyio.run(managed_call, [], environment, "index_skills", {})
                    self.assertEqual([f"cannot use {visible(named)}: {reason}"], report.structured_content["catalog"]["skipped_skills"])

    @unittest.skipUnless(sys.platform == "linux", "a folder name that is not UTF-8 needs Linux")
    def test_the_source_report_of_a_project_whose_name_is_not_text_can_be_sent(self) -> None:
        from capalith.onboarding import discover_sources

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            project = root / "project-\udcff"
            make_skill(project / ".claude/skills", "odd-skill")
            (project / ".git").mkdir()
            with patch.dict(os.environ, isolated_environment({"HOME": str(root / "home")})):
                found = discover_sources(project)
            json.dumps(found, ensure_ascii=False).encode("utf-8")
            self.assertEqual(f"{root}/project-\\udcff", found["workspace"])
            self.assertIn(f"{root}/project-\\udcff/.claude/skills", found["searched"])
            self.assertEqual([f"folder_skipped: cannot use {root}/project-\\udcff/.claude/skills: its real path is not valid UTF-8"],
                             found["warnings"])

    @unittest.skipUnless(sys.platform == "linux", "a folder name that is not UTF-8 needs Linux")
    def test_an_added_folder_whose_name_is_not_text_still_stops_the_setup(self) -> None:
        from capalith.onboarding import discover_sources

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            added = root / "added-\udcff"
            make_skill(added, "added-skill")
            with patch.dict(os.environ, isolated_environment({"HOME": str(root / "home")})):
                skipped = []
                found = discover_sources(root, extra_paths=[added], skipped=skipped)
            self.assertEqual((["source_unavailable:extra"], [], []), (found["warnings"], found["sources"], skipped))

    @unittest.skipIf(os.name == "nt" or getattr(os, "geteuid", lambda: 0)() == 0, "POSIX non-root folder permissions")
    def test_an_added_folder_that_cannot_be_read_still_stops_the_setup(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            make_skill(root / "home/.claude/skills", "kept-skill")
            added = root / "added"
            make_skill(added, "added-skill")
            environment = isolated_environment({"PATH": os.environ["PATH"], "HOME": str(root / "home"), "XDG_DATA_HOME": str(root / "data")})
            added.chmod(0o600)
            try:
                result = anyio.run(managed_call, ["--extra-source", str(added)], environment, "discover",
                                   {"query": "kept-skill", "workspace": str(root)})
            finally:
                added.chmod(0o700)
            self.assertTrue(result.is_error)
            self.assertIn("catalog_setup_failed", result.content[0].text)

    def test_simultaneous_connections_share_registration_and_priority(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first, second = root / "first", root / "second"
            make_skill(first, "shared-name", b"first")
            make_skill(second, "shared-name", b"second")
            data = root / "data"
            command = [
                "--source", str(first), "--source", str(second), "--source", str(first),
            ]
            async def search() -> None:
                result = await managed_call(command, {**os.environ, "XDG_DATA_HOME": str(data)})
                self.assertFalse(result.is_error)

            async def concurrent() -> None:
                async with anyio.create_task_group() as group:
                    group.start_soon(search)
                    group.start_soon(search)

            anyio.run(concurrent)
            databases = list(data.rglob("*.sqlite3"))
            self.assertEqual(1, len(databases))
            store = Store(databases[0], read_only=True)
            sources = store.list_sources()
            self.assertEqual(2, len(sources))
            candidates = store.discover("shared-name")["candidates"]
            assert isinstance(candidates, list)
            self.assertEqual(1, len(candidates))
            winner = next(s for s in sources if s.id == candidates[0]["source_id"])
            self.assertEqual(str(first), winner.locator)

    def test_managed_catalog_refuses_unselected_sources(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            selected = root / "selected"
            other = root / "other"
            make_skill(selected, "selected-skill")
            make_skill(other, "other-skill")
            with patch.dict(os.environ, {"XDG_DATA_HOME": str(root / "data")}):
                database = prepare_catalog([selected])
                Store(database).add_local_source(other)
                before = database.read_bytes()
                with self.assertRaises(StoreError):
                    prepare_catalog([selected])
                self.assertEqual(before, database.read_bytes())

    def test_bad_setup_is_redacted_and_does_not_write_sources(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            data = root / "data"
            skill = make_skill(root / "skills")
            before = hash_bundle(skill)
            existing = root / "existing.sqlite3"
            existing.write_bytes(b"operator owned")
            setup_cases = [
                ["--source", str(root / "missing")],
                ["--source", str(root)],
                ["--git", "https://user:secret@example.invalid/repo", "refs/heads/main"],
                ["--git", "https://example.invalid/repo", "main"],
            ]
            for args in setup_cases:
                with self.subTest(args=args):
                    result = anyio.run(managed_call, args, {**os.environ, "XDG_DATA_HOME": str(data)})
                    self.assertTrue(result.is_error)
                    self.assertEqual(CATALOG_SETUP_MESSAGE, result.content[0].text)
                    self.assertFalse(data.exists())
            cases = [
                (["--db", str(existing), "--source", str(skill)], 2),
                (["--db", str(existing), "--extra-source", str(skill)], 2),
                (["--source", str(skill), "--extra-source", str(skill)], 2),
                (["--git", "https://example.invalid/repo", "refs/heads/main", "--extra-source", str(skill)], 2),
                (["--extra-source", "relative"], 2),
            ]
            for args, expected_code in cases:
                with self.subTest(args=args):
                    result = subprocess.run(
                        [sys.executable, "-m", "capalith.mcp_server", *args],
                        input=b"", capture_output=True,
                        env={**os.environ, "XDG_DATA_HOME": str(data)}, timeout=60,
                    )
                    self.assertEqual(expected_code, result.returncode)
                    self.assertNotIn(b"secret", result.stderr)
                    self.assertEqual(b"", result.stdout)
                    self.assertFalse(data.exists())
            self.assertEqual(before, hash_bundle(skill))
            self.assertEqual(b"operator owned", existing.read_bytes())

    def test_git_connection_indexes_selected_ref_without_manual_registration(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            work, remote = make_git_remote(root)
            make_skill(work, "git-onboarding")
            git("-C", work, "add", ".")
            git("-C", work, "commit", "-m", "add skill")
            git("-C", work, "push", "origin", "main")
            data = root / "data"
            result = anyio.run(managed_call,
                ["--git", remote.as_uri(), "refs/heads/main"],
                {**os.environ, "XDG_DATA_HOME": str(data)},
            )
            self.assertFalse(result.is_error)
            databases = list(data.rglob("*.sqlite3"))
            self.assertEqual(1, len(databases))
            store = Store(databases[0], read_only=True)
            candidates = store.discover("git-onboarding")["candidates"]
            assert isinstance(candidates, list)
            self.assertEqual(["git-onboarding"], [c["name"] for c in candidates])
            source = store.list_sources()[0]
            self.assertEqual("refs/heads/main", source.requested_ref)
            revision = store.git_source_snapshot(source.id).revision
            assert revision is not None
            self.assertEqual(
                git("-C", work, "rev-parse", "HEAD").stdout.strip().decode(),
                revision.resolved_commit,
            )

    def test_bundled_guidance_is_available_without_host_skill_install(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "missing.sqlite3"

            async def exercise() -> None:
                parameters = StdioServerParameters(
                    command=sys.executable,
                    args=["-m", "capalith.mcp_server", "--db", str(database)],
                )
                async with stdio_client(parameters) as streams:
                    async with ClientSession(*streams) as session:
                        initialized = await session.initialize()
                        self.assertIn("Call only the tools the task needs.", initialized.instructions or "")
                        resources = await session.list_resources()
                        self.assertEqual(
                            {"capalith://guide/SKILL.md", "capalith://guide/references/operations.md"},
                            {resource.uri for resource in resources.resources},
                        )
                        for resource in resources.resources:
                            relative = resource.uri.removeprefix("capalith://guide/")
                            expected = files("capalith").joinpath("skills/capalith", relative).read_text(encoding="utf-8")
                            result = await session.read_resource(resource.uri)
                            content = result.contents[0]
                            assert isinstance(content, TextResourceContents)
                            self.assertEqual(expected, content.text)
                        with self.assertRaises(MCPError):
                            await session.read_resource("capalith://guide/../../store.py")
            anyio.run(exercise)
            self.assertFalse(database.exists())

    def test_source_connection_prepares_and_refreshes_catalog(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "skills"
            bundle = make_skill(source, "onboarding-demo", b"first version")
            before = hash_bundle(bundle)
            data = root / "data"
            environment = {**os.environ, "XDG_DATA_HOME": str(data)}
            args = ["-m", "capalith.mcp_server", "--source", str(source)]
            started = subprocess.run(
                [sys.executable, *args], input=b"", capture_output=True,
                env=environment, timeout=60,
            )
            self.assertEqual(0, started.returncode, started.stderr.decode())
            self.assertEqual(b"", started.stdout)
            self.assertFalse(data.exists())

            async def search() -> tuple[str, str, Path]:
                catalogs_before = {p: p.read_bytes() for p in data.rglob("*.sqlite3")}
                parameters = StdioServerParameters(
                    command=sys.executable, args=args, env=environment,
                )
                async with stdio_client(parameters) as streams:
                    async with ClientSession(*streams) as session:
                        await session.initialize()
                        report = await session.call_tool("config_show", {})
                        self.assertFalse(report.is_error)
                        config = report.structured_content
                        assert config is not None
                        self.assertEqual([], config["sources"])
                        self.assertEqual("not_indexed", config["catalog"]["state"])
                        self.assertIsNone(config["catalog"]["database_path"])
                        self.assertEqual(catalogs_before, {p: p.read_bytes() for p in data.rglob("*.sqlite3")})
                        result = await session.call_tool("discover", {"query": "onboarding-demo", "detail": "full"})
                        self.assertFalse(result.is_error)
                        assert result.structured_content is not None
                        candidates = result.structured_content["candidates"]
                        self.assertEqual(["onboarding-demo"], [item["name"] for item in candidates])
                        report = await session.call_tool("config_show", {})
                        config = report.structured_content
                        assert config is not None
                        self.assertEqual(1, len(config["sources"]))
                        self.assertEqual("first_catalog_call_per_connection", config["automatic_behavior"]["source_scan"])
                        self.assertEqual("ready", config["catalog"]["state"])
                        database = Path(config["catalog"]["database_path"])
                        self.assertTrue(database.is_relative_to(data))
                        stored_before = database.read_bytes()
                        again = await session.call_tool("discover", {"query": "onboarding-demo", "detail": "full"})
                        self.assertEqual(result.structured_content, again.structured_content)
                        self.assertEqual(stored_before, database.read_bytes())
                        match = candidates[0]
                        return match["artifact_id"], match["content_digest"], database

            first_id, first_digest, database = anyio.run(search)
            self.assertEqual(before, hash_bundle(bundle))
            (bundle / "references" / "data.bin").write_bytes(b"second version")
            second_id, second_digest, second_database = anyio.run(search)
            self.assertEqual(database, second_database)
            self.assertEqual(first_id, second_id)
            self.assertNotEqual(first_digest, second_digest)
            self.assertEqual(1, len(Store(database, read_only=True).list_sources()))


if __name__ == "__main__":
    unittest.main()
