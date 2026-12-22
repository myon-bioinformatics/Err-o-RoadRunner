"""Lightweight process monitoring and failure detection (stdlib only)."""

from __future__ import annotations

import collections
import os
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Sequence

DEFAULT_RING_BYTES = 64 * 1024
TIMEOUT_EXIT = 124
TERM_GRACE_SECONDS = 2.0
_USE_PROCESS_GROUP = os.name == "posix"
EXIT_MODE_CHILD = "child"
EXIT_MODE_SIGNAL = "signal"
EXIT_STOP = 0  # signal mode: investigation not run (stop)
EXIT_GO = 1  # signal mode: investigation path ran (go)
EXIT_USAGE = 2
_STDERR_TRACEBACK_MARKER = "Traceback (most recent call last):"


@dataclass
class WatchState:
    """Low-cost capture while the wrapped command runs."""

    started_at: float = field(default_factory=time.monotonic)
    stdout_tail: "RingBuffer" = field(default_factory=lambda: RingBuffer(DEFAULT_RING_BYTES))
    stderr_tail: "RingBuffer" = field(default_factory=lambda: RingBuffer(DEFAULT_RING_BYTES))
    command_argv: list[str] = field(default_factory=list)
    cwd: str | None = None
    launch_environment_names: tuple[str, ...] | None = None
    last_output_at: float = field(default_factory=time.monotonic)
    nudges: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class RunOutcome:
    exit_code: int | None
    effective_exit_code: int | None = None
    timed_out: bool = False
    signal_name: str | None = None
    termination_signal: str | None = None
    junit_failure: bool = False
    exception_type: str | None = None
    exception_message: str | None = None
    process_errors: list[dict[str, Any]] = field(default_factory=list)


class RingBuffer:
    """Fixed-size tail buffer for streamed text (UTF-8 safe enough for logs)."""

    def __init__(self, max_bytes: int) -> None:
        self._max = max(1024, max_bytes)
        self._chunks: collections.deque[tuple[bytes, str]] = collections.deque()
        self._size = 0

    def append(self, data: bytes, stream: str) -> None:
        if not data:
            return
        self._chunks.append((data, stream))
        self._size += len(data)
        while self._size > self._max and self._chunks:
            old, _ = self._chunks.popleft()
            self._size -= len(old)

    def text(self) -> str:
        raw = b"".join(chunk for chunk, _ in self._chunks)
        return raw.decode("utf-8", errors="replace")


def stderr_has_python_traceback(text: str) -> bool:
    return _STDERR_TRACEBACK_MARKER in text


def normalized_child_exit(outcome: RunOutcome) -> int:
    if outcome.timed_out:
        return TIMEOUT_EXIT
    if outcome.effective_exit_code is not None:
        return outcome.effective_exit_code
    if outcome.exit_code is not None:
        return outcome.exit_code
    return 1


def _stream_reader(
    pipe: Any,
    label: str,
    ring: RingBuffer,
    forward: Callable[[bytes], None],
    done: threading.Event,
    hear: Callable[[bytes, str], None] | None = None,
) -> None:
    try:
        while True:
            chunk = pipe.read(4096)
            if not chunk:
                break
            ring.append(chunk, label)
            forward(chunk)
            if hear is not None:
                hear(chunk, label)
    finally:
        done.set()


def probe_process_group(pgid: int | None) -> dict[str, Any]:
    """Read-only status of the wrapped process group from /proc: count, CPU seconds, states.

    ``waiting`` names who the group is waiting on: its leaf processes (newest first, at most 4)
    with ``pid``, ``comm``, ``state``, ``wchan`` (the kernel function it sleeps in, "" while
    running or unreadable) and ``argv`` (capped). Nothing is signalled. Returns {} where /proc is
    unavailable (non-Linux).
    """
    proc_root = "/proc"
    if pgid is None or not os.path.isdir(proc_root):
        return {}
    tick = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100
    def read(pid, name):
        try:
            with open(f"{proc_root}/{pid}/{name}", "rb") as handle:
                return handle.read(4096).decode("utf-8", "replace")
        except OSError:
            return ""

    count, cpu, states, members = 0, 0.0, {}, {}
    for name in os.listdir(proc_root):
        if not name.isdigit():
            continue
        raw = read(name, "stat")
        fields = raw[raw.rfind(")") + 2:].split()
        if len(fields) < 13 or fields[2] != str(pgid):
            continue
        count += 1
        cpu += (int(fields[11]) + int(fields[12])) / tick
        states[fields[0]] = states.get(fields[0], 0) + 1
        members[int(name)] = (fields[1], fields[0], raw[raw.find("(") + 1:raw.rfind(")")])
    if not count:
        return {}
    parents = {int(ppid) for ppid, _, _ in members.values()}
    leaves = sorted((pid for pid in members if pid not in parents), reverse=True)
    leaves.sort(key=lambda pid: members[pid][1] == "Z")  # the living answer before zombies
    waiting = [{"pid": pid, "comm": members[pid][2], "state": members[pid][1],
                "wchan": read(pid, "wchan").strip().removeprefix("0"),
                "argv": read(pid, "cmdline").replace("\0", " ").strip()[:120]} for pid in leaves[:4]]
    return {"processes": count, "cpu_seconds": round(cpu, 2), "states": states, "waiting": waiting}


def _process_error(errors, phase, operation, error):
    """Keep control failures separate from the wrapped command's exit."""
    if len(errors) < 32:  # repeated external signals must not grow evidence without bound
        errors.append({"phase": phase, "operation": operation,
                       "error": type(error).__name__, "errno": getattr(error, "errno", None)})


def _send_owned_signal(proc, pgid, signum, *, errors, phase):
    """Request a signal only for the child/group created by this wrapper.

    A group failure may be followed by a direct-child request, never a claim
    that all descendants stopped. No probing or signalling arbitrary PIDs.
    """
    if proc.returncode is not None:
        return False
    if pgid is not None:
        try:
            os.killpg(pgid, signum)
            return True
        except ProcessLookupError:
            pass
        except OSError as error:
            _process_error(errors, phase, "killpg", error)
    if proc.poll() is not None:
        return False
    try:
        proc.send_signal(signum)
        return True
    except ProcessLookupError:
        return False
    except OSError as error:
        _process_error(errors, phase, "send_signal", error)
        return False


def _terminate_process_group(pgid, proc, *, grace, errors):
    """Request TERM then KILL, with bounded waits even when signalling fails."""
    last = "SIGTERM" if _send_owned_signal(
        proc, pgid, signal.SIGTERM, errors=errors, phase="timeout") else None
    try:
        proc.wait(timeout=grace)
        return last
    except subprocess.TimeoutExpired:
        if _send_owned_signal(proc, pgid, signal.SIGKILL, errors=errors, phase="timeout"):
            last = "SIGKILL"
        try:
            proc.wait(timeout=grace)
        except (OSError, subprocess.TimeoutExpired) as error:
            _process_error(errors, "timeout", "wait", error)
    except OSError as error:
        _process_error(errors, "timeout", "wait", error)
    return last


def run_wrapped_command(
    argv: Sequence[str],
    *,
    cwd: str | None,
    timeout: float | None,
    env: dict[str, str] | None,
    ring_bytes: int = DEFAULT_RING_BYTES,
    coyote: Any = None,
    forward: bool | str = True,
    limits: dict[str, int] | None = None,
) -> tuple[WatchState, RunOutcome]:
    """Run ``argv`` with tail capture.

    ``coyote`` (optional) needs ``hear(chunk, label)`` and ``chase(state, pgid, stop, timeout)``:
    it hears every output chunk and runs beside the command until it ends.
    An optional ``last_words(state, pgid)`` is called once, just before a timeout's kill.
    ``forward=False`` keeps the output in the tails only (quiet reruns); ``forward="stderr"``
    sends the command's stdout to stderr, leaving stdout to the caller's own document.
    ``limits`` sets soft POSIX resource limits on the child, by ``resource`` name without the
    ``RLIMIT_`` prefix (e.g. ``{"NOFILE": 64, "AS": 2**28}``); never above the hard limit.
    """
    state = WatchState(
        command_argv=list(argv),
        cwd=cwd,
        stdout_tail=RingBuffer(ring_bytes),
        stderr_tail=RingBuffer(ring_bytes),
    )
    if not argv:
        return state, RunOutcome(
            exit_code=EXIT_USAGE,
            effective_exit_code=EXIT_USAGE,
            exception_type="ValueError",
            exception_message="empty command",
        )

    # Retain only names from the exact mapping handed to Popen. No child
    # runtime or subsequent environment mutation is inferred from it.
    launch_environment = dict(os.environ if env is None else env)
    state.launch_environment_names = tuple(sorted(launch_environment))
    popen_kwargs: dict[str, Any] = {
        "cwd": cwd,
        "env": launch_environment,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "bufsize": 0,
    }
    if _USE_PROCESS_GROUP:
        popen_kwargs["start_new_session"] = True
    if limits and _USE_PROCESS_GROUP:
        import resource

        wanted = [(getattr(resource, f"RLIMIT_{name}"), int(value)) for name, value in limits.items()]

        def _apply_limits() -> None:
            for kind, value in wanted:
                hard = resource.getrlimit(kind)[1]
                resource.setrlimit(kind, (value if hard == resource.RLIM_INFINITY else min(value, hard), hard))

        popen_kwargs["preexec_fn"] = _apply_limits

    try:
        proc = subprocess.Popen(list(argv), **popen_kwargs)
    except FileNotFoundError as exc:
        return state, RunOutcome(
            exit_code=127,
            effective_exit_code=127,
            exception_type="FileNotFoundError",
            exception_message=str(exc),
        )
    except PermissionError as exc:
        return state, RunOutcome(
            exit_code=126,
            effective_exit_code=126,
            exception_type="PermissionError",
            exception_message=str(exc),
        )
    except (subprocess.SubprocessError, OSError) as exc:  # e.g. a resource limit the OS refused
        return state, RunOutcome(
            exit_code=126,
            effective_exit_code=126,
            exception_type=type(exc).__name__,
            exception_message=str(exc),
        )

    pgid = proc.pid if _USE_PROCESS_GROUP else None
    forwarded_handlers: dict[int, Any] = {}
    process_errors = []

    def _forward_signal(signum: int, _frame: Any) -> None:
        _send_owned_signal(proc, pgid, signum, errors=process_errors, phase="forward")

    if _USE_PROCESS_GROUP and pgid is not None:
        for sig in (signal.SIGINT, signal.SIGTERM):
            forwarded_handlers[sig] = signal.signal(sig, _forward_signal)

    out_done = threading.Event()
    err_done = threading.Event()
    coyote_hear = getattr(coyote, "hear", None)

    def hear(chunk: bytes, label: str) -> None:
        state.last_output_at = time.monotonic()
        if coyote_hear is not None:
            coyote_hear(chunk, label)

    def forward_out(data: bytes) -> None:
        if forward:
            stream = (sys.stderr if forward == "stderr" else sys.stdout).buffer
            stream.write(data)
            stream.flush()

    def forward_err(data: bytes) -> None:
        if forward:
            sys.stderr.buffer.write(data)
            sys.stderr.buffer.flush()

    threads = [
        threading.Thread(
            target=_stream_reader,
            args=(proc.stdout, "stdout", state.stdout_tail, forward_out, out_done, hear),
            daemon=True,
        ),
        threading.Thread(
            target=_stream_reader,
            args=(proc.stderr, "stderr", state.stderr_tail, forward_err, err_done, hear),
            daemon=True,
        ),
    ]
    for thread in threads:
        thread.start()
    chase_stop = threading.Event()
    if coyote is not None:
        chaser = threading.Thread(target=coyote.chase,
                                  args=(state, pgid if pgid is not None else proc.pid, chase_stop, timeout),
                                  daemon=True)
        chaser.start()
        threads.append(chaser)

    timed_out = False
    termination_signal: str | None = None
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        try:  # 🎤 one fresh look at who the group waits on; it must never delay the kill
            getattr(coyote, "last_words", lambda *_: None)(state, pgid if pgid is not None else proc.pid)
        except Exception:
            pass
        if pgid is not None:
            termination_signal = _terminate_process_group(
                pgid, proc, grace=TERM_GRACE_SECONDS, errors=process_errors
            )
        else:
            try:
                proc.kill()
                termination_signal = "SIGKILL"
            except ProcessLookupError:
                pass
            except OSError as error:
                _process_error(process_errors, "timeout", "kill", error)
            try:
                proc.wait(timeout=TERM_GRACE_SECONDS)
            except (OSError, subprocess.TimeoutExpired) as error:
                _process_error(process_errors, "timeout", "wait", error)
    finally:
        chase_stop.set()
        for sig, handler in forwarded_handlers.items():
            signal.signal(sig, handler)
        out_done.wait(timeout=1)
        err_done.wait(timeout=1)
        for thread in threads:
            thread.join(timeout=2)
        if proc.stdout:
            proc.stdout.close()
        if proc.stderr:
            proc.stderr.close()

    code = proc.returncode
    if timed_out:
        return state, RunOutcome(
            exit_code=code,
            effective_exit_code=TIMEOUT_EXIT,
            timed_out=True,
            termination_signal=termination_signal,
            process_errors=process_errors,
        )
    if code is not None and code < 0:
        sig = signal.Signals(-code).name
        return state, RunOutcome(exit_code=code, effective_exit_code=code, signal_name=sig,
                                 process_errors=process_errors)
    return state, RunOutcome(exit_code=code, effective_exit_code=code, process_errors=process_errors)


def is_stop_signal(
    outcome: RunOutcome,
    *,
    junit_failure: bool,
    stderr_text: str,
    go_on_stderr_traceback: bool,
) -> bool:
    """Early-stop path: wrapped exit 0 and no go triggers (no triage, no report)."""
    if outcome.exception_type or outcome.process_errors:
        return False
    if outcome.timed_out or outcome.signal_name:
        return False
    if outcome.exit_code != 0:
        return False
    if junit_failure:
        return False
    if go_on_stderr_traceback and stderr_has_python_traceback(stderr_text):
        return False
    return True


def is_go_signal(
    outcome: RunOutcome,
    *,
    junit_failure: bool,
    stderr_text: str,
    go_on_stderr_traceback: bool,
) -> bool:
    return not is_stop_signal(
        outcome,
        junit_failure=junit_failure,
        stderr_text=stderr_text,
        go_on_stderr_traceback=go_on_stderr_traceback,
    )


def resolve_sentinel_exit(
    *,
    child_exit: int,
    investigated: bool,
    exit_mode: str,
) -> int:
    if exit_mode == EXIT_MODE_SIGNAL:
        return EXIT_GO if investigated else EXIT_STOP
    return child_exit
