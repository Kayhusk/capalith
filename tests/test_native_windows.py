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
    def test_metadata_inspection_does_not_require_file_data_access(self):
        import win32security
        import ntsecuritycon
        from capalith import _windows
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'source'
            bundle = make_skill(source)
            unrelated = source / 'unreadable.txt'
            unrelated.write_bytes(b'synthetic data access fixture')
            acl = win32security.ACL()
            acl.AddAccessDeniedAce(win32security.ACL_REVISION,
                ntsecuritycon.FILE_READ_DATA,
                win32security.CreateWellKnownSid(win32security.WinWorldSid))
            for sid in _windows._trusted_sids():
                acl.AddAccessAllowedAce(win32security.ACL_REVISION, ntsecuritycon.FILE_ALL_ACCESS, sid)
            descriptor = win32security.SECURITY_DESCRIPTOR()
            descriptor.SetSecurityDescriptorDacl(1, acl, 0)
            win32security.SetFileSecurity(str(unrelated), win32security.DACL_SECURITY_INFORMATION, descriptor)
            with self.assertRaises(PermissionError):
                unrelated.read_bytes()
            with self.assertRaises(PermissionError):
                fs.open(unrelated, os.O_RDONLY)
            information = fs.stat(unrelated, follow_symlinks=False)
            self.assertEqual(len(b'synthetic data access fixture'), information.st_size)
            self.assertFalse(fs.is_link(information))
            store = Store(root / 'catalog.sqlite3')
            store.initialize()
            registered = store.add_local_source(source)
            scan_local_source(store, registered.id)
            self.assertEqual(['demo'], [item['bundle_path'] for item in store.list_artifacts()])
            self.assertEqual(hash_bundle(bundle).digest, store.list_artifacts()[0]['current_digest'])

    def test_inherit_only_world_write_is_refused_before_catalog_creation(self):
        import win32con
        import win32security
        import ntsecuritycon
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory) / 'catalogs'
            fs.mkdir(folder, 0o700)
            descriptor = win32security.GetFileSecurity(str(folder), win32security.DACL_SECURITY_INFORMATION)
            acl = descriptor.GetSecurityDescriptorDacl()
            inheritance = win32con.INHERIT_ONLY_ACE | win32con.OBJECT_INHERIT_ACE | win32con.CONTAINER_INHERIT_ACE
            acl.AddAccessAllowedAceEx(win32security.ACL_REVISION, inheritance,
                ntsecuritycon.FILE_ALL_ACCESS,
                win32security.CreateWellKnownSid(win32security.WinCreatorOwnerSid))
            def apply():
                descriptor.SetSecurityDescriptorDacl(1, acl, 0)
                win32security.SetFileSecurity(str(folder), win32security.DACL_SECURITY_INFORMATION, descriptor)
            apply()
            # Legitimate creator-owner inheritance remains usable.
            Store(folder / 'before.sqlite3').initialize()
            world = win32security.CreateWellKnownSid(win32security.WinWorldSid)
            acl.AddAccessAllowedAceEx(win32security.ACL_REVISION, inheritance,
                ntsecuritycon.FILE_GENERIC_WRITE, world)
            apply()
            # Prove this parent-only entry becomes an effective child grant.
            child = folder / 'inheritance-probe.txt'
            child.write_bytes(b'synthetic ACL fixture')
            child_acl = win32security.GetFileSecurity(str(child),
                win32security.DACL_SECURITY_INFORMATION).GetSecurityDescriptorDacl()
            self.assertTrue(any(ace[-1] == world and ace[1] & ntsecuritycon.FILE_WRITE_DATA
                and not ace[0][1] & win32con.INHERIT_ONLY_ACE
                for ace in (child_acl.GetAce(i) for i in range(child_acl.GetAceCount()))))
            with self.assertRaises(StoreError):
                Store(folder / 'blocked.sqlite3').initialize()
            self.assertFalse((folder / 'blocked.sqlite3').exists())
            self.assertFalse((folder / 'blocked.sqlite3-wal').exists())
            self.assertFalse((folder / 'blocked.sqlite3-journal').exists())

    def test_owner_rights_never_make_a_foreign_owner_trusted(self):
        from unittest.mock import patch
        import win32security
        import ntsecuritycon
        from capalith import _windows
        descriptor = win32security.SECURITY_DESCRIPTOR()
        descriptor.SetSecurityDescriptorOwner(
            win32security.CreateWellKnownSid(win32security.WinWorldSid), False)
        acl = win32security.ACL()
        acl.AddAccessAllowedAce(win32security.ACL_REVISION, ntsecuritycon.FILE_ALL_ACCESS,
            win32security.CreateWellKnownSid(win32security.WinCreatorOwnerRightsSid))
        descriptor.SetSecurityDescriptorDacl(1, acl, 0)
        with patch.object(_windows, '_security', return_value=descriptor):
            for options in ({}, {'catalog': True}, {'private': True}):
                with self.subTest(options=options):
                    self.assertEqual('belongs to another user', _windows.trust_issue(0, **options))

    def test_stat_classifies_a_replacement_from_the_opened_handle(self):
        from unittest.mock import patch
        import win32file
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            entry, target = root / 'entry', root / 'target'
            entry.mkdir()
            target.mkdir()
            native_open = win32file.CreateFile
            def replace_before_open(*args, **kwargs):
                if Path(args[0]) == entry:
                    entry.rmdir()
                    entry.symlink_to(target, target_is_directory=True)
                return native_open(*args, **kwargs)
            with patch('capalith._windows.win32file.CreateFile', side_effect=replace_before_open):
                information = fs.stat(entry, follow_symlinks=False)
            self.assertTrue(fs.is_link(information))
            self.assertNotEqual(target.stat().st_ino, information.st_ino)
            self.assertEqual([], list(target.iterdir()))

    def test_owner_rights_acl_is_trusted_but_an_added_world_write_is_refused(self):
        import win32con
        import win32security
        import ntsecuritycon
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory) / 'private'
            folder.mkdir()
            acl = win32security.ACL()
            # The same contextual owner entry used by Python's mode-0700 mkdir.
            acl.AddAccessAllowedAceEx(win32security.ACL_REVISION,
                win32con.OBJECT_INHERIT_ACE | win32con.CONTAINER_INHERIT_ACE,
                ntsecuritycon.FILE_ALL_ACCESS,
                win32security.CreateWellKnownSid(win32security.WinCreatorOwnerRightsSid))
            def apply():
                win32security.SetNamedSecurityInfo(str(folder), win32security.SE_FILE_OBJECT,
                    win32security.DACL_SECURITY_INFORMATION | win32security.PROTECTED_DACL_SECURITY_INFORMATION,
                    None, None, acl, None)
            apply()
            settings = folder / 'settings.toml'
            settings.write_bytes(b'version = 1\n')
            self.assertEqual({'version': 1}, load_settings_file(settings))
            Store(folder / 'catalog.sqlite3').initialize()
            acl.AddAccessAllowedAce(win32security.ACL_REVISION, ntsecuritycon.FILE_GENERIC_WRITE,
                win32security.CreateWellKnownSid(win32security.WinWorldSid))
            apply()
            with self.assertRaises(SettingsError):
                load_settings_file(settings)
            with self.assertRaises(StoreError):
                Store(folder / 'catalog.sqlite3').list_sources()

    def test_bundle_metadata_accepts_stable_bytes_and_detects_a_real_edit(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            bundle = make_skill(root / 'skills', resource=b'before')
            resource = bundle / 'references/data.bin'
            before = hash_bundle(bundle)
            resource.write_bytes(b'after!')
            # Ensure an observable metadata change even on a coarse clock.
            information = resource.stat()
            os.utime(resource, ns=(information.st_atime_ns, information.st_mtime_ns + 1_000_000_000))
            after = hash_bundle(bundle)
            self.assertNotEqual(before.digest, after.digest)
            self.assertEqual(after, hash_bundle(bundle))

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
