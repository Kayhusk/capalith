"""Observable readiness and single-preparation behavior under the SDK's cancellation scopes."""
from __future__ import annotations

from tests.helpers import isolated_environment

import asyncio
from capalith import filesystem as fcntl
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import anyio
import mcp_types as types

from capalith.mcp_server import create_server
from capalith.onboarding import prepare_catalog
from tests.helpers import make_skill


class PreparationEdges(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "skills"
        make_skill(self.source, "edge-fixture")
        config = self.root / "settings.toml"
        config.write_text("[semantic]\nenabled=false\n")
        config.chmod(0o600)
        self.environment = patch.dict(os.environ, isolated_environment({"PATH": os.environ["PATH"], "HOME": str(self.root),
            "XDG_DATA_HOME": str(self.root / "data"), "XDG_CONFIG_HOME": str(self.root / "config"),
            "XDG_CACHE_HOME": str(self.root / "cache"), "CAPALITH_CONFIG": str(config)}), clear=True)
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def handler(self, prepare):
        server = create_server(managed=True, prepare=prepare)
        return server.get_request_handler("tools/call").handler

    async def call(self, handler, name="discover"):
        return await handler(None, types.CallToolRequestParams(name=name,
            arguments={"query": "edge-fixture"} if name == "discover" else {}))

    def delayed(self):
        entered, release, finished = threading.Event(), threading.Event(), threading.Event()
        attempts = self.root / "attempts"

        def prepare():
            with attempts.open("a") as output:
                output.write("prepare\n")
            entered.set()
            try:
                if not release.wait(5):
                    raise TimeoutError("fixture not released")
                return prepare_catalog([self.source])
            finally:
                finished.set()
        return prepare, entered, release, finished, attempts

    def test_failed_first_call_has_safe_advice_and_no_retry(self):
        attempts = []

        def fail():
            attempts.append(1)
            raise RuntimeError("private task /private/path credential-value")

        async def exercise():
            handler = self.handler(fail)
            first = await self.call(handler)
            second = await self.call(handler)
            self.assertTrue(first.is_error)
            self.assertEqual(first.content, second.content)
            text = first.content[0].text
            self.assertTrue(text.startswith("catalog_setup_failed:"))
            self.assertIn("source paths", text)
            self.assertIn("Git URL/ref", text)
            self.assertIn("XDG_DATA_HOME", text)
            self.assertNotIn("credential-value", text)
            self.assertNotIn("/private/path", text)
            self.assertEqual(1, len(attempts))
        anyio.run(exercise)

    def test_config_preview_does_not_wait_for_preparation(self):
        prepare, entered, release, _, attempts = self.delayed()

        async def exercise():
            handler = self.handler(prepare)
            async with anyio.create_task_group() as tasks:
                tasks.start_soon(self.call, handler)
                self.assertTrue(await anyio.to_thread.run_sync(entered.wait, 2))
                try:
                    with anyio.fail_after(1):
                        report = await self.call(handler, "config_show")
                    self.assertFalse(report.is_error)
                    self.assertEqual("preparing", report.structured_content["catalog"]["state"])
                    self.assertIsNone(report.structured_content["catalog"]["database_path"])
                    self.assertEqual([], report.structured_content["sources"])
                finally:
                    release.set()
            ready = await self.call(handler, "config_show")
            self.assertEqual("ready", ready.structured_content["catalog"]["state"])
            self.assertEqual(["prepare"], attempts.read_text().splitlines())
        anyio.run(exercise)

    def test_peer_cancel_waits_for_one_prepare_and_reuses_its_result(self):
        prepare, entered, release, _, attempts = self.delayed()

        async def exercise():
            handler = self.handler(prepare)

            async def first(*, task_status):
                with anyio.CancelScope() as scope:
                    task_status.started(scope)
                    await self.call(handler)

            async with anyio.create_task_group() as tasks:
                scope = await tasks.start(first)
                self.assertTrue(await anyio.to_thread.run_sync(entered.wait, 2))
                scope.cancel()
                release.set()
            for _ in range(3):
                result = await self.call(handler)
                self.assertFalse(result.is_error, result)
                self.assertEqual("edge-fixture", result.structured_content["candidates"][0]["name"])
            self.assertEqual(["prepare"], attempts.read_text().splitlines())
        anyio.run(exercise)

    def test_automatic_preview_does_not_read_a_catalog_being_refreshed(self):
        database = prepare_catalog([self.source])

        async def exercise():
            handler = create_server().get_request_handler("tools/call").handler
            preview = await self.call(handler, "config_show")
            self.assertEqual("not_indexed", preview.structured_content["catalog"]["state"])
            self.assertEqual(0, preview.structured_content["catalog"]["present_artifacts"])

            async def discover():
                result = await handler(None, types.CallToolRequestParams(name="discover", arguments={
                    "query": "edge-fixture", "source_paths": [str(self.source)]}))
                self.assertFalse(result.is_error, result)

            with database.with_suffix(".lock").open("rb") as lock:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
                async with anyio.create_task_group() as tasks:
                    tasks.start_soon(discover)
                    await anyio.sleep(0)
                    try:
                        with anyio.fail_after(1):
                            report = await self.call(handler, "config_show")
                            self.assertIn(report.structured_content["catalog"]["state"], ("preparing", "not_indexed"))
                            while report.structured_content["catalog"]["state"] != "preparing":
                                await anyio.sleep(0)
                                report = await self.call(handler, "config_show")
                        self.assertEqual("preparing", report.structured_content["catalog"]["state"])
                        self.assertEqual("agent_managed", report.structured_content["catalog"]["mode"])
                        self.assertIsNone(report.structured_content["catalog"]["database_path"])
                        self.assertEqual(0, report.structured_content["catalog"]["present_artifacts"])
                        self.assertEqual(["preparation_in_progress"], report.structured_content["source_discovery"]["warnings"])
                    finally:
                        fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
            ready = await self.call(handler, "config_show")
            self.assertEqual("ready", ready.structured_content["catalog"]["state"])
            self.assertEqual(1, ready.structured_content["catalog"]["present_artifacts"])
        anyio.run(exercise)

    def test_hard_task_cancel_cannot_start_another_prepare(self):
        prepare, entered, release, finished, attempts = self.delayed()

        async def exercise():
            handler = self.handler(prepare)
            task = asyncio.create_task(self.call(handler))
            try:
                self.assertTrue(await anyio.to_thread.run_sync(entered.wait, 2))
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
                result = await self.call(handler)
                self.assertTrue(result.is_error)
                self.assertTrue(result.content[0].text.startswith("catalog_setup_cancelled:"))
            finally:
                release.set()
                # A hard task cancel does not stop its synchronous worker.
                # Drain it before fixture cleanup, even when an assertion fails.
                if not task.done():
                    await task
                if entered.is_set():
                    await anyio.to_thread.run_sync(finished.wait)
            for _ in range(3):
                result = await self.call(handler)
                self.assertTrue(result.is_error)
                self.assertTrue(result.content[0].text.startswith("catalog_setup_cancelled:"))
            self.assertEqual(["prepare"], attempts.read_text().splitlines())
        anyio.run(exercise)
