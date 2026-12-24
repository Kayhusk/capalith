"""Catalog trust is checked on the held immediate directory, before file access."""
from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
if os.name != 'nt':
    import grp
    import pwd
import stat
import tempfile
import unittest
from unittest.mock import patch

from capalith.onboarding import prepare_catalog
from capalith.settings import SettingsError, load_settings_file
from capalith.store import Store, StoreError
from tests.helpers import make_skill, open_descriptors


@contextmanager
def private_group(*, members=(), primary_shared=False, group_name="fixture-user", unavailable=False,
                  empty_users=False, primary_gid_offset=0):
    """Model both Unix membership databases without changing host accounts."""
    user = pwd.struct_passwd(("fixture-user", "x", os.geteuid(), os.getegid() + primary_gid_offset, "", "/unused", "/unused"))
    other = pwd.struct_passwd(("another-user", "x", os.geteuid() + 1, os.getegid(), "", "/unused", "/unused"))
    group = grp.struct_group((group_name, "x", os.getegid(), list(members)))
    with (
        patch("pwd.getpwuid", return_value=user),
        patch("pwd.getpwall", return_value=[] if empty_users else [user, other] if primary_shared else [user]),
        patch("grp.getgrgid", side_effect=KeyError if unavailable else None, return_value=group),
    ):
        yield


@contextmanager
def directory_owner(folder: Path, uid: int):
    original = os.fstat
    selected = folder.stat()

    def information(descriptor):
        info = original(descriptor)
        if (info.st_dev, info.st_ino) == (selected.st_dev, selected.st_ino):
            fields = list(info)
            fields[4] = uid
            return os.stat_result(fields)
        return info

    with patch("os.fstat", side_effect=information):
        yield


@contextmanager
def foreign_directory(folder: Path):
    """Substitute only the selected directory's uid; no privileged chown needed."""
    original = os.fstat
    selected = folder.stat()

    def information(descriptor):
        info = original(descriptor)
        if (info.st_dev, info.st_ino) == (selected.st_dev, selected.st_ino):
            fields = list(info)
            fields[4] = os.geteuid() + 1
            return os.stat_result(fields)
        return info

    with patch("os.fstat", side_effect=information):
        yield


@unittest.skipIf(os.name == 'nt', 'POSIX uid/gid and chmod policy; native Windows ACL cases in test_native_windows')
class CatalogDirectoryTrustTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.folder = self.root / "catalogs"
        self.folder.mkdir(mode=0o700)
        self.database = self.folder / "catalog.sqlite3"
        config = self.root / "config/settings.toml"
        config.parent.mkdir(mode=0o700)
        config.write_text('[semantic]\nenabled = false\n[storage]\ndata_dir = "' + str(self.folder) + '"\n')
        config.chmod(0o600)
        self.environment = patch.dict(os.environ, {"CAPALITH_CONFIG": str(config)})
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def test_catalog_creation_refuses_group_or_other_writable_directory(self):
        for mode in (0o702, 0o777, 0o1777):
            with self.subTest(mode=oct(mode)):
                self.folder.chmod(mode)
                before = open_descriptors()
                with self.assertRaises(StoreError):
                    Store(self.database).initialize()
                self.assertEqual([], list(self.folder.iterdir()))
                self.assertEqual(before, open_descriptors())

    def test_catalog_creation_refuses_foreign_owned_directory(self):
        before = open_descriptors()
        with foreign_directory(self.folder), self.assertRaises(StoreError):
            Store(self.database).initialize()
        self.assertFalse(self.database.exists())
        self.assertEqual(before, open_descriptors())

    def test_existing_catalog_is_refused_on_every_open_without_changing_bytes(self):
        store = Store(self.database)
        store.initialize()
        contents = self.database.read_bytes()
        for read_only in (False, True):
            for mode in (0o702, 0o777):
                with self.subTest(read_only=read_only, mode=oct(mode)):
                    self.folder.chmod(mode)
                    with self.assertRaises(StoreError):
                        Store(self.database, read_only=read_only).list_sources()
                    self.assertEqual(contents, self.database.read_bytes())
            self.folder.chmod(0o700)
            with self.subTest(read_only=read_only), foreign_directory(self.folder):
                with self.assertRaises(StoreError):
                    Store(self.database, read_only=read_only).list_sources()
        self.assertEqual(contents, self.database.read_bytes())

    def test_replacement_by_a_real_writable_directory_is_refused(self):
        store = Store(self.database)
        store.initialize()
        contents = self.database.read_bytes()
        saved = self.folder.with_name("saved")
        self.folder.rename(saved)
        self.folder.mkdir(mode=0o700)
        replacement = self.folder / self.database.name
        replacement.write_bytes(contents)
        self.folder.chmod(0o777)
        with self.assertRaises(StoreError):
            store.list_sources()
        self.assertEqual(contents, replacement.read_bytes())
        self.assertEqual(contents, (saved / self.database.name).read_bytes())

    def test_preparation_refuses_untrusted_directory_before_creating_a_lock(self):
        source = self.root / "skills"
        make_skill(source)
        for mode in (0o702, 0o1777):
            with self.subTest(mode=oct(mode)):
                self.folder.chmod(mode)
                with self.assertRaises(StoreError):
                    prepare_catalog([source])
                self.assertEqual([], list(self.folder.iterdir()))
        self.folder.chmod(0o700)
        with foreign_directory(self.folder), self.assertRaises(StoreError):
            prepare_catalog([source])
        self.assertEqual([], list(self.folder.iterdir()))

    def test_caller_owned_private_or_readable_directory_remains_usable(self):
        for mode in (0o700, 0o755):
            with self.subTest(mode=oct(mode)):
                self.folder.chmod(mode)
                Store(self.database).initialize()
                self.assertEqual([], Store(self.database).list_sources())
                self.assertEqual([], Store(self.database, read_only=True).list_sources())

    def test_first_preparation_creates_private_directories_and_reuses_catalog(self):
        source = self.root / "skills"
        make_skill(source)
        self.folder.rmdir()
        database = prepare_catalog([source])
        self.assertEqual(0o700, stat.S_IMODE(self.folder.stat().st_mode))
        self.assertEqual(database, prepare_catalog([source]))
        self.assertEqual(1, len(Store(database, read_only=True).list_sources()))

    def test_private_child_of_sticky_shared_ancestor_remains_usable(self):
        self.root.chmod(0o1777)
        Store(self.database).initialize()
        self.assertEqual([], Store(self.database, read_only=True).list_sources())

    def test_settings_keep_the_same_directory_policy_and_diagnostic(self):
        settings = self.folder / "settings.toml"
        settings.write_text("version = 1\n")
        settings.chmod(0o600)
        self.folder.chmod(0o775)
        with self.assertRaisesRegex(SettingsError, "settings_untrusted: directory.*chmod go-w"):
            load_settings_file(settings)
        self.folder.chmod(0o700)
        with foreign_directory(self.folder), self.assertRaisesRegex(SettingsError, "belongs to another user"):
            load_settings_file(settings)
        self.assertEqual({"version": 1}, load_settings_file(settings))

    def test_private_primary_group_writes_are_accepted_only_for_catalogs(self):
        for mode in (0o770, 0o775):
            self.folder.chmod(mode)
            with self.subTest(mode=oct(mode)), private_group(members=("fixture-user",)):
                Store(self.database).initialize()
                self.assertEqual([], Store(self.database, read_only=True).list_sources())
                settings = self.folder / "settings.toml"
                settings.write_text("version = 1\n")
                with self.assertRaises(SettingsError):
                    load_settings_file(settings)

    def test_shared_or_unverifiable_groups_are_refused(self):
        self.folder.chmod(0o775)
        for options in ({"members": ("another-user",)}, {"primary_shared": True},
                        {"group_name": "shared-group"}, {"unavailable": True},
                        {"empty_users": True}, {"primary_gid_offset": 1}):
            with self.subTest(options=options), private_group(**options), self.assertRaises(StoreError):
                Store(self.database).initialize()
        self.assertFalse(self.database.exists())

    def test_root_owned_nonwritable_directory_allows_read_only_catalog(self):
        Store(self.database).initialize()
        self.folder.chmod(0o755)
        before = self.database.read_bytes()
        with directory_owner(self.folder, 0):
            self.assertEqual([], Store(self.database, read_only=True).list_sources())
        self.assertEqual(before, self.database.read_bytes())

    def test_root_owned_shared_writable_directory_is_refused(self):
        Store(self.database).initialize()
        self.folder.chmod(0o775)
        with directory_owner(self.folder, 0), private_group(), self.assertRaises(StoreError):
            Store(self.database, read_only=True).list_sources()

    def test_root_owned_writable_folder_advice_never_offers_nonowner_chmod(self):
        Store(self.database).initialize()
        self.folder.chmod(0o775)
        with (
            directory_owner(self.folder, 0),
            patch("os.geteuid", return_value=os.geteuid() or 1000),
            self.assertRaises(StoreError) as raised,
        ):
            Store(self.database, read_only=True).list_sources()
        message = str(raised.exception)
        self.assertIn(str(self.folder), message)
        self.assertNotIn("chmod", message)
        self.assertIn("Choose", message)
        self.assertIn("root", message)

    def test_caller_owned_writable_folder_advice_keeps_the_quoted_chmod(self):
        self.folder.chmod(0o702)
        with self.assertRaises(StoreError) as raised:
            Store(self.database).initialize()
        import shlex
        self.assertIn("chmod go-w " + shlex.quote(str(self.folder)), str(raised.exception))
        self.assertFalse(self.database.exists())

    def test_catalog_files_follow_the_folder_policy_and_name_the_fix(self):
        import shlex
        Store(self.database).initialize()
        self.folder.chmod(0o755)
        contents = self.database.read_bytes()
        journal = self.database.with_name(self.database.name + "-journal")
        for path in (self.database, journal):
            for read_only in (False, True):
                with self.subTest(file=path.name, read_only=read_only):
                    if path == journal:
                        journal.write_bytes(b"")
                    for mode in (0o602, 0o666):
                        path.chmod(mode)
                        before = open_descriptors()
                        with self.assertRaises(StoreError) as raised:
                            Store(self.database, read_only=read_only).list_sources()
                        self.assertTrue(str(raised.exception).startswith(
                            f"catalog_file_untrusted: file: {path} can be written by group or others. "
                            f"Fix: chmod go-w {shlex.quote(str(path))}"), str(raised.exception))
                        self.assertEqual(before, open_descriptors())
                        self.assertEqual(contents, self.database.read_bytes())
                    path.chmod(0o644)
                    self.assertEqual([], Store(self.database, read_only=read_only).list_sources())

    def test_catalog_files_need_a_trusted_owner_and_a_plain_file(self):
        Store(self.database).initialize()
        with foreign_directory(self.database), self.assertRaisesRegex(StoreError, "belongs to another user") as raised:
            Store(self.database).list_sources()
        self.assertNotIn("chmod", str(raised.exception))
        with directory_owner(self.database, 0):
            self.assertEqual([], Store(self.database, read_only=True).list_sources())
        self.database.with_name(self.database.name + "-journal").symlink_to(self.root / "elsewhere")
        with self.assertRaisesRegex(StoreError, "-journal is not a plain file"):
            Store(self.database).list_sources()

    def test_group_writable_catalog_files_need_a_private_primary_group(self):
        Store(self.database).initialize()
        self.database.chmod(0o664)
        with private_group():
            self.assertEqual([], Store(self.database).list_sources())
        with private_group(members=("another-user",)), self.assertRaises(StoreError):
            Store(self.database).list_sources()

    def test_refusal_names_the_folder_and_quotes_the_fix_without_raw_controls(self):
        for name in ("folder with 'quotes'", "folder\nforged"):
            folder = self.root / name
            folder.mkdir(mode=0o700)
            folder.chmod(0o702)
            with self.subTest(name=name), self.assertRaises(StoreError) as raised:
                Store(folder / "catalog.sqlite3").initialize()
            from capalith.textsafe import visible
            self.assertIn(visible(folder), str(raised.exception))
            self.assertNotIn("\n", str(raised.exception))
            if "\n" in name:
                self.assertNotIn("chmod", str(raised.exception))
            else:
                import shlex
                self.assertIn("chmod go-w " + shlex.quote(str(folder)), str(raised.exception))


if __name__ == "__main__":
    unittest.main()
