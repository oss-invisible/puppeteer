"""What each handle of this process is, on Windows: its type and, where asking does not block, its name.

A count of handles says that something is kept and never what. `NtQueryInformationProcess` (ProcessHandleInformation) lists the handles
of the process itself, `NtQueryObject` says the type and the name of each. ⛔ THE NAME OF A SYNCHRONOUS PIPE BLOCKS the query for as long
as a read is pending on it, so a File handle is asked its name only when it is a file on a disk; any other is said by its type alone.
"""
from __future__ import annotations

import ctypes
from typing import List

_PROCESS_HANDLE_INFORMATION = 51
_OBJECT_NAME = 1
_OBJECT_TYPE = 2
_FILE_TYPE_DISK = 1
_LENGTH_MISMATCH = 0xC0000004


class _Entry(ctypes.Structure):
    _fields_ = [("handle", ctypes.c_void_p), ("handle_count", ctypes.c_size_t), ("pointer_count", ctypes.c_size_t),
                ("access", ctypes.c_uint32), ("type_index", ctypes.c_uint32), ("attributes", ctypes.c_uint32), ("reserved", ctypes.c_uint32)]


class _UnicodeString(ctypes.Structure):
    _fields_ = [("length", ctypes.c_uint16), ("maximum", ctypes.c_uint16), ("buffer", ctypes.c_void_p)]


def handles() -> List[str]:
    """``<type> <name or what it points at>`` for every handle this process holds now."""
    ntdll = ctypes.WinDLL("ntdll")
    kernel32 = ctypes.WinDLL("kernel32")
    ntdll.NtQueryInformationProcess.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p]
    ntdll.NtQueryInformationProcess.restype = ctypes.c_uint32
    ntdll.NtQueryObject.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p]
    ntdll.NtQueryObject.restype = ctypes.c_uint32
    kernel32.GetCurrentProcess.restype = ctypes.c_void_p
    for call in ("GetFileType", "GetProcessId", "GetThreadId"):
        getattr(kernel32, call).argtypes = [ctypes.c_void_p]
        getattr(kernel32, call).restype = ctypes.c_uint32

    size = 1 << 16
    while True:
        table = ctypes.create_string_buffer(size)
        status = ntdll.NtQueryInformationProcess(kernel32.GetCurrentProcess(), _PROCESS_HANDLE_INFORMATION, table, size, None)
        if status != _LENGTH_MISMATCH:
            break
        size *= 2
    if status:
        return ["(the handles could not be listed: status 0x%08x)" % status]

    def ask(handle: int, what: int) -> str:
        answer = ctypes.create_string_buffer(1 << 12)
        if ntdll.NtQueryObject(handle, what, answer, len(answer), None):
            return ""
        text = _UnicodeString.from_buffer(answer)
        return ctypes.wstring_at(text.buffer, text.length // 2) if text.buffer else ""

    count = ctypes.c_size_t.from_buffer(table).value
    entries = (_Entry * count).from_buffer(table, 2 * ctypes.sizeof(ctypes.c_size_t))
    out = []
    for entry in entries:
        handle = entry.handle
        kind = ask(handle, _OBJECT_TYPE)
        if not kind:
            continue
        if kind == "Process":
            name = "of pid %d" % kernel32.GetProcessId(handle)
        elif kind == "Thread":
            name = "of thread %d" % kernel32.GetThreadId(handle)
        elif kind == "File" and kernel32.GetFileType(handle) != _FILE_TYPE_DISK:
            name = "(not on a disk)"
        else:
            name = ask(handle, _OBJECT_NAME)
        out.append("%s %s" % (kind, name))
    return out
