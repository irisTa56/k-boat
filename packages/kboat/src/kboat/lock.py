"""The vault lock — one mutating run at a time.

The vault is one shared database with several writers, all on one Mac: the daily
K-Boat routine, a feed-filter or forum run, and a human running a `kboat-*`
command or editing in Obsidian. Atomic writes (`kboat.io_utils`) make each file
land whole; they do not stop two runs from interleaving, where one reads a note,
the other rewrites it, and the first writes its own version back over the
rewrite. `vault_lock` closes that window between the runs that take it. The human
in Obsidian is outside it — Obsidian holds no lock — which
`kboat-vault-conventions` records along with the rest of what is outside.

The lock file also holds a record of its holder, rewritten on each acquisition, so
a refusal can name who has the vault: advisory locking does not prevent reading,
so a waiter reads it while the holder works. It is a diagnostic and nothing more
— no decision here is made from it.

**The kernel releases the lock, which is why there is no stale state to recover.**
An `flock` belongs to the open file description, so it goes when the fd closes,
including on a `SIGKILL`, an OOM kill, or a panic. A crashed run therefore leaves
no lock behind, and this module needs no stale window, no age heuristic, no
liveness check on a recorded pid, and no takeover — the failure all of that would
exist to recover from cannot happen.

**The premise that buys it: all contention is same-host, on a local lock directory**,
which `kboat-vault-conventions` states as the design's one invalidating assumption.
`fcntl` is POSIX-only, which this package already is.

**The lock lives outside the vault**, in `lock_dir()`, because the vault is synced and
the lock has nothing to gain from syncing. The file provider behind an iCloud vault is
the one thing on this host that could replace the lock's inode without any writer
asking it to. What was measured there, for the record: a lock file at the vault root
kept one inode (173841373) from 2026-07-27 to 2026-09-22, across about two months of
daily runs; whether an eviction would have replaced it was never measured, and with the
lock out of the synced tree it no longer bears on the design.

**The file is never deleted, and that is load-bearing.** An `flock` excludes only
writers holding the *same inode*, so two things protect that inode. The file is
opened `O_NOFOLLOW`, since a symlink at the name would put the lock on a file
somewhere else. And once created it stays: no writer unlinks it, and there is
nothing to clean up, because a crashed run leaves no lock to clear.

Anything that replaces that inode mid-run therefore gives two holders, since the next
writer locks the new one. A human deleting the file is the case to guard against, and
nothing here or in the docs asks anyone to — the difference from a design with a stale
window to clear by hand. A release whose file was deleted under it still exits cleanly;
the lock lives on the descriptor, not the name.

Its fd is close-on-exec, which Python has set by default since PEP 446. That matters
here rather than being incidental: `kboat-repos refresh` runs `gh` under the hold, and
an fd the child kept would hold the lock past the parent's release for as long as that
child lived. It is `exec` this covers — a `fork`ed child that never execs keeps the
open file description, and so the lock; nothing here forks.

**One policy**, which `kboat-vault-conventions` argues for with its one exception. What it
constrains here is that the wait covers a hold measured in note writes and not the
long ones, so `wait_s` is a bound and never a guarantee of acquiring.

**Acquire at the edge, never inside a writer.** The lock is not re-entrant — an
`flock` is per open file description, so a second acquisition from inside the
first opens a second description and waits out its own hold. `upsert` and
`atomic_write_text` therefore stay lock-free, and a CLI takes the lock once around
the whole run.
"""

import fcntl
import hashlib
import json
import os
import time
from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

# Overrides where the lock files live, for a test or a machine whose home is not local.
LOCK_DIR_ENV = "KBOAT_LOCK_DIR"
# How long an acquisition waits before refusing. Long enough to cover overlapping a
# note write, short enough that a person does not notice having waited.
DEFAULT_WAIT_S = 5.0
# How often a waiter re-tries the `flock`. Private: no caller has a reason to
# choose it, and a knob nothing turns is one more thing to keep true.
_POLL_INTERVAL_S = 0.1


# What every `VaultLockedError` says first, for the same reader as `UNAVAILABLE`.
HELD = "vault is locked by"
# What every `VaultLockUnavailableError` says first, by which a report that holds only its
# text can be told from one of another failed write.
UNAVAILABLE = "cannot take the vault lock"


class VaultLockedError(Exception):
    """Another process holds the vault lock, and the wait for it expired.

    `holder` is a JSON-safe record of who holds it, for a CLI to print as the
    `{status: "locked", holder}` refusal.
    """

    def __init__(self, holder: dict[str, object]) -> None:
        pid = holder.get("pid")
        started = holder.get("started")
        who = f"pid {pid}" if pid is not None else "an unidentified process"
        since = f" since {started}" if started else ""
        super().__init__(f"{HELD} {who}{since}: {holder.get('path')}")
        self.holder = holder


class VaultLockUnavailableError(OSError):
    """The lock could not be operated at all, so nothing about the vault is known.

    Distinct from `VaultLockedError`, which says another run holds the vault and this
    one should come back later. This one says the mechanism itself did not work — a
    vault root that is not there, a lock directory that cannot be created or used, a
    filesystem that will not take an `flock` — and no waiting fixes it.

    An `OSError` subclass, so a caller that already reports "the write failed" for an
    `OSError` keeps working; a caller that wants to tell the two apart, as the K-Boat
    CLIs do, catches this before the operations that raise ordinary `OSError`s of
    their own.
    """


def lock_dir() -> Path:
    """The directory holding every vault's lock file: `$KBOAT_LOCK_DIR`, else `~/.k-boat/locks`.

    Not a cache directory (`~/Library/Caches`, `$XDG_CACHE_HOME`), which the OS or a
    cleanup tool may empty: a lock file deleted between two runs is harmless, but one
    deleted during a run gives the next writer a new inode and so a second hold.
    """
    override = os.environ.get(LOCK_DIR_ENV)
    return Path(override).expanduser() if override else Path.home() / ".k-boat" / "locks"


def _real_path(vault: Path) -> bytes:
    """The vault directory's path as the filesystem itself spells it.

    `realpath` settles symlinks, `..` and a trailing slash, but keeps the letter case
    and Unicode form it was handed, and on macOS the default APFS volume ignores both
    when it looks a path up — so `~/Vault` and `~/vault`, or a name pasted from Finder
    in the other normalization form, would name one vault and hash apart.
    `F_GETPATH` asks the open directory for the path it is stored under instead. Where
    there is no `F_GETPATH`, as on Linux, paths are compared byte for byte by the
    filesystem too, so `realpath` is already the whole answer.
    """
    real = os.path.realpath(vault, strict=True)
    fd = os.open(real, os.O_RDONLY | os.O_DIRECTORY)
    try:
        get_path = getattr(fcntl, "F_GETPATH", None)
        if get_path is None:
            return os.fsencode(real)
        # The buffer is `MAXPATHLEN` long, which the call requires.
        return fcntl.fcntl(fd, get_path, bytes(1024)).rstrip(b"\0")
    finally:
        os.close(fd)


def lock_file(vault: Path) -> Path:
    """The lock file for `vault`, named by a hash of its resolved real path.

    Resolved, so every spelling of the vault — through a symlink, with a trailing slash,
    in another case — reaches the lock every other one does: exclusion only holds
    between writers that agree on the file. Hashed, so the name has one length and one
    alphabet whatever the path, and two vaults never share one. Raises `OSError` when
    `vault` is not an existing directory, since a vault that is not there has no lock to
    name.
    """
    return lock_dir() / f"{hashlib.sha256(_real_path(vault)).hexdigest()}.lock"


def _read_holder(fd: int, lock_path: Path) -> dict[str, object]:
    """Who holds the lock, as much of it as is readable.

    Every key is always present and every value may be `null`, so the `holder` a CLI
    prints has one shape whatever it could read: the file can hold whatever a crash
    truncated, and it can be unreadable, and a refusal still has to say what it can
    rather than fail while assembling its own diagnostics.

    One inaccuracy is accepted, since the record decides nothing: the file outlives
    every hold, so a read landing in the microseconds between a new holder taking the
    lock and rewriting the record returns the *previous* holder's record, naming a
    process that has already finished.

    Read through `fd` rather than by name, since the caller already holds one on the
    inode the lock arbitrates. That is the inode whose record is wanted, it still reads
    after the file is unlinked under the run, and it cannot be redirected — re-opening
    the name would drop the `O_NOFOLLOW` the lock itself was opened with, so a symlink
    planted in between would put another file's contents on stdout as the holder.
    `lock_path` is only for the record's `path` field.
    """
    record: dict[str, object] = {"pid": None, "started": None, "path": str(lock_path)}
    try:
        # Bounded: a record is well under this, and a lock file that somehow is not is
        # not one to pull into memory whole.
        loaded = json.loads(os.pread(fd, 4096, 0).decode("utf-8"))
    except OSError, UnicodeDecodeError, ValueError:
        return record
    if isinstance(loaded, dict):
        pid = loaded.get("pid")
        started = loaded.get("started")
        record["pid"] = pid if isinstance(pid, int) else None
        record["started"] = started if isinstance(started, str) else None
    return record


def _wait_for_lock(fd: int, lock_path: Path, *, wait_s: float) -> None:
    """Take the `flock`, or raise `VaultLockedError` once the wait has passed.

    Polled with `LOCK_NB` rather than blocking on `LOCK_EX`, because a blocking
    `flock` can only be bounded with a signal, and a library has no business
    installing one in its caller's process.
    """
    deadline = time.monotonic() + wait_s
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            # Held by someone else. Anything other than "would block" is the mechanism
            # failing rather than contention, and is left for the caller to rename.
            pass
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise VaultLockedError(_read_holder(fd, lock_path))
        time.sleep(min(_POLL_INTERVAL_S, remaining))


def _write_record(fd: int) -> None:
    """Replace the lock file's contents with our `{pid, started}` record.

    Truncated first so the previous holder's record cannot be left trailing behind a
    shorter one — the file outlives every hold, so there is always a previous record to
    displace. A reader can still catch the old one whole in the window before this
    runs; `_read_holder` accepts that.

    Written at offset zero without seeking, because nothing here ever moves the fd's
    offset: it is freshly opened, `ftruncate` does not move it, and `_read_holder`
    reads with `pread`.

    Not `fsync`ed: the only reader is another live process on this host, which sees the
    write through the page cache, and nothing reads this record after a crash — a crash
    releases the lock rather than leaving one to explain.
    """
    os.ftruncate(fd, 0)
    payload = json.dumps({"pid": os.getpid(), "started": datetime.now(UTC).isoformat()}) + "\n"
    os.write(fd, payload.encode("utf-8"))


def _unavailable(path: Path, exc: OSError) -> VaultLockUnavailableError:
    """Rename an `OSError` from the lock itself, so a caller can tell it apart.

    A CLI that also shells out to `gh` would otherwise report a missing binary as a
    vault problem, and one whose whole output is a JSON report would answer a missing
    vault root with a traceback and an empty stdout. `path` is the lock file where it
    could be named, and the vault where the vault itself was the failure.
    """
    return VaultLockUnavailableError(exc.errno, f"{UNAVAILABLE}: {exc}", str(path))


@contextmanager
def vault_lock(vault: Path, *, wait_s: float | None = None) -> Generator[Path]:
    """Hold the vault lock for the duration of the block, and release it on the way out.

    Raises `VaultLockedError` when another process holds it and `wait_s` (default:
    `DEFAULT_WAIT_S`) passes without it coming free, and `VaultLockUnavailableError`
    when the lock cannot be operated at all.

    The release runs on every exit path, an exception included: closing the fd is what
    releases, so even a path that never reaches this `finally` — the process dying —
    frees it.
    `wait_s` is resolved here rather than in the signature so the shipped default is one
    value, and one a test can stand in for. It stays a parameter where `poll_interval_s`
    did not, because a timeout is the thing a caller of a blocking acquire legitimately
    varies — no CLI exposes one today, which is what makes the policy single, but the
    knob is the library's to offer rather than an internal detail.

    `vault` must already exist. Provisioning it is not the lock's business, and a
    mis-typed `--vault` or a misresolved `$OBSIDIAN_VAULT_PATH` should fail here rather
    than grow a second, empty vault — as a `VaultLockUnavailableError`, since a vault
    that is not there is a vault whose lock cannot be taken.
    """
    try:
        lock_path = lock_file(vault)
    except OSError as exc:
        raise _unavailable(vault, exc) from exc
    try:
        # The lock directory is created owner-only; its parents get the umask's default,
        # and an existing directory keeps its mode, since whoever made it chose that.
        os.makedirs(lock_path.parent, mode=0o700, exist_ok=True)
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    except OSError as exc:
        raise _unavailable(lock_path, exc) from exc
    try:
        try:
            _wait_for_lock(fd, lock_path, wait_s=DEFAULT_WAIT_S if wait_s is None else wait_s)
            _write_record(fd)
        except OSError as exc:
            # `VaultLockedError` is deliberately not an `OSError`, so a refusal passes
            # through untouched here and only a broken mechanism is renamed.
            raise _unavailable(lock_path, exc) from exc
        yield lock_path
    finally:
        # The release: closing the last descriptor on the open file description drops
        # its `flock`. No explicit `LOCK_UN` — it would be the same syscall's effect a
        # line earlier, and one whose failure there would be nothing to act on.
        os.close(fd)
