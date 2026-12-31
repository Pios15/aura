"""Operator-only Docker settings. No project-provided seccomp JSON or fallback."""
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import platform
import re
import tempfile


NESTED = "nested-v1"

# Native Linux x86-64 only. Keep the general-purpose calls grouped for review.
# Compare the non-namespace rules against the pinned Moby baseline in docs/sandbox.md.
_COMMON = """
read write readv writev pread64 pwrite64 preadv pwritev preadv2 pwritev2
open openat openat2 creat close close_range dup dup2 dup3 fcntl ioctl flock
lseek fsync fdatasync sync_file_range fadvise64 fallocate readahead
truncate ftruncate sendfile copy_file_range splice tee vmsplice
access faccessat faccessat2 stat lstat fstat newfstatat statx statfs fstatfs
getcwd chdir fchdir getdents getdents64 mkdir mkdirat rmdir rename renameat renameat2
link linkat unlink unlinkat symlink symlinkat readlink readlinkat mknod mknodat
chmod fchmod fchmodat fchmodat2 chown fchown lchown fchownat umask
utime utimes futimesat utimensat getxattr lgetxattr fgetxattr listxattr llistxattr
flistxattr setxattr lsetxattr fsetxattr removexattr lremovexattr fremovexattr
inotify_init inotify_init1 inotify_add_watch inotify_rm_watch
brk mmap mprotect madvise mincore mremap msync munmap mlock mlock2 munlock
mlockall munlockall memfd_create membarrier
fork vfork execve execveat exit exit_group wait4 waitid pidfd_open pidfd_send_signal
getpid getppid gettid getpgrp getpgid setpgid getsid setsid
getuid geteuid getgid getegid getgroups getresuid getresgid setuid setgid
setgroups setresuid setresgid setreuid setregid setfsuid setfsgid
capget capset prctl arch_prctl seccomp landlock_create_ruleset landlock_add_rule landlock_restrict_self
getrlimit setrlimit prlimit64 getrusage getpriority setpriority uname sysinfo getrandom
futex futex_waitv set_tid_address set_robust_list get_robust_list rseq
sched_yield sched_getaffinity sched_setaffinity sched_getattr sched_getscheduler
sched_getparam sched_get_priority_min sched_get_priority_max getcpu
rt_sigaction rt_sigprocmask rt_sigpending rt_sigreturn rt_sigsuspend rt_sigtimedwait
rt_sigqueueinfo rt_tgsigqueueinfo sigaltstack signalfd signalfd4 kill tkill tgkill
restart_syscall pause alarm time times gettimeofday nanosleep clock_nanosleep
clock_gettime clock_getres getitimer setitimer timer_create timer_delete
timer_gettime timer_settime timer_getoverrun timerfd_create timerfd_gettime timerfd_settime
pipe pipe2 eventfd eventfd2 poll ppoll select pselect6 epoll_create epoll_create1
epoll_ctl epoll_wait epoll_pwait epoll_pwait2
bind connect listen accept accept4 getsockname getpeername getsockopt setsockopt
sendto sendmsg sendmmsg recvfrom recvmsg recvmmsg shutdown
""".split()


def nested_profile() -> bytes:
    allow = "SCMP_ACT_ALLOW"
    rules = [dict(names=_COMMON, action=allow),
             dict(names=["clone3"], action="SCMP_ACT_ERRNO", errnoRet=38)]

    def exact(name, index, *values):
        for value in values:
            rules.append(dict(names=[name], action=allow,
                              args=[dict(index=index, op="SCMP_CMP_EQ", value=value)]))

    def masked(name, index, mask, expected):
        rules.append(dict(names=[name], action=allow,
                          args=[dict(index=index, op="SCMP_CMP_MASKED_EQ", value=mask, valueTwo=expected)]))

    exact("socket", 0, 1, 2, 10, 16)  # Unix, IPv4, IPv6, netlink
    exact("socketpair", 0, 1)
    masked("clone", 0, 0x7e020000, 0)  # Normal processes and threads without namespaces.

    # Bubblewrap uses SIGCHLD with new user, mount, IPC, PID and network namespaces.
    exact("clone", 0, 0x78020011)
    exact("unshare", 0, 0x10000000)  # CLONE_NEWUSER
    rules.append(dict(names=["pivot_root"], action=allow))
    exact("umount2", 1, 2)  # MNT_DETACH
    # tmpfs, proc, devpts, recursive slave/private, bind and recursive bind.
    exact("mount", 3, 6, 14, 10, 0x8c000, 0x4c000, 0x9000, 0xd000, 0xc0edd000)
    # Bind remount must preserve NOSUID. Permit only RO, NODEV, NOEXEC and atime variants.
    masked("mount", 3, 0xffffffff ^ 0x200c0d, 0x9022)
    profile = dict(defaultAction="SCMP_ACT_ERRNO", defaultErrnoRet=1,
                   architectures=["SCMP_ARCH_X86_64"], syscalls=rules)
    return json.dumps(profile, sort_keys=True, separators=(",", ":")).encode()


PROFILE_SHA = "185a16ad280113be7cde8931b1bde185d6aaa3b1fd8b13759dc82b6242238f72"


@dataclass(frozen=True)
class OperatorOptions:
    read_only: bool = False
    home_tmpfs: str = ""
    nested_bubblewrap: bool = False  # Legacy trusted adapter API only.
    isolated_codex: bool = False
    sandbox: str = "default"

    def flags(self):
        flags = []
        if self.read_only:
            flags.append("--read-only-operator")
        if self.home_tmpfs:
            flags.extend(["--operator-home-tmpfs", self.home_tmpfs])
        if self.nested_bubblewrap:
            flags.append("--nested-bubblewrap")
        if self.isolated_codex:
            flags.append("--isolated-codex")
        if self.sandbox != "default":
            if self.sandbox != NESTED or self.nested_bubblewrap or not (self.read_only and self.isolated_codex):
                raise ValueError("Nested sandbox requires isolated Codex, read-only root and filtered seccomp")
            flags.extend(["--operator-seccomp-sha256", PROFILE_SHA])
        return flags

    @classmethod
    def from_flags(cls, flags):
        # Only accept a canonical set of flags generated by this runtime.
        home = ""
        if "--operator-home-tmpfs" in flags:
            pos = flags.index("--operator-home-tmpfs") + 1
            if pos < len(flags):
                home = flags[pos]
        options = cls("--read-only-operator" in flags, home, "--nested-bubblewrap" in flags,
                      "--isolated-codex" in flags, NESTED if "--operator-seccomp-sha256" in flags else "default")
        if options.flags() != flags:
            raise ValueError("Unknown or changed Operator settings. Use the reviewed lock.")
        return options

    @classmethod
    def nested(cls):
        return cls(read_only=True, isolated_codex=True, sandbox=NESTED)


@contextmanager
def docker_options(options: OperatorOptions):
    """Keep the private filter file alive until Docker has consumed the options."""
    options.flags()
    flags = []
    if options.read_only:
        flags.append("--read-only")
    if options.home_tmpfs:
        home = options.home_tmpfs
        if not re.fullmatch(r"/home/[a-zA-Z0-9._-]+", home) or Path(home).name in ("", ".", ".."):
            raise ValueError("Expected an Operator home directory under /home")
        flags.extend(["--tmpfs", home + ":rw,nosuid,nodev,size=256m,uid=1000,gid=1000,mode=0700"])
    if options.nested_bubblewrap:
        flags.append("--security-opt=seccomp=unconfined")
    if options.sandbox == NESTED:
        if platform.system() != "Linux" or platform.machine() != "x86_64":
            raise ValueError("nested-v1 requires native Linux x86-64")
        data = nested_profile()
        if hashlib.sha256(data).hexdigest() != PROFILE_SHA:
            raise ValueError("Operator seccomp profile changed")
        with tempfile.NamedTemporaryFile(suffix=".json") as profile:
            profile.write(data)
            profile.flush()
            yield [*flags, "--security-opt=seccomp=" + profile.name]
    else:
        yield flags


def check_receipt(state, report):
    flags = state.get("operator_flags", [])
    expected = None
    if "--operator-seccomp-sha256" in flags:
        OperatorOptions.from_flags(flags)
        expected = PROFILE_SHA
    if report.get("operator_seccomp_sha256") != expected:
        raise ValueError("Operator sandbox evidence differs from the plan")
