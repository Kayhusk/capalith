"""Native Windows filesystem operations, imported only on Windows.

Directory handles deny deletion/renaming while held. Every relative operation
uses the held handle's final path; opens inspect the reparse point itself and
refuse it. Existing files and directories retain their ACLs. Private creations
grant the current user, SYSTEM and Administrators access, with no inherited
grants. ACL checks are conservative: an untrusted allow ACE is refused even
when another ACE might deny it. No identity or ACL values enter diagnostics.
"""
from __future__ import annotations

import errno
import os
import uuid
from pathlib import Path

import msvcrt
import pywintypes
import win32api
import win32con
import win32file
import win32security
import ntsecuritycon
import win32job

O_DIRECTORY, O_CLOEXEC, O_NOFOLLOW, O_NONBLOCK = (1 << 28, 1 << 27, 1 << 26, 0)
_INSPECT = 1 << 25


def _error(error: pywintypes.error, path=None) -> OSError:
    code = error.winerror
    if code in (2, 3):
        return FileNotFoundError(errno.ENOENT, "file or directory missing", path)
    if code in (80, 183):
        return FileExistsError(errno.EEXIST, "file or directory exists", path)
    if code in (32, 33):
        return BlockingIOError(errno.EAGAIN, "file is in use", path)
    return PermissionError(errno.EACCES, "native filesystem operation refused", path)


def _user_sid():
    token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
    try:
        return win32security.GetTokenInformation(token, win32security.TokenUser)[0]
    finally:
        token.Close()


def _owner_sid():
    token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
    try:
        return win32security.GetTokenInformation(token, win32security.TokenOwner)
    finally:
        token.Close()


def _trusted_sids():
    return (_user_sid(), win32security.CreateWellKnownSid(win32security.WinLocalSystemSid),
            win32security.CreateWellKnownSid(win32security.WinBuiltinAdministratorsSid))


def _private_attributes(*, directory: bool = False):
    descriptor = win32security.SECURITY_DESCRIPTOR()
    descriptor.SetSecurityDescriptorOwner(_user_sid(), False)
    acl = win32security.ACL()
    flags = win32con.OBJECT_INHERIT_ACE | win32con.CONTAINER_INHERIT_ACE if directory else 0
    for sid in _trusted_sids():
        acl.AddAccessAllowedAceEx(win32security.ACL_REVISION, flags, ntsecuritycon.FILE_ALL_ACCESS, sid)
    descriptor.SetSecurityDescriptorDacl(1, acl, 0)
    descriptor.SetSecurityDescriptorControl(win32security.SE_DACL_PROTECTED, win32security.SE_DACL_PROTECTED)
    attributes = pywintypes.SECURITY_ATTRIBUTES()
    attributes.SECURITY_DESCRIPTOR = descriptor
    attributes.bInheritHandle = False
    return attributes


def descriptor_path(descriptor: int) -> Path:
    try:
        value = win32file.GetFinalPathNameByHandle(msvcrt.get_osfhandle(descriptor), 0)
    except pywintypes.error as error:
        raise _error(error) from None
    if value.startswith("\\\\?\\UNC\\"):
        value = "\\\\" + value[8:]
    elif value.startswith("\\\\?\\"):
        value = value[4:]
    return Path(value)


def _path(path, descriptor: int | None):
    if descriptor is None:
        return Path(path)
    child = Path(path)
    if child.is_absolute() or len(child.parts) != 1 or child.name in ("", ".", "..") or ":" in child.name:
        raise OSError(errno.EINVAL, "expected one directory-relative entry")
    return descriptor_path(descriptor) / child


def open(path, flags: int, mode: int = 0o777, *, dir_fd: int | None = None) -> int:
    target = _path(path, dir_fd)
    directory = bool(flags & O_DIRECTORY)
    access = ntsecuritycon.FILE_READ_ATTRIBUTES if flags & _INSPECT else win32con.GENERIC_READ
    if not directory and flags & (os.O_WRONLY | os.O_RDWR):
        access = (win32con.GENERIC_READ if flags & os.O_RDWR else 0) | win32con.GENERIC_WRITE
    if flags & os.O_APPEND:
        access = ntsecuritycon.FILE_APPEND_DATA | win32con.READ_CONTROL
    disposition = win32con.OPEN_EXISTING
    if flags & os.O_CREAT:
        disposition = win32con.CREATE_NEW if flags & os.O_EXCL else win32con.OPEN_ALWAYS
    native_flags = win32file.FILE_FLAG_OPEN_REPARSE_POINT | win32con.FILE_FLAG_BACKUP_SEMANTICS
    handle = None
    try:
        # No FILE_SHARE_DELETE: the opened object remains named while held.
        handle = win32file.CreateFile(str(target), access,
            win32con.FILE_SHARE_READ | win32con.FILE_SHARE_WRITE,
            _private_attributes() if flags & os.O_CREAT and mode & 0o077 == 0 else None,
            disposition, native_flags, None)
        attributes = win32file.GetFileInformationByHandle(handle)[0]
        if attributes & win32con.FILE_ATTRIBUTE_REPARSE_POINT and not flags & _INSPECT:
            raise OSError(errno.ELOOP, "reparse points are not supported", str(target))
        if not flags & _INSPECT and directory != bool(attributes & win32con.FILE_ATTRIBUTE_DIRECTORY):
            raise OSError(errno.ENOTDIR if directory else errno.EISDIR,
                          "entry has the wrong file type", str(target))
        if flags & os.O_TRUNC:
            win32file.SetFilePointer(handle, 0, win32con.FILE_BEGIN)
            win32file.SetEndOfFile(handle)
        raw = handle.Detach()
        handle = None
        try:
            return msvcrt.open_osfhandle(raw, (flags & (os.O_RDONLY | os.O_WRONLY | os.O_RDWR | os.O_APPEND)) | os.O_BINARY)
        except BaseException:
            win32api.CloseHandle(raw)
            raise
    except pywintypes.error as error:
        raise _error(error, str(target)) from None
    finally:
        if handle is not None:
            handle.Close()


def mkdir(path, mode: int = 0o777, *, dir_fd: int | None = None) -> None:
    target = _path(path, dir_fd)
    try:
        win32file.CreateDirectory(str(target), _private_attributes(directory=True) if mode & 0o077 == 0 else None)
    except pywintypes.error as error:
        raise _error(error, str(target)) from None


def stat(path, *, dir_fd: int | None = None, follow_symlinks: bool = True):
    if isinstance(path, int):
        return os.fstat(path)
    target = _path(path, dir_fd)
    # CPython 3.12 path stat reports birth time as ctime, while fstat reports
    # change time. Inspect one no-follow handle, including its reparse flag,
    # without a separate path check that could observe a different entry.
    descriptor = open(target, os.O_RDONLY | _INSPECT)
    try:
        return os.fstat(descriptor)
    finally:
        os.close(descriptor)


def listdir(path):
    return os.listdir(descriptor_path(path) if isinstance(path, int) else path)


def replace(src, dst, *, src_dir_fd=None, dst_dir_fd=None):
    return os.replace(_path(src, src_dir_fd), _path(dst, dst_dir_fd))


def fchmod(descriptor: int, mode: int) -> None:
    # NTFS has no POSIX executable mode. Preserve the private creation ACL;
    # never pretend chmod sets Windows access control.
    if mode & 0o022:
        raise ValueError("POSIX write modes cannot configure a Windows ACL")


def _security(descriptor: int):
    try:
        return win32security.GetSecurityInfo(msvcrt.get_osfhandle(descriptor), win32security.SE_FILE_OBJECT,
            win32security.OWNER_SECURITY_INFORMATION | win32security.DACL_SECURITY_INFORMATION)
    except pywintypes.error as error:
        raise _error(error) from None


def owned_by_caller(descriptor: int) -> bool:
    return _security(descriptor).GetSecurityDescriptorOwner() in (_user_sid(), _owner_sid())


def trust_issue(descriptor: int, *, catalog: bool = False, private: bool = False) -> str | None:
    security = _security(descriptor)
    trusted = _trusted_sids()
    # Elevated Windows tokens may create ordinary files owned by the token's
    # default owner (Administrators), rather than its individual user SID.
    owners = trusted if catalog else (trusted[0], _owner_sid())
    if security.GetSecurityDescriptorOwner() not in owners:
        return "belongs to another user"
    # Python's private directory ACL grants OW (the already checked owner),
    # rather than spelling that account's SID in each inheritable ACE.
    trusted += (win32security.CreateWellKnownSid(win32security.WinCreatorOwnerRightsSid),)
    acl = security.GetSecurityDescriptorDacl()
    if acl is None:
        return "has no access-control restrictions"
    writes = (ntsecuritycon.FILE_WRITE_DATA | ntsecuritycon.FILE_APPEND_DATA | ntsecuritycon.FILE_WRITE_EA
              | ntsecuritycon.FILE_WRITE_ATTRIBUTES | ntsecuritycon.FILE_DELETE_CHILD | win32con.DELETE
              | win32con.WRITE_DAC | win32con.WRITE_OWNER | win32con.GENERIC_WRITE | win32con.GENERIC_ALL)
    rights = writes | (ntsecuritycon.FILE_READ_DATA | win32con.GENERIC_READ if private else 0)
    creator_owner = win32security.CreateWellKnownSid(win32security.WinCreatorOwnerSid)
    for index in range(acl.GetAceCount()):
        ace = acl.GetAce(index)
        kind, flags = ace[0]
        if kind == win32security.ACCESS_DENIED_ACE_TYPE:
            continue
        if kind != win32security.ACCESS_ALLOWED_ACE_TYPE:
            return "has unsupported access-control entries"
        # CREATOR_OWNER maps to the creator of each new child, not a foreign
        # account. Other inherit-only grants can expose SQLite journals/WAL.
        if flags & win32con.INHERIT_ONLY_ACE and ace[-1] == creator_owner:
            continue
        if ace[-1] not in trusted and ace[1] & rights:
            return "can be accessed by other accounts" if private else "can be written by other accounts"
    return None


def flock(descriptor: int, operation: int) -> None:
    handle = msvcrt.get_osfhandle(descriptor)
    overlap = pywintypes.OVERLAPPED()
    try:
        if operation & 8:
            win32file.UnlockFileEx(handle, 1, 0, overlap)
        else:
            flags = win32con.LOCKFILE_EXCLUSIVE_LOCK if operation & 2 else 0
            if operation & 4:
                flags |= win32con.LOCKFILE_FAIL_IMMEDIATELY
            win32file.LockFileEx(handle, flags, 1, 0, overlap)
    except pywintypes.error as error:
        raise _error(error) from None


def process_job(process):
    """Attach our child before sending its request; closing kills descendants."""
    # This binding requires a Unicode name. A unique name gives each request
    # its own job and avoids attaching to another request's process tree.
    job = win32job.CreateJobObject(None, 'capalith-' + uuid.uuid4().hex)
    try:
        limits = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
        limits['BasicLimitInformation']['LimitFlags'] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, limits)
        win32job.AssignProcessToJobObject(job, int(process._handle))
        return job
    except BaseException:
        job.Close()
        raise
