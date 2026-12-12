"""The Windows contract runs against real native handles and ACLs in CI."""
import os
from pathlib import Path
import tempfile
import unittest

from capalith import filesystem as fs
from capalith.identity import hash_bundle
from capalith.intake import scan_local_source
from capalith.settings import SettingsError, load_settings_file
from capalith.store import Store, StoreError
from tests.helpers import make_skill


@unittest.skipUnless(os.name == 'nt', 'native Windows filesystem and ACL semantics')
class NativeWindowsTests(unittest.TestCase):
    def test_unicode_paths_sqlite_fts_and_exact_resource_bytes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / 'space and caf\u00e9'
            root.mkdir()
            source = root/'skills'
            bundle = make_skill(source)
            payload = b'first\r\nsecond\x00\xff\r\n'
            (bundle/'references/data.bin').write_bytes(payload)
            manifest = hash_bundle(bundle)
            import hashlib
            record = next(item for item in manifest.files if item.path=='references/data.bin')
            self.assertEqual('sha256:'+hashlib.sha256(payload).hexdigest(),record.sha256)
            store = Store(root/'catalog.sqlite3')
            store.initialize()
            registered = store.add_local_source(source)
            scan_local_source(store,registered.id)
            result = store.discover('demo')
            self.assertEqual('demo',result['candidates'][0]['name'])
            self.assertEqual(1,len(Store(store.path,read_only=True).list_sources()))

    def test_real_file_lock_contention_releases_after_descriptor_close(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'lock'
            one = fs.open(path,fs.O_RDWR|fs.O_CREAT|fs.O_NOFOLLOW,0o600)
            two = fs.open(path,fs.O_RDWR|fs.O_NOFOLLOW)
            try:
                fs.flock(one,fs.LOCK_EX|fs.LOCK_NB)
                with self.assertRaises(BlockingIOError):
                    fs.flock(two,fs.LOCK_EX|fs.LOCK_NB)
                os.close(one)
                one = None
                fs.flock(two,fs.LOCK_EX|fs.LOCK_NB)
            finally:
                if one is not None:
                    os.close(one)
                os.close(two)

    def test_completed_search_releases_directory_handles_for_rename(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            folder = root/'catalogs'
            folder.mkdir()
            source = root/'skills'
            make_skill(source)
            store = Store(folder/'catalog.sqlite3')
            store.initialize()
            registered = store.add_local_source(source)
            scan_local_source(store,registered.id)
            self.assertEqual('demo',store.discover('demo')['candidates'][0]['name'])
            folder.rename(root/'moved')
            self.assertTrue((root/'moved/catalog.sqlite3').is_file())

    def test_live_catalog_pins_ancestor_names_until_connection_closes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ancestor = root/'ancestor'
            folder = ancestor/'catalogs'
            folder.mkdir(parents=True)
            store = Store(folder/'catalog.sqlite3')
            store.initialize()
            connection = store._connect()
            try:
                with self.assertRaises(PermissionError):
                    ancestor.rename(root/'moved')
                self.assertEqual(1,connection.execute('SELECT 1').fetchone()[0])
            finally:
                connection.close()
            ancestor.rename(root/'moved')

    def test_settings_and_catalog_refuse_a_world_writable_acl(self):
        import win32security
        import ntsecuritycon
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            folder = root/'catalogs'
            folder.mkdir()
            settings = folder/'settings.toml'
            settings.write_text('version = 1\n',encoding='utf-8')
            self.assertEqual({'version':1},load_settings_file(settings))
            Store(folder/'catalog.sqlite3').initialize()
            original = win32security.GetFileSecurity(str(folder),win32security.DACL_SECURITY_INFORMATION)
            acl = original.GetSecurityDescriptorDacl()
            acl.AddAccessAllowedAce(win32security.ACL_REVISION,ntsecuritycon.FILE_ALL_ACCESS,
                win32security.CreateWellKnownSid(win32security.WinWorldSid))
            changed = win32security.SECURITY_DESCRIPTOR()
            changed.SetSecurityDescriptorDacl(1,acl,0)
            win32security.SetFileSecurity(str(folder),win32security.DACL_SECURITY_INFORMATION,changed)
            with self.assertRaises(StoreError):
                Store(folder/'catalog.sqlite3').list_sources()
            with self.assertRaises(SettingsError):
                load_settings_file(settings)

    def test_directory_junction_in_catalog_path_is_refused(self):
        import subprocess
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root/'real'
            target.mkdir()
            link = root/'junction'
            subprocess.run(['cmd','/d','/c','mklink','/J',str(link),str(target)],
                check=True,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
            with self.assertRaises(OSError):
                Store(link/'catalog.sqlite3').initialize()
            self.assertFalse((target/'catalog.sqlite3').exists())
