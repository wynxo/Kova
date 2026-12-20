"""Kernel confinement for ``run_command`` (Linux Landlock).

A safe command runs without an approval prompt only when the operating system
can confine filesystem reads/writes and deny socket networking. Landlock limits
filesystem access to explicit project/runtime roots; a seccomp filter blocks
socket syscalls. If either boundary cannot be established, commands require
approval instead of running with weaker isolation.

The policy lives in ``permissions.needs_approval``; this module only answers
"can we confine?" and builds the wrapper that applies the boundary in the
child before ``exec``.
"""

from __future__ import annotations

import ctypes
import errno
import os
import platform
import sys
import tempfile
from pathlib import Path

# ``landlock_create_ruleset``, ``landlock_add_rule`` and
# ``landlock_restrict_self`` share these numbers on every mainstream Linux
# architecture (the generic syscall table).
_SYS_CREATE_RULESET = 444
_SYS_ADD_RULE = 445
_SYS_RESTRICT_SELF = 446
_CREATE_RULESET_VERSION = 1
_RULE_PATH_BENEATH = 1
_PR_SET_NO_NEW_PRIVS = 38

# Filesystem rights are handled explicitly: project/temp roots are readable
# and writable; system runtime roots are read-only; everything else is denied.
_READ_FILE = 1 << 2
_READ_DIR = 1 << 3
_READ_RIGHTS = _READ_FILE | _READ_DIR
_WRITE_FILE = 1 << 1
_REMOVE_DIR = 1 << 4
_REMOVE_FILE = 1 << 5
_MAKE_CHAR = 1 << 6
_MAKE_DIR = 1 << 7
_MAKE_REG = 1 << 8
_MAKE_SOCK = 1 << 9
_MAKE_FIFO = 1 << 10
_MAKE_BLOCK = 1 << 11
_MAKE_SYM = 1 << 12
_REFER = 1 << 13     # ABI 2: rename/link across directories
_TRUNCATE = 1 << 14  # ABI 3: truncate(2)
_DEVICE_READ_WRITE_RIGHTS = _READ_FILE | _WRITE_FILE | _TRUNCATE
_DEVICE_WRITE_RIGHTS = _WRITE_FILE | _TRUNCATE

# seccomp syscall numbers for supported Linux ABIs. Deny socket creation and
# every operation that can use an inherited socket, including UDP send/receive.
_NETWORK_SYSCALLS = {
    "x86_64": (41, 42, 43, 44, 45, 46, 47, 48, 49, 50, 51, 52, 53, 54, 55, 288, 299, 307, 425, 426, 427),
    "aarch64": (198, 199, 200, 201, 202, 203, 204, 205, 206, 207, 208, 209, 210, 211, 212, 242, 243, 269, 425, 426, 427),
}
_PR_SET_SECCOMP = 22
_SECCOMP_MODE_FILTER = 2
_BPF_LD_W_ABS = 0x20
_BPF_JMP_JEQ_K = 0x15
_BPF_JMP_JSET_K = 0x45
_BPF_RET_K = 0x06
_SECCOMP_RET_KILL_PROCESS = 0x80000000
_SECCOMP_RET_ERRNO = 0x00050000
_SECCOMP_RET_ALLOW = 0x7FFF0000
_AUDIT_ARCH = {"x86_64": 0xC000003E, "aarch64": 0xC00000B7}

EXIT_UNAVAILABLE = 125

_abi: int | None = None


class _RulesetAttr(ctypes.Structure):
    _fields_ = [("handled_access_fs", ctypes.c_uint64)]


class _PathBeneathAttr(ctypes.Structure):
    _pack_ = 1
    _fields_ = [("allowed_access", ctypes.c_uint64), ("parent_fd", ctypes.c_int32)]


def _libc() -> ctypes.CDLL:
    library = ctypes.CDLL(None, use_errno=True)
    library.syscall.restype = ctypes.c_long
    return library


def abi_version() -> int:
    """The kernel's Landlock ABI version, or 0 when it is not usable."""
    global _abi
    if _abi is not None:
        return _abi
    _abi = 0
    if sys.platform == "linux" and os.environ.get("KOVA_SANDBOX", "").strip().lower() not in {
            "off", "0", "false", "no", "none"}:
        try:
            version = _libc().syscall(_SYS_CREATE_RULESET, None, ctypes.c_size_t(0),
                                      ctypes.c_uint32(_CREATE_RULESET_VERSION))
            if version > 0:
                _abi = int(version)
        except (AttributeError, OSError):
            pass
    return _abi


def available(*, strict: bool = False, root: Path | None = None) -> bool:
    """True when the requested filesystem confinement can be installed.

    Strict mode must never grant the entire home directory (or an ancestor
    containing it) as a writable project root: that would expose credentials
    such as ~/.ssh despite the read boundary.
    """
    if abi_version() <= 0:
        return False
    if not strict:
        return True
    if platform.machine().lower() not in _NETWORK_SYSCALLS:
        return False
    if root is not None:
        try:
            project = Path(root).expanduser().resolve()
            home = Path.home().resolve()
            if project == home or home.is_relative_to(project):
                return False
        except (OSError, RuntimeError):
            return False
    return True


def _rights(abi: int, *, strict: bool = False) -> int:
    rights = (_WRITE_FILE | _REMOVE_DIR | _REMOVE_FILE | _MAKE_CHAR | _MAKE_DIR | _MAKE_REG
              | _MAKE_SOCK | _MAKE_FIFO | _MAKE_BLOCK | _MAKE_SYM)
    if strict:
        rights |= _READ_RIGHTS
    if abi >= 2:
        rights |= _REFER
    if abi >= 3:
        rights |= _TRUNCATE
    return rights


def _check(result: int, action: str) -> int:
    if result < 0:
        code = ctypes.get_errno()
        raise OSError(code, f"{action}: {os.strerror(code)}")
    return result


def _allow(libc, ruleset: int, path: Path, allowed: int) -> None:
    """Permit ``allowed`` on a path (a directory, or a single device file)."""
    try:
        descriptor = os.open(path, os.O_PATH | os.O_CLOEXEC)
    except OSError:
        return  # a path this machine does not have is simply not allowed
    try:
        rule = _PathBeneathAttr(allowed, descriptor)
        _check(libc.syscall(_SYS_ADD_RULE, ruleset, _RULE_PATH_BENEATH,
                            ctypes.byref(rule), 0), f"landlock_add_rule {path}")
    finally:
        os.close(descriptor)


def _existing_paths(candidates: list[Path], *, directories_only: bool) -> list[Path]:
    roots: list[Path] = []
    for candidate in candidates:
        try:
            resolved = candidate.expanduser().resolve()
            valid = resolved.is_dir() if directories_only else resolved.exists()
        except OSError:
            continue
        if valid and resolved not in roots:
            roots.append(resolved)
    return roots


def writable_roots(root: Path) -> list[Path]:
    """Directories a confined command may read/write: project and temp space."""
    return _existing_paths(
        [Path(root), Path(tempfile.gettempdir()), Path("/tmp"), Path("/var/tmp")],
        directories_only=True,
    )


def readable_roots(root: Path) -> list[Path]:
    """Minimal read-only runtime paths; notably excludes the user's home and /etc."""
    del root
    return _existing_paths(
        [Path("/usr"), Path("/bin"), Path("/sbin"), Path("/lib"), Path("/lib64"),
         Path(sys.prefix), Path(sys.base_prefix), Path(__file__).resolve().parents[1],
         Path(__file__).resolve().parents[2] / "tests",
         Path("/etc/ssl/certs"), Path("/etc/ld.so.cache"), Path("/etc/localtime"),
         Path("/dev/null"), Path("/dev/zero"), Path("/dev/urandom"), Path("/dev/random")],
        directories_only=False,
    )


class _SockFilter(ctypes.Structure):
    _fields_ = [("code", ctypes.c_uint16), ("jt", ctypes.c_uint8),
                ("jf", ctypes.c_uint8), ("k", ctypes.c_uint32)]


class _SockFprog(ctypes.Structure):
    _fields_ = [("length", ctypes.c_uint16), ("filters", ctypes.POINTER(_SockFilter))]


def _deny_network(libc) -> None:
    """Install a seccomp filter that denies socket creation and socket I/O."""
    numbers = _NETWORK_SYSCALLS.get(platform.machine().lower())
    if not numbers:
        raise OSError(errno.ENOTSUP, "network confinement is unsupported on this architecture")
    architecture = platform.machine().lower()
    instructions = [
        _SockFilter(_BPF_LD_W_ABS, 0, 0, 4),
        _SockFilter(_BPF_JMP_JEQ_K, 1, 0, _AUDIT_ARCH[architecture]),
        _SockFilter(_BPF_RET_K, 0, 0, _SECCOMP_RET_KILL_PROCESS),
        _SockFilter(_BPF_LD_W_ABS, 0, 0, 0),
    ]
    if architecture == "x86_64":
        # x32 shares AUDIT_ARCH_X86_64 but sets this syscall-number bit.
        # Reject the compat ABI rather than leaving its socket syscall numbers open.
        instructions.extend([
            _SockFilter(_BPF_JMP_JSET_K, 0, 1, 0x40000000),
            _SockFilter(_BPF_RET_K, 0, 0, _SECCOMP_RET_KILL_PROCESS),
        ])
    for number in numbers:
        instructions.append(_SockFilter(_BPF_JMP_JEQ_K, 0, 1, number))
        instructions.append(_SockFilter(_BPF_RET_K, 0, 0, _SECCOMP_RET_ERRNO | errno.EPERM))
    instructions.append(_SockFilter(_BPF_RET_K, 0, 0, _SECCOMP_RET_ALLOW))
    array_type = _SockFilter * len(instructions)
    array = array_type(*instructions)
    program = _SockFprog(len(instructions), array)
    _check(libc.prctl(_PR_SET_SECCOMP, _SECCOMP_MODE_FILTER, ctypes.byref(program)),
           "prctl(SECCOMP_MODE_FILTER)")


def apply(root: Path, *, strict: bool = False) -> None:
    """Apply filesystem confinement, with optional read/network isolation."""
    abi = abi_version()
    if not available(strict=strict, root=root):
        raise OSError(errno.ENOTSUP, "required command confinement is not available")
    libc = _libc()
    rights = _rights(abi, strict=strict)
    ruleset = _RulesetAttr(rights)
    descriptor = _check(libc.syscall(_SYS_CREATE_RULESET, ctypes.byref(ruleset),
                                     ctypes.sizeof(ruleset), 0),
                        "landlock_create_ruleset")
    try:
        for directory in writable_roots(root):
            _allow(libc, descriptor, directory, rights)
        if strict:
            for path in readable_roots(root):
                _allow(libc, descriptor, path, _READ_RIGHTS if path.is_dir() else _READ_FILE)
        device_rights = _DEVICE_READ_WRITE_RIGHTS if strict else _DEVICE_WRITE_RIGHTS
        _allow(libc, descriptor, Path("/dev/null"), device_rights & rights)
        _check(libc.prctl(_PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0), "prctl(NO_NEW_PRIVS)")
        _check(libc.syscall(_SYS_RESTRICT_SELF, descriptor, 0), "landlock_restrict_self")
        if strict:
            _deny_network(libc)
    finally:
        os.close(descriptor)


def wrap(argv: list[str], root: Path, status_fd: int | None = None, *,
         strict: bool = False) -> list[str] | None:
    """Build the wrapper command for the requested sandbox policy."""
    if not available(strict=strict, root=root):
        return None
    status = ["--status-fd", str(status_fd)] if status_fd is not None else []
    mode = ["--strict"] if strict else []
    return [sys.executable, "-m", "kova.sandbox", *status, *mode,
            str(Path(root).resolve()), "--", *argv]


def main(args: list[str] | None = None) -> int:
    """Apply confinement, then replace this process with the command."""
    arguments = list(sys.argv[1:] if args is None else args)
    status_fd = None
    if arguments[:1] == ["--status-fd"]:
        status_fd = int(arguments[1])
        arguments = arguments[2:]
    strict = False
    if arguments[:1] == ["--strict"]:
        strict = True
        arguments = arguments[1:]
    if len(arguments) < 3 or arguments[1] != "--":
        sys.stderr.write("usage: python -m kova.sandbox [--strict] ROOT -- COMMAND [ARG...]\n")
        return 2
    root, command = Path(arguments[0]), arguments[2:]
    try:
        apply(root, strict=strict)
    except OSError as exc:
        # Never fall through to an unconfined exec: a broken sandbox is an error.
        sys.stderr.write(f"kova: could not establish the command sandbox: {exc}\n")
        return EXIT_UNAVAILABLE
    if status_fd is not None:
        os.write(status_fd, b"ready")
        os.close(status_fd)  # The command cannot forge setup status.
    try:
        os.execvpe(command[0], command, os.environ)
    except OSError as exc:
        sys.stderr.write(f"kova: could not run {command[0]}: {exc}\n")
        return 127


if __name__ == "__main__":
    raise SystemExit(main())
