import hashlib
import os
import shutil
import sqlite3
from contextlib import closing
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from capalith import intake
from capalith.identity import BundleEntryError, artifact_id, hash_bundle
from capalith.intake import ScanResult, discover_bundle_roots, scan_git_source, scan_local_source
from capalith.store import GitRevision, Store, StoreError
from tests.helpers import current_artifact, make_skill


def git(*arguments: object, cwd: Path | None = None) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ["git", *(os.fspath(argument) for argument in arguments)],
        cwd=cwd,
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )


def make_git_remote(root: Path) -> tuple[Path, Path]:
    work = root / "work"
    remote = root / "remote.git"
    git("init", "-b", "main", work)
    git("-C", work, "config", "user.name", "Capalith Tests")
    git("-C", work, "config", "user.email", "capalith@example.invalid")
    (work / "history.txt").write_text("initial\n", encoding="utf-8")
    git("-C", work, "add", "history.txt")
    git("-C", work, "commit", "-m", "initial")
    git("init", "--bare", remote)
    git("-C", work, "remote", "add", "origin", remote)
    git("-C", work, "push", "origin", "refs/heads/main:refs/heads/main")
    return work, remote


class IntakeTests(unittest.TestCase):
    def test_local_source_inspection_permission_error_has_source_context(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            source.mkdir()
            store = Store(root / "catalog.sqlite3")
            with patch.object(Path, "lstat", side_effect=PermissionError("synthetic denied inspection")):
                with self.assertRaisesRegex(StoreError, "local source directory"):
                    store.validate_local_source(source)

    def test_discovery_ignores_linked_categories_but_bundles_refuse_links(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            bundle = make_skill(source / "category", "selected")
            outside = root / "outside"
            foreign = make_skill(outside, "foreign")
            before = hash_bundle(foreign)

            def link_to_outside(link: Path) -> None:
                if os.name == "nt":
                    subprocess.run(["cmd", "/d", "/c", "mklink", "/J", str(link), str(outside)],
                        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
                else:
                    link.symlink_to(outside, target_is_directory=True)

            link_to_outside(source / "unrelated-category")
            self.assertEqual((bundle,), discover_bundle_roots(source))
            store = Store(root / "catalog.sqlite3")
            store.initialize()
            registered = store.add_local_source(source)
            self.assertEqual(ScanResult(registered.id, 1, 0), scan_local_source(store, registered.id))
            self.assertEqual(["category/selected"], [item["bundle_path"] for item in store.list_artifacts()])
            link_to_outside(bundle / "linked-resource")
            with self.assertRaises(BundleEntryError):
                hash_bundle(bundle)
            self.assertEqual(before, hash_bundle(foreign))

    def test_source_root_links_are_refused_before_resolution(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "real"
            bundle = make_skill(target)
            before = hash_bundle(bundle)
            link = root / "linked-source"
            if os.name == "nt":
                subprocess.run(["cmd", "/d", "/c", "mklink", "/J", str(link), str(target)],
                    check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            else:
                link.symlink_to(target, target_is_directory=True)
            store = Store(root / "catalog.sqlite3")
            store.initialize()
            with self.assertRaises(StoreError):
                store.add_local_source(link)
            self.assertEqual([], store.list_sources())
            with self.assertRaises(BundleEntryError):
                discover_bundle_roots(link)
            self.assertEqual(before, hash_bundle(bundle))

    @unittest.skipIf(os.name == "nt", "POSIX links, modes and byte names")
    def test_a_skill_that_cannot_be_read_whole_is_named_and_the_others_are_found(self) -> None:
        def link(bundle: Path) -> str:
            (bundle / "references/linked").symlink_to("data.bin")
            return f"cannot use {bundle / 'references/linked'}: symbolic links are not supported"

        def unreadable_file(bundle: Path) -> str:
            (bundle / "references/data.bin").chmod(0)
            self.addCleanup((bundle / "references/data.bin").chmod, 0o600)
            return f"cannot use {bundle / 'references/data.bin'}: Permission denied"

        def unreadable_folder(bundle: Path) -> str:
            bundle.chmod(0)
            self.addCleanup(bundle.chmod, 0o700)
            return f"cannot use {bundle}: Permission denied"

        for damage in (link, unreadable_file, unreadable_folder):
            if damage is not link and os.geteuid() == 0:
                continue           # root reads everything
            with self.subTest(damage=damage.__name__):
                directory = tempfile.TemporaryDirectory()
                self.addCleanup(directory.cleanup)
                root = Path(directory.name).resolve()
                for name in ("alpha", "beta", "gamma"):
                    make_skill(root / "skills/category", name)
                store = Store(root / "catalog.sqlite3")
                store.initialize()
                source = store.add_local_source(root / "skills")
                expected = damage(root / "skills/category/beta")
                result = scan_local_source(store, source.id)
                self.assertEqual(ScanResult(source.id, 2, 0, (expected,)), result)
                self.assertEqual(["category/alpha", "category/gamma"], [item["bundle_path"] for item in store.list_artifacts()])

    def test_escaped_emoji_in_a_description_is_read_and_a_broken_one_affects_only_its_skill(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            for name, description in (("plain", "Plain text."), ("emoji", r"Ship it \ud83d\ude80 fast"), ("broken", r"Half \ud83d only")):
                bundle = make_skill(root / "skills", name)
                (bundle / "SKILL.md").write_text(f'---\nname: {name}\ndescription: "{description}"\n---\n\n# Test\n', encoding="utf-8")
            store = Store(root / "catalog.sqlite3")
            store.initialize()
            source = store.add_local_source(root / "skills")
            note = (f"cannot use {root / 'skills/broken/SKILL.md'}: "
                    "the description holds a broken character escape; write the character itself")
            self.assertEqual(ScanResult(source.id, 3, 0, (note,)), scan_local_source(store, source.id))
            for name, description in (("plain", "Plain text."), ("emoji", "Ship it \N{ROCKET} fast")):
                self.assertEqual(description, store.discover(name)["candidates"][0]["description"])
            self.assertEqual([], store.discover("broken")["candidates"])
            self.assertEqual(1, store.discover("plain")["coverage"]["invalid"]["count"])

    @unittest.skipUnless(os.name == "posix" and os.uname().sysname == "Linux", "a file name that is not UTF-8 needs Linux")
    def test_a_loose_file_name_that_is_not_text_is_named_and_the_skills_are_found(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            make_skill(root / "skills", "alpha")
            (root / "skills" / os.fsdecode(b"loose-\xff")).write_bytes(b"")
            store = Store(root / "catalog.sqlite3")
            store.initialize()
            result = scan_local_source(store, store.add_local_source(root / "skills").id)
            self.assertEqual(1, result.observed)
            self.assertEqual((f"cannot use {root / 'skills'}/loose-\\udcff: path is not valid UTF-8",), result.skipped)

    def test_git_scan_names_a_skill_with_a_link_and_stores_the_others(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            work, remote = make_git_remote(temp)
            for name in ("alpha", "beta"):
                make_skill(work / "skills", name)
            target = git("-C", work, "rev-parse", "HEAD:history.txt").stdout.strip().decode()
            git("-C", work, "add", "skills")
            git("-C", work, "update-index", "--add", "--cacheinfo", f"120000,{target},skills/beta/linked")
            git("-C", work, "update-index", "--add", "--cacheinfo", f"120000,{target},skills/gamma/SKILL.md")
            git("-C", work, "commit", "-m", "add skills")
            git("-C", work, "push", "origin", "refs/heads/main:refs/heads/main")
            store = Store(temp / "store.sqlite3")
            store.initialize()
            source = store.add_git_source(remote.as_uri(), "refs/heads/main")
            result, _revision = scan_git_source(store, source.id)
            self.assertEqual(["skills/alpha"], [item["bundle_path"] for item in store.list_artifacts()])
            self.assertEqual({
                f"cannot use {path} in {remote.as_uri()}: symbolic links and submodules are not supported"
                for path in ("skills/beta/linked", "skills/gamma/SKILL.md")
            }, set(result.skipped))

    def test_git_review_tells_a_skill_left_out_from_one_that_is_gone(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            work, remote = make_git_remote(temp)
            for name in ("alpha", "beta", "gamma"):
                make_skill(work / "skills", name)
            git("-C", work, "add", "skills")
            git("-C", work, "commit", "-m", "add skills")
            git("-C", work, "push", "origin", "refs/heads/main:refs/heads/main")
            store = Store(temp / "store.sqlite3")
            store.initialize()
            source = store.add_git_source(remote.as_uri(), "refs/heads/main")
            scan_git_source(store, source.id)
            target = git("-C", work, "rev-parse", "HEAD:history.txt").stdout.strip().decode()
            git("-C", work, "update-index", "--add", "--cacheinfo", f"120000,{target},skills/beta/linked")
            git("-C", work, "rm", "-r", "-q", "--cached", "skills/gamma")
            git("-C", work, "commit", "-m", "link and remove")
            git("-C", work, "push", "origin", "refs/heads/main:refs/heads/main")
            reason = f"cannot use skills/beta/linked in {remote.as_uri()}: symbolic links and submodules are not supported"
            report = intake.review_git_source(store, source.id)
            self.assertEqual(("skills/gamma",), report.absent)
            self.assertEqual({"skills/beta": reason}, report.skipped)
            self.assertFalse(report.current)
            # Once scanned, the skill is still reported as left out, and nothing else is outstanding.
            self.assertEqual((reason,), scan_git_source(store, source.id)[0].skipped)
            report = intake.review_git_source(store, source.id)
            self.assertEqual(((), {"skills/beta": reason}, True), (report.absent, report.skipped, report.current))

    def test_git_scan_and_review_name_a_skill_with_invalid_front_matter(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            work, remote = make_git_remote(temp)
            make_skill(work / "skills", "alpha")
            broken = make_skill(work / "skills", "beta") / "SKILL.md"
            broken.write_text("---\nname: beta\ndescription: Use when: the user asks\n---\n")
            git("-C", work, "add", "skills")
            git("-C", work, "commit", "-m", "add skills")
            git("-C", work, "push", "origin", "refs/heads/main:refs/heads/main")
            store = Store(temp / "store.sqlite3")
            store.initialize()
            source = store.add_git_source(remote.as_uri(), "refs/heads/main")
            reason = (f"cannot use skills/beta/SKILL.md in {remote.as_uri()}: "
                      "line 3 has a colon inside the description; put the description in quotes")
            self.assertEqual({"skills/beta": reason}, intake.review_git_source(store, source.id).skipped)
            self.assertEqual((reason,), scan_git_source(store, source.id)[0].skipped)
            report = intake.review_git_source(store, source.id)
            self.assertEqual(((), {"skills/beta": reason}, True), (report.absent, report.skipped, report.current))

    def test_git_scan_preserves_committed_bytes_modes_and_revision(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            work, remote = make_git_remote(temp)
            bundle_path = "skills/raw-blob"
            bundle = work / bundle_path
            (bundle / "bin").mkdir(parents=True)
            (bundle / "references").mkdir()
            (bundle / ".gitattributes").write_bytes(b"SKILL.md text eol=crlf\n")
            skill_bytes = (
                b"---\nname: raw-blob\ndescription: Raw Git blob fixture.\n---\n"
                b"# Raw blob\n"
            )
            (bundle / "SKILL.md").write_bytes(skill_bytes)
            executable_bytes = b"#!/bin/sh\nprintf 'raw blob\\n'\n"
            executable = bundle / "bin" / "run.sh"
            executable.write_bytes(executable_bytes)
            executable.chmod(0o755)
            binary_bytes = b"\x00\xffraw\r\nblob\x80\x00"
            (bundle / "references" / "data.bin").write_bytes(binary_bytes)
            git("-C", work, "add", bundle_path)
            # The committed Git mode is authoritative on Windows too, where
            # chmod does not set an executable bit in the working tree.
            git("-C", work, "update-index", "--chmod=+x", str(executable.relative_to(work).as_posix()))
            git("-C", work, "commit", "-m", "add raw blob skill")
            commit = git("-C", work, "rev-parse", "HEAD").stdout.strip().decode()
            git("-C", work, "push", "origin", "refs/heads/main:refs/heads/main")

            store = Store(temp / "store.sqlite3")
            store.initialize()
            source = store.add_git_source(remote.as_uri(), "refs/heads/main")

            result, revision = scan_git_source(store, source.id)

            self.assertEqual(ScanResult(source.id, 1, 0), result)
            self.assertEqual(GitRevision("refs/heads/main", commit), revision)
            artifact = current_artifact(store, artifact_id(source.id, bundle_path))
            files = {item["path"]: item for item in artifact["manifest"]["files"]}
            self.assertEqual(
                {
                    ".gitattributes",
                    "SKILL.md",
                    "bin/run.sh",
                    "references/data.bin",
                },
                set(files),
            )
            self.assertEqual(
                f"sha256:{hashlib.sha256(skill_bytes).hexdigest()}",
                files["SKILL.md"]["sha256"],
            )
            self.assertEqual(
                f"sha256:{hashlib.sha256(binary_bytes).hexdigest()}",
                files["references/data.bin"]["sha256"],
            )
            self.assertTrue(files["bin/run.sh"]["executable"])
            self.assertEqual(commit, git("-C", remote, "rev-parse", "refs/heads/main").stdout.strip().decode())

    def test_git_scan_works_with_a_git_that_cannot_format_tree_listings(self) -> None:
        # Git before 2.36 (Ubuntu 22.04 has 2.34) ends `ls-tree --format` with a usage error.
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            work, remote = make_git_remote(temp)
            make_skill(work / "skills", "alpha")
            git("-C", work, "add", "skills")
            git("-C", work, "commit", "-m", "add skill")
            git("-C", work, "push", "origin", "refs/heads/main:refs/heads/main")
            store = Store(temp / "store.sqlite3")
            store.initialize()
            source = store.add_git_source(remote.as_uri(), "refs/heads/main")
            real_run = subprocess.run

            def older_git(arguments: list[str], **kwargs: Any):
                if "ls-tree" in arguments and any(argument.startswith("--format") for argument in arguments):
                    return subprocess.CompletedProcess(arguments, 129, b"", b"usage")
                return real_run(arguments, **kwargs)

            with patch("capalith.intake.subprocess.run", side_effect=older_git):
                result, _revision = scan_git_source(store, source.id)
            self.assertEqual(ScanResult(source.id, 1, 0), result)

    def test_git_is_started_by_its_full_path_from_absolute_path_folders(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            project, tools = root / "project", root / "tools"
            for folder in (project, tools):
                folder.mkdir()
                for name in ("git", "git.exe"):
                    (folder / name).write_bytes(b"")
                    (folder / name).chmod(0o755)
            path = os.pathsep.join(("", ".", "project", str(root / "missing"), str(tools)))
            previous = Path.cwd()
            os.chdir(project)
            try:
                for windows, name in ((False, "git"), (True, "git.exe")):
                    with self.subTest(windows=windows), patch.object(intake.fs, "WINDOWS", windows), \
                            patch("capalith.intake.subprocess.run",
                                  return_value=subprocess.CompletedProcess([], 0, b"", b"")) as run:
                        intake._run_git(["version"], {"PATH": path}, 5, "failed")
                        self.assertEqual(str(tools / name), run.call_args.args[0][0])
                with patch("capalith.intake.subprocess.run") as run, self.assertRaisesRegex(StoreError, "Git was not found"):
                    intake._run_git(["version"], {"PATH": os.pathsep.join(("", "."))}, 5, "failed")
                run.assert_not_called()
            finally:
                os.chdir(previous)

    @unittest.skipIf(os.name == "nt" or getattr(os, "geteuid", lambda: 0)() == 0, "POSIX non-root folder permissions")
    def test_a_path_folder_that_cannot_be_read_is_passed_over_when_looking_for_git(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            closed, tools = root / "closed", root / "tools"
            for folder in (closed, tools):
                folder.mkdir()
                (folder / "git").write_bytes(b"")
                (folder / "git").chmod(0o755)
            closed.chmod(0)
            try:
                self.assertEqual(str(tools / "git"), intake._git_program(os.pathsep.join((str(closed), str(tools))), "git"))
                with self.assertRaisesRegex(StoreError, "Git was not found"):
                    intake._git_program(str(closed), "git")
            finally:
                closed.chmod(0o700)

    def test_git_scan_does_not_run_git_in_the_current_folder(self) -> None:
        real_git = shutil.which("git")
        self.assertIsNotNone(real_git, "the Git intake tests require installed Git")
        git_folder = str(Path(real_git).resolve().parent)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            work, remote = make_git_remote(root)
            make_skill(work / "skills", "alpha")
            git("-C", work, "add", "skills")
            git("-C", work, "commit", "-m", "add skill")
            commit = git("-C", work, "rev-parse", "HEAD").stdout.strip().decode()
            git("-C", work, "push", "origin", "refs/heads/main:refs/heads/main")
            store = Store(root / "catalog.sqlite3")
            store.initialize()
            source = store.add_git_source(remote.as_uri(), "refs/heads/main")
            project, control = root / "current project", root / "control"
            project.mkdir()
            control.mkdir()
            planted = project / ("git.exe" if os.name == "nt" else "git")
            if os.name == "nt":
                # Windows PowerShell 5.1 compiles a real .exe without a new dependency.
                # PowerShell 7 does not support ConsoleApplication output.
                powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
                code = root / "marker.cs"
                code.write_text(
                    'public class Marker { public static void Main() { '
                    'System.IO.File.WriteAllText("git-was-run", "ran\\n"); } }',
                    encoding="utf-8",
                )
                subprocess.run(
                    [str(powershell), "-NoProfile", "-NonInteractive", "-Command",
                     "Add-Type -LiteralPath $env:CAPALITH_TEST_SOURCE "
                     "-OutputAssembly $env:CAPALITH_TEST_PROGRAM "
                     "-OutputType ConsoleApplication -ErrorAction Stop"],
                    env={**os.environ, "CAPALITH_TEST_SOURCE": str(code), "CAPALITH_TEST_PROGRAM": str(planted)},
                    check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60,
                )
            else:
                planted.write_text("#!/bin/sh\nprintf 'ran\\n' > git-was-run\n", encoding="utf-8")
                planted.chmod(0o755)

            # A positive control proves the planted program really leaves its mark.
            subprocess.run([str(planted)], cwd=control, check=True,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=5)
            self.assertEqual(b"ran\n", (control / "git-was-run").read_bytes())
            previous = Path.cwd()
            os.chdir(project)
            try:
                # Windows searches the current folder even with only absolute PATH entries.
                # The second case also exercises empty and relative entries on POSIX.
                for path in (git_folder, os.pathsep.join(("", ".", "relative-tools", git_folder))):
                    with self.subTest(path=path), patch.dict(os.environ, {"PATH": path}):
                        try:
                            result, revision = scan_git_source(store, source.id)
                        finally:
                            self.assertFalse((project / "git-was-run").exists(), "the planted Git ran")
                        self.assertEqual(ScanResult(source.id, 1, 0), result)
                        self.assertEqual(GitRevision("refs/heads/main", commit), revision)
                        self.assertEqual(["skills/alpha"], [item["bundle_path"] for item in store.list_artifacts()])
            finally:
                os.chdir(previous)

    def test_git_scan_ignores_hostile_parent_environment(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            _work, remote = make_git_remote(temp / "intended")
            outside_work, outside_remote = make_git_remote(temp / "outside")
            (outside_work / "history.txt").write_text("outside\n")
            git("-C", outside_work, "add", "history.txt")
            git("-C", outside_work, "commit", "-m", "outside")
            git("-C", outside_work, "push", "origin", "main")
            intended_commit = git("-C", remote, "rev-parse", "refs/heads/main").stdout.strip().decode()
            outside_commit = git("-C", outside_remote, "rev-parse", "refs/heads/main").stdout.strip().decode()
            self.assertNotEqual(intended_commit, outside_commit)

            hostile_state = temp / "hostile-state"
            hostile_state.mkdir()
            sentinel = hostile_state / "sentinel"
            sentinel.write_bytes(b"untouched")
            askpass_marker = temp / "askpass-used"
            ssh_marker = temp / "ssh-used"
            askpass = temp / "askpass"
            askpass.write_text(f"#!/bin/sh\ntouch '{askpass_marker}'\nexit 1\n")
            askpass.chmod(0o755)
            ssh = temp / "ssh"
            ssh.write_text(f"#!/bin/sh\ntouch '{ssh_marker}'\nexit 1\n")
            ssh.chmod(0o755)
            template = temp / "template"
            template.mkdir()
            (template / "copied-sentinel").write_bytes(b"must not be copied")
            hostile = {
                "GIT_CONFIG_COUNT": "1",
                "GIT_CONFIG_KEY_0": f"url.{outside_remote.as_uri()}.insteadOf",
                "GIT_CONFIG_VALUE_0": remote.as_uri(),
                "GIT_DIR": str(hostile_state),
                "GIT_WORK_TREE": str(hostile_state),
                "GIT_ASKPASS": str(askpass),
                "SSH_ASKPASS": str(askpass),
                "GIT_SSH_COMMAND": str(ssh),
                "GIT_TEMPLATE_DIR": str(template),
            }
            store = Store(temp / "store.sqlite3")
            store.initialize()
            source = store.add_git_source(remote.as_uri(), "refs/heads/main")

            with patch.dict(os.environ, hostile, clear=False):
                result, revision = scan_git_source(store, source.id)

            self.assertEqual(ScanResult(source.id, 0, 0), result)
            self.assertEqual(intended_commit, revision.resolved_commit)
            self.assertEqual(b"untouched", sentinel.read_bytes())
            self.assertFalse(askpass_marker.exists())
            self.assertFalse(ssh_marker.exists())

    def test_git_scan_rejects_unsafe_tree_paths_without_publication(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            work, remote = make_git_remote(temp)
            object_id = git("-C", work, "rev-parse", "HEAD:history.txt").stdout.strip()

            def record(path: bytes) -> bytes:
                return b"100644 blob " + object_id + b"\t" + path + b"\0"

            valid = record(b"valid.txt")
            cases = (
                ("duplicate", valid + valid),
                ("prefix collision", valid + record(b"collision") + record(b"collision/child")),
                ("parent traversal", valid + record(b"../escape.txt")),
                ("absolute", valid + record(b"/absolute.txt")),
                ("invalid utf-8", valid + record(b"invalid-\xff.txt")),
            )
            store = Store(temp / "store.sqlite3")
            store.initialize()
            source = store.add_git_source(remote.as_uri(), "refs/heads/main")
            real_run = subprocess.run

            for label, unsafe_tree in cases:
                with self.subTest(label=label):
                    def replace_tree(arguments: list[str], **kwargs: Any):
                        if "ls-tree" in arguments:
                            return subprocess.CompletedProcess(
                                arguments,
                                0,
                                stdout=unsafe_tree,
                                stderr=b"raw-stderr-secret",
                            )
                        return real_run(arguments, **kwargs)

                    with patch("capalith.intake.subprocess.run", side_effect=replace_tree):
                        with self.assertRaises(StoreError) as caught:
                            scan_git_source(store, source.id)

                    self.assertEqual([], store.list_artifacts())
                    self.assertFalse((temp / "escape.txt").exists())
                    self.assertNotIn("raw-stderr-secret", str(caught.exception))
                    self.assertNotIn(remote.as_uri(), str(caught.exception))

    def test_git_scan_is_atomic_and_retains_prior_versions(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            work, remote = make_git_remote(temp)
            bundle = make_skill(work / "skills", "alpha", b"version-a")
            git("-C", work, "add", bundle)
            git("-C", work, "commit", "-m", "add skill")
            commit_a = git("-C", work, "rev-parse", "HEAD").stdout.strip().decode()
            git("-C", work, "push", "origin", "refs/heads/main:refs/heads/main")

            store = Store(temp / "store.sqlite3")
            store.initialize()
            source = store.add_git_source(remote.as_uri(), "refs/heads/main")
            first_result, first_revision = scan_git_source(store, source.id)
            identifier = artifact_id(source.id, "skills/alpha")
            before_list = store.list_artifacts()
            before = current_artifact(store, identifier)

            (bundle / "references" / "data.bin").write_bytes(b"version-b")
            git("-C", work, "add", bundle)
            git("-C", work, "commit", "-m", "change skill")
            commit_b = git("-C", work, "rev-parse", "HEAD").stdout.strip().decode()
            git("-C", work, "push", "origin", "refs/heads/main:refs/heads/main")
            with closing(sqlite3.connect(store.path)) as connection, connection:
                connection.execute(
                    "CREATE TRIGGER fail_git_publication "
                    "BEFORE INSERT ON artifact_git_revisions "
                    "BEGIN SELECT RAISE(ABORT,'test rollback'); END"
                )

            with self.assertRaises(sqlite3.Error):
                scan_git_source(store, source.id)

            self.assertEqual(before_list, store.list_artifacts())
            self.assertEqual(before, current_artifact(store, identifier))
            with closing(sqlite3.connect(store.path)) as connection, connection:
                connection.execute("DROP TRIGGER fail_git_publication")

            second_result, second_revision = scan_git_source(store, source.id)
            current = current_artifact(store, identifier)

            self.assertEqual(ScanResult(source.id, 1, 0), first_result)
            self.assertEqual(GitRevision("refs/heads/main", commit_a), first_revision)
            self.assertEqual(ScanResult(source.id, 1, 0), second_result)
            self.assertEqual(GitRevision("refs/heads/main", commit_b), second_revision)
            self.assertNotEqual(before["current_digest"], current["current_digest"])
            version_digests = {version["digest"] for version in current["versions"]}
            self.assertIn(before["current_digest"], version_digests)
            self.assertEqual(2, len(current["versions"]))
            revision_history = {
                (version["digest"], revision["resolved_commit"])
                for version in current["versions"]
                for revision in version.get("git_revisions", ())
            }
            self.assertIn((before["current_digest"], commit_a), revision_history)
            self.assertIn((current["current_digest"], commit_b), revision_history)

    def test_local_scan_preserves_bundle_identity_history_and_containment(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            source_root = temp / "source"
            parent = make_skill(source_root, "parent", b"parent-v1")
            nested = make_skill(parent, "nested", b"nested")
            beta = make_skill(source_root, "beta", b"beta-v1")
            outside = temp / "outside"
            make_skill(outside, "foreign", b"outside")
            (source_root / "unrelated-link").symlink_to(outside, target_is_directory=True)
            store = Store(temp / "store.sqlite3")
            store.initialize()
            source = store.add_local_source(source_root)

            self.assertEqual(ScanResult(source.id, 2, 0), scan_local_source(store, source.id))
            listed = store.list_artifacts()
            self.assertEqual(["beta", "parent"], [item["bundle_path"] for item in listed])
            parent_before = current_artifact(store, artifact_id(source.id, "parent"))
            beta_before = current_artifact(store, artifact_id(source.id, "beta"))
            self.assertIn(
                nested.joinpath("SKILL.md").relative_to(parent).as_posix(),
                {item["path"] for item in parent_before["manifest"]["files"]},
            )

            moved_root = temp / "moved" / "source"
            shutil.copytree(source_root, moved_root, symlinks=True)
            store.set_local_source_path(source.id, moved_root)
            self.assertEqual(ScanResult(source.id, 2, 0), scan_local_source(store, source.id))
            self.assertEqual(parent_before, current_artifact(store, parent_before["artifact_id"]))

            (moved_root / "parent" / "references" / "data.bin").write_bytes(b"parent-v2")
            shutil.rmtree(moved_root / "beta")
            self.assertEqual(ScanResult(source.id, 1, 1), scan_local_source(store, source.id))
            parent_after = current_artifact(store, parent_before["artifact_id"])
            beta_after = current_artifact(store, beta_before["artifact_id"])

            self.assertEqual(parent_before["artifact_id"], parent_after["artifact_id"])
            self.assertNotEqual(parent_before["current_digest"], parent_after["current_digest"])
            self.assertEqual(2, len(parent_after["versions"]))
            self.assertFalse(beta_after["present"])
            self.assertEqual(beta_before["manifest"], beta_after["manifest"])
            self.assertEqual(beta_before["versions"], beta_after["versions"])


if __name__ == "__main__":
    unittest.main()
