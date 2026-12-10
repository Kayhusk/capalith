"""Catalog trust is checked on the held immediate directory, before file access."""
from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch

from capalith.onboarding import prepare_catalog
from capalith.settings import SettingsError, load_settings_file
from capalith.store import Store, StoreError
from tests.helpers import make_skill, open_descriptors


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
        for mode in (0o770, 0o775, 0o702, 0o777, 0o1777):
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
            for mode in (0o775, 0o702):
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
        for mode in (0o775, 0o702, 0o1777):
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


if __name__ == "__main__":
    unittest.main()
