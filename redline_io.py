"""Directory-relative, no-follow file operations for Redline storage."""
import os
import secrets
import stat
from contextlib import contextmanager
from pathlib import Path


def _leaf(name):
    if not name or name in ('.', '..') or Path(name).name != name or '\0' in name:
        raise PermissionError('expected one path component')
    if os.name == 'nt' and ':' in name:
        raise PermissionError('alternate data streams are not supported')
    return name


if os.name == 'nt':
    import _winapi
    import ctypes as ct
    import msvcrt
    from ctypes.wintypes import HANDLE, ULONG, USHORT

    class _String(ct.Structure):
        _fields_ = [('length', USHORT), ('capacity', USHORT), ('buffer', ct.c_wchar_p)]

    class _Attributes(ct.Structure):
        _fields_ = [('size', ULONG), ('root', HANDLE), ('name', ct.POINTER(_String)),
                    ('flags', ULONG), ('security', HANDLE), ('qos', HANDLE)]

    class _Rename(ct.Structure):
        _fields_ = [('replace', ULONG), ('root', HANDLE), ('length', ULONG), ('name', ct.c_wchar * 256)]

    _nt = ct.WinDLL('ntdll')
    _Status = ct.c_size_t * 2  # IO_STATUS_BLOCK
    _OPEN, _CREATE, _OPEN_IF = 1, 2, 3
    _DIRECTORY, _NON_DIRECTORY = 1, 0x40
    _SYNCHRONOUS, _OPEN_REPARSE_POINT = 0x20, 0x200000
    _READ, _WRITE_DELETE, _TRAVERSE = 0x120089, 0x130116, 0x1000A0

    def _check(status):
        if status < 0:
            raise ct.WinError(_nt.RtlNtStatusToDosError(status))

    def _open_at(parent, name, access, disposition, kind):
        # One component per open. Inspect the opened object, not a second path lookup.
        size = len(_leaf(name).encode('utf-16-le'))
        if size > 510:
            raise PermissionError('component too long')
        text = _String(size, size, name)
        attrs = _Attributes(ct.sizeof(_Attributes), parent, ct.pointer(text), 0x40, None, None)
        handle = HANDLE()
        share = 0 if disposition == _CREATE else 3  # no delete sharing while pinned
        _check(_nt.NtCreateFile(ct.byref(handle), access, ct.byref(attrs), ct.byref(_Status()),
                                None, 0, share, disposition, kind | _SYNCHRONOUS | _OPEN_REPARSE_POINT, None, 0))
        try:
            assert handle.value is not None
            if disposition == _CREATE:  # Exclusive create cannot open an existing link.
                return handle.value
            tag = (ULONG * 2)()
            if not ct.windll.kernel32.GetFileInformationByHandleEx(handle, 9, ct.byref(tag), ct.sizeof(tag)):
                raise ct.WinError()
            if tag[0] & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise PermissionError('reparse point rejected')
            return handle.value
        except BaseException:
            if handle.value is not None:
                _winapi.CloseHandle(handle.value)
            raise

    def _set_info(fd, kind, data):
        handle = HANDLE(msvcrt.get_osfhandle(fd))
        _check(_nt.NtSetInformationFile(handle, ct.byref(_Status()), ct.byref(data), ct.sizeof(data), kind))

    def _rename(fd, parent, name):
        target = _Rename(1, parent, len(name.encode('utf-16-le')), name)
        _set_info(fd, 10, target)  # FileRenameInformation

    def _file(parent, name, create=False):
        handle = _open_at(parent, name, _WRITE_DELETE if create else _READ,
                          _CREATE if create else _OPEN, _NON_DIRECTORY)
        try:
            return msvcrt.open_osfhandle(handle, os.O_BINARY | (os.O_WRONLY if create else os.O_RDONLY))
        except BaseException:
            _winapi.CloseHandle(handle)
            raise

    _close = _winapi.CloseHandle
else:
    def _file(parent, name, create=False):
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL if create else os.O_RDONLY | os.O_NONBLOCK
        return os.open(_leaf(name), flags | os.O_NOFOLLOW, 0o600, dir_fd=parent)

    _close = os.close


@contextmanager
def directory(path, *, create=False):
    path = Path(path).absolute()
    if os.name == 'nt':
        if len(path.drive) != 2 or not path.drive.endswith(':'):
            raise NotImplementedError('local drive required')
        parent = _winapi.CreateFile(path.anchor, _TRAVERSE, 7, 0, 3, 0x02000000, 0)
    else:
        if not {os.open, os.unlink, os.rename, os.mkdir} <= os.supports_dir_fd:
            raise NotImplementedError('descriptor-relative storage unavailable')
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        parent = os.open(path.anchor, flags)
    try:
        for part in path.parts[1:]:
            if os.name == 'nt':
                child = _open_at(parent, part, _TRAVERSE, _OPEN_IF if create else _OPEN, _DIRECTORY)
            else:
                if create:
                    try:
                        os.mkdir(_leaf(part), 0o700, dir_fd=parent)
                    except FileExistsError:
                        pass
                child = os.open(_leaf(part), flags, dir_fd=parent)
            _close(parent)
            parent = child
        yield parent
    finally:
        _close(parent)


def reader(parent, name):
    return os.fdopen(_file(parent, name), 'r', encoding='utf-8')


def replace(parent, name, text):
    _leaf(name)
    temp = f'.redline-{secrets.token_hex(16)}.tmp'
    with os.fdopen(_file(parent, temp, create=True), 'wb', buffering=0) as stream:
        try:
            data = text.encode('utf-8')
            if stream.write(data) != len(data):
                raise OSError('short sidecar write')
            if os.name == 'nt':
                _rename(stream.fileno(), parent, name)
            else:
                os.replace(temp, name, src_dir_fd=parent, dst_dir_fd=parent)
        except BaseException:
            if os.name == 'nt':
                _set_info(stream.fileno(), 13, ct.c_ubyte(1))  # FileDispositionInformation
            else:
                os.unlink(temp, dir_fd=parent)
            raise
