"""Run someone else's code with resource limits: a time limit, a memory limit, and the whole process tree dies together.

    r = run_limited(cmd, cwd=.., env=.., timeout_s=120, mem_mb=2048)
    r.status    "ok" | "timeout" | "memory"        (a limit hit is neither a pass nor a fail: the caller records "input not compared" and counts it)
    r.returncode, r.stdout, r.stderr, r.seconds, r.peak_mb, r.alive_after (processes of the tree still alive after cleanup; must be 0)

Windows: one Job Object per run (ctypes, standard library). Its job-wide memory limit makes allocations beyond the limit fail, a polling loop
(50 ms) reads the job's peak memory and ends the run as soon as it reaches the limit, TerminateJobObject ends the whole tree (children and
grandchildren included), KILL_ON_JOB_CLOSE makes sure nothing outlives this process. Other systems: a new session + killpg and RLIMIT_AS
(written to the same contract, not exercised in the Windows test run).
Used for every run of foreign code (the Python source) AND of generated code (the converted functions): the same default limits on both sides.
Building is separate (BUILD_MEM_MB): a compiler needs more than the code it builds.
This is a resource guard, not a security boundary: see python_src/runner.py for what the isolation does and does not do.
"""
import os
import subprocess
import sys
import time

DEFAULT_TIMEOUT_S = 120
DEFAULT_MEM_MB = 2048
BUILD_TIMEOUT_S = 1800
BUILD_MEM_MB = 8192
POLL_S = 0.05
_FULL = 0.98          # peak memory at or above this share of the limit counts as "limit reached" (the allocation that would pass it fails)


# What a program we did not write gets from our environment. Windows needs the system variables to start Python and load DLLs; nothing else
# (no keys, tokens, proxies, user profile) is passed on.
KEEP_ENV = ("PATH", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "TEMP", "TMP", "COMSPEC", "PATHEXT", "OS", "PROCESSOR_ARCHITECTURE", "NUMBER_OF_PROCESSORS",
            "PG_ALLOW_NET", "TMPDIR")
# A build also needs to find the Rust toolchain, its package cache and the linker. Still by name: the code being built can read the environment
# while it compiles (`option_env!`), so registry tokens and proxies (they can hold a password) stay out.
BUILD_ENV = ("CARGO_HOME", "RUSTUP_HOME", "RUSTUP_TOOLCHAIN", "RUSTFLAGS", "CARGO_TARGET_DIR", "CARGO_INCREMENTAL", "CARGO_NET_OFFLINE", "HOME", "USERPROFILE",
             "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "ALLUSERSPROFILE", "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432",
             "COMMONPROGRAMFILES", "COMMONPROGRAMFILES(X86)", "COMMONPROGRAMW6432", "LIB", "LIBPATH", "INCLUDE", "VSINSTALLDIR", "VCINSTALLDIR",
             "VCTOOLSINSTALLDIR", "WINDOWSSDKDIR", "WINDOWSSDKVERSION", "UNIVERSALCRTSDKDIR", "UCRTVERSION", "CC", "CXX", "AR", "LD_LIBRARY_PATH",
             "PKG_CONFIG_PATH", "SDKROOT", "DEVELOPER_DIR", "MACOSX_DEPLOYMENT_TARGET",
             "RUSTC", "RUSTC_WRAPPER", "RUSTDOCFLAGS", "CARGO_ENCODED_RUSTFLAGS", "LIBRARY_PATH", "CPATH", "LIBCLANG_PATH", "VSCMD_ARG_TGT_ARCH",
             "VISUALSTUDIOVERSION", "WINDOWSLIBPATH", "WINDOWSSDKBINPATH", "SSL_CERT_FILE", "CARGO_HTTP_CAINFO", "CARGO_HTTP_CHECK_REVOKE")
BUILD_ENV_PREFIXES = ("CARGO_BUILD_", "CARGO_PROFILE_", "CARGO_TARGET_")


def sandbox_env(**more):
    """Environment for running someone else's code: everything cleared except what the interpreter needs (no keys, no tokens, no proxies)."""
    env = {k: v for k, v in os.environ.items() if k.upper() in KEEP_ENV}
    env["PYTHONUTF8"] = "1"            # the child reads and prints UTF-8 whatever the console code page is
    env.update(more)
    return env


def build_env(**more):
    """Environment for building converted code: sandbox_env plus what cargo, rustc, maturin and the linker need."""
    env = {k: v for k, v in os.environ.items() if k.upper() in BUILD_ENV or k.upper().startswith(BUILD_ENV_PREFIXES)}
    env.update(sandbox_env(**more))
    return env


class Limited:
    def __init__(self):
        self.returncode, self.stdout, self.stderr = None, "", ""
        self.status, self.seconds, self.peak_mb, self.alive_after = "ok", 0.0, 0.0, 0
        self.processes = None      # how many processes the run started in all, itself included (Windows; None = not counted)

    def reason(self, timeout_s, mem_mb):
        if self.status == "timeout":
            return f"resource limit exceeded: no result within {timeout_s} s"
        if self.status == "memory":
            return f"resource limit exceeded: memory reached {mem_mb} MB"
        return ""


if os.name == "nt":
    import ctypes
    from ctypes import wintypes

    _k = ctypes.WinDLL("kernel32", use_last_error=True)

    class _BASIC(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64), ("LimitFlags", wintypes.DWORD),
                    ("MinimumWorkingSetSize", ctypes.c_size_t), ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD)]

    class _IO(ctypes.Structure):
        _fields_ = [(n, ctypes.c_uint64) for n in ("r", "w", "o", "rb", "wb", "ob")]

    class _EXT(ctypes.Structure):
        _fields_ = [("Basic", _BASIC), ("Io", _IO), ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

    class _ACCT(ctypes.Structure):
        _fields_ = [("TotalUserTime", ctypes.c_int64), ("TotalKernelTime", ctypes.c_int64), ("ThisPeriodTotalUserTime", ctypes.c_int64),
                    ("ThisPeriodTotalKernelTime", ctypes.c_int64), ("TotalPageFaultCount", wintypes.DWORD), ("TotalProcesses", wintypes.DWORD),
                    ("ActiveProcesses", wintypes.DWORD), ("TotalTerminatedProcesses", wintypes.DWORD)]

    _k.CreateJobObjectW.restype = wintypes.HANDLE
    _k.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    _k.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    _k.QueryInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p]
    _k.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    _k.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _k.CloseHandle.argtypes = [wintypes.HANDLE]

    def _make_job(mem_bytes):
        job = _k.CreateJobObjectW(None, None)
        if not job:
            raise OSError("CreateJobObject failed: %d" % ctypes.get_last_error())
        e = _EXT()
        e.Basic.LimitFlags = 0x100 | 0x200 | 0x2000        # process memory, job memory, kill all when the job handle closes
        e.ProcessMemoryLimit = e.JobMemoryLimit = mem_bytes
        if not _k.SetInformationJobObject(job, 9, ctypes.byref(e), ctypes.sizeof(e)):
            raise OSError("SetInformationJobObject failed: %d" % ctypes.get_last_error())
        return job

    def _peak(job):
        e = _EXT()
        _k.QueryInformationJobObject(job, 9, ctypes.byref(e), ctypes.sizeof(e), None)
        return e.PeakJobMemoryUsed

    def _account(job):
        a = _ACCT()
        _k.QueryInformationJobObject(job, 1, ctypes.byref(a), ctypes.sizeof(a), None)
        return a

    def _active(job):
        return _account(job).ActiveProcesses

    _nt = ctypes.WinDLL("ntdll")
    _nt.NtResumeProcess.argtypes = [wintypes.HANDLE]
    _nt.NtResumeProcess.restype = ctypes.c_long
    CREATE_SUSPENDED = 0x4


def _run_windows(cmd, cwd, env, timeout_s, mem_mb, res, stdin=None):
    limit = mem_mb * 1024 * 1024
    job = _make_job(limit)
    t0 = time.time()
    p = subprocess.Popen(cmd, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL if stdin is None else subprocess.PIPE,
                         creationflags=CREATE_SUSPENDED)      # it runs only once it is in the job: a child it starts at once cannot stay outside
    try:
        if not _k.AssignProcessToJobObject(job, int(p._handle)):
            code = ctypes.get_last_error()
            p.kill()
            raise OSError("AssignProcessToJobObject failed: %d" % code)
        if _nt.NtResumeProcess(int(p._handle)) != 0:
            raise OSError("NtResumeProcess failed")
        out = err = None
        while True:
            try:
                todo, stdin = stdin, None                  # the input is handed over once; later rounds only wait
                out, err = p.communicate(todo, timeout=POLL_S)
                break
            except subprocess.TimeoutExpired:
                pass
            if _peak(job) >= limit * _FULL:
                res.status = "memory"
                break
            if time.time() - t0 > timeout_s:
                res.status = "timeout"
                break
        res.peak_mb = round(max(_peak(job), 0) / 1048576, 1)
        if res.status == "ok" and res.peak_mb >= mem_mb * _FULL:
            res.status = "memory"
    finally:
        res.processes = _account(job).TotalProcesses
        _k.TerminateJobObject(job, 1)                  # children and grandchildren too, also when this call is interrupted
        for _ in range(100):                           # ends within a few ms; wait to be able to say "nothing is left"
            if _active(job) == 0:
                break
            time.sleep(0.02)
        res.alive_after = _active(job)
        _k.CloseHandle(job)
    if out is None:
        try:
            out, err = p.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            out, err = b"", b""
    res.returncode = p.returncode
    return out, err


def _run_posix(cmd, cwd, env, timeout_s, mem_mb, res, stdin=None):                      # pragma: no cover  (contract only; the Windows run is the tested one)
    import resource
    import signal

    def pre():
        os.setsid()
        resource.setrlimit(resource.RLIMIT_AS, (mem_mb * 1048576, mem_mb * 1048576))
    p = subprocess.Popen(cmd, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL if stdin is None else subprocess.PIPE, preexec_fn=pre)
    try:
        out, err = p.communicate(stdin, timeout=timeout_s)
        if b"MemoryError" in err:
            res.status = "memory"
    except subprocess.TimeoutExpired:
        res.status = "timeout"
        out = err = None
    finally:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except OSError:
            pass
    if out is None:
        out, err = p.communicate()
    res.returncode = p.returncode
    return out, err


def run_limited(cmd, cwd=None, env=None, timeout_s=DEFAULT_TIMEOUT_S, mem_mb=DEFAULT_MEM_MB, stdin=None, raw=False):
    """stdin: bytes for the program's input (None: no input). raw: stdout and stderr stay bytes."""
    res = Limited()
    t0 = time.time()
    out, err = (_run_windows if os.name == "nt" else _run_posix)(cmd, cwd, env, timeout_s, mem_mb, res, stdin)
    res.seconds = round(time.time() - t0, 2)
    res.stdout = (out or b"").decode("utf-8", errors="replace")
    res.stderr = (err or b"").decode("utf-8", errors="replace")
    if res.status == "ok" and "MemoryError" in res.stderr and res.returncode not in (0, None):
        res.status = "memory"                           # the child reported the failed allocation itself
    if raw:
        res.stdout, res.stderr = out or b"", err or b""
    return res


if __name__ == "__main__":                              # tiny manual check: python limits.py <timeout_s> <mem_mb> -- cmd ...
    t, m = float(sys.argv[1]), int(sys.argv[2])
    r = run_limited(sys.argv[4:], timeout_s=t, mem_mb=m)
    print(r.status, r.returncode, r.seconds, r.peak_mb, r.alive_after)
