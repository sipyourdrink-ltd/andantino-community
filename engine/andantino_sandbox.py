"""Linux reader confinement. Called in a fresh interpreter before importing Lance."""

import ctypes as C
import errno
import os
from pathlib import Path
import sys

# linux/landlock.h, ABI 3 includes TRUNCATE. These syscall numbers are shared
# by x86-64 and aarch64. Do not guess on other architectures.
_CREATE_RULESET, _ADD_RULE, _RESTRICT_SELF = 444, 445, 446
_PATH_BENEATH = 1
_READ = (1 << 2) | (1 << 3)
_HANDLED = (1 << 15) - 1  # EXECUTE through TRUNCATE, inclusive
_PR_SET_NO_NEW_PRIVS = 38


class PathRule(C.Structure):
    _pack_ = 1
    _fields_ = [("access", C.c_uint64), ("parent_fd", C.c_int)]


def _check(result):
    if result < 0:
        raise OSError(C.get_errno(), "Linux reader confinement failed")
    return result


def _filesystem(libc, index, scratch):
    abi = _check(libc.syscall(_CREATE_RULESET, 0, 0, 1))
    if abi < 3:
        raise RuntimeError("The Linux reader requires Landlock ABI 3 or later")
    rights = C.c_uint64(_HANDLED)
    fd = _check(libc.syscall(_CREATE_RULESET, C.byref(rights), C.sizeof(rights), 0))
    try:
        def allow(path, access):
            directory = os.open(path, os.O_PATH | os.O_DIRECTORY | os.O_CLOEXEC)
            try:
                rule = PathRule(access, directory)
                _check(libc.syscall(_ADD_RULE, fd, _PATH_BENEATH, C.byref(rule), 0))
            finally:
                os.close(directory)

        # Python, shared libraries and CPU topology. Source files do not
        # need read access. Readiness checks only inspect their paths.
        for path in {*sys.path, "/lib", "/lib64", "/usr/lib", "/usr/local/lib",
                     "/sys/devices/system/cpu", "/sys/fs/cgroup", "/usr/share/zoneinfo"}:
            if path and Path(path).is_absolute() and Path(path).is_dir():
                allow(path, _READ)
        allow(index, _READ)
        allow(scratch, _HANDLED & ~1)  # Never execute scratch files.
        _check(libc.syscall(_RESTRICT_SELF, fd, 0))
    finally:
        os.close(fd)


def _seccomp():
    lib = C.CDLL("libseccomp.so.2", use_errno=True)
    lib.seccomp_init.argtypes = (C.c_uint32,)
    lib.seccomp_init.restype = C.c_void_p
    lib.seccomp_release.argtypes = lib.seccomp_load.argtypes = (C.c_void_p,)
    lib.seccomp_release.restype = None
    lib.seccomp_rule_add.argtypes = (C.c_void_p, C.c_uint32, C.c_int, C.c_uint)
    lib.seccomp_syscall_resolve_name.argtypes = (C.c_char_p,)
    ctx = lib.seccomp_init(0x7FFF0000)  # SCMP_ACT_ALLOW
    if not ctx:
        raise RuntimeError("Cannot initialize seccomp")
    try:
        # No inherited sockets. Keep socketpair for asyncio's private
        # wake-up pipe. Also block metadata changes outside Landlock's ABI.
        blocked = (
            "socket bind listen connect accept accept4 io_uring_setup pidfd_getfd "
            "ptrace process_vm_writev mount umount2 setns unshare "
            "fchmod fchmodat fchown fchownat utimensat "
            "setxattr lsetxattr fsetxattr removexattr lremovexattr fremovexattr"
        ).split()
        if os.uname().machine == "x86_64":
            blocked.extend("chmod chown lchown utime utimes futimesat".split())
        for name in blocked:
            nr = lib.seccomp_syscall_resolve_name(name.encode())
            if nr < 0 or lib.seccomp_rule_add(ctx, 0x00050000 | errno.EPERM, nr, 0):
                raise RuntimeError("Cannot install seccomp rule")
        # fchmodat2 is newer than some supported libseccomp releases.
        if lib.seccomp_rule_add(ctx, 0x00050000 | errno.EPERM, 452, 0):
            raise RuntimeError("Cannot install seccomp metadata rule")
        if lib.seccomp_load(ctx):
            raise RuntimeError("Cannot enforce seccomp")
    finally:
        lib.seccomp_release(ctx)


def restrict(index, scratch):
    if sys.platform != "linux" or os.uname().machine not in {"x86_64", "aarch64"}:
        raise RuntimeError("Unsupported Linux sandbox architecture")
    libc = C.CDLL(None, use_errno=True)
    _check(libc.prctl(_PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0))
    _seccomp()
    _filesystem(libc, index, scratch)
