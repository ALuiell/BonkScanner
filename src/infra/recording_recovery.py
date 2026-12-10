"""Independent durable recording journal.

The primary writer and this bounded daemon lane do not wait on each other.
Only a confirmed durable primary finalization permits automatic journal removal.
Orphaned journals are recovered as separate partial recordings, never by
overwriting the primary recording.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
from queue import Empty, Full, Queue
import re
import threading
from uuid import uuid4


_SESSION = re.compile(r"[0-9a-f]{32}\Z")
_MAX_QUEUE = 128


def session_id(value):
    return value if isinstance(value, str) and _SESSION.fullmatch(value) else None


def recovery_profile_key(primary):
    # Preserve the legacy path-derived directory on first upgrade, then
    # persist this identity with the profile before any new recording.
    normalized = os.path.normcase(os.path.normpath(os.path.abspath(primary)))
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:24]


def recovery_directory(primary, configured=None, *, profile_key=None):
    from infra.data_storage import recommended_data_directory

    primary = Path(primary).absolute()
    key = profile_key if profile_key is not None else recovery_profile_key(primary)
    if not isinstance(key, str) or re.fullmatch(r"[0-9a-f]{24}", key) is None:
        raise ValueError("Invalid recording recovery profile identity.")
    if configured:
        base = Path(configured).expanduser()
        if not base.is_absolute() or base == base.parent:
            raise ValueError("Choose an absolute recovery directory, not a drive root.")
    else:
        base = recommended_data_directory().parent / "BonkScannerRecovery"
    root = base / key
    if root == primary or primary in root.parents or root in primary.parents:
        raise ValueError("Recovery storage must be outside the primary recordings directory.")
    return root


def _require_writable(primary, root):
    from infra.data_storage import (acquire_profile_recovery_lock,
                                     require_recording_recovery_write, _storage_path)
    acquire_profile_recovery_lock(primary, root)
    require_recording_recovery_write(primary, root)
    _storage_path(root.absolute())
    root.mkdir(parents=True, exist_ok=True)


def _report(event, **fields):
    from infra.crash_journal import log_runtime_event
    log_runtime_event(event, **fields)


class RecordingJournal:
    def __init__(self, store, token, metadata, encode):
        self.store = store
        self.token = token
        self.path = store.root / (token + ".pending")
        self._encode = encode
        self._queue = Queue(maxsize=_MAX_QUEUE)
        self._lock = threading.Lock()
        self._finished = threading.Event()
        self._success = False
        self.error = None
        self.accepted = 1
        self.durable = 0
        self._queue.put_nowait(lambda: metadata)
        self.thread = threading.Thread(target=self._write, name="vod-recovery-journal", daemon=True)

    def start(self):
        self.thread.start()

    def offer(self, make_record):
        with self._lock:
            if self.error is not None or self._finished.is_set():
                return False
            try:
                self._queue.put_nowait(make_record)
            except Full:
                self.error = "Recovery journal queue is full."
                return False
            self.accepted += 1
            return True

    def finish(self, primary_durable):
        with self._lock:
            if not self._finished.is_set():
                self._success = bool(primary_durable)
                self._finished.set()

    def _write(self):
        try:
            _require_writable(self.store.primary, self.store.root)
            with self.path.open("xb") as stream:
                while True:
                    try:
                        make_record = self._queue.get(timeout=.05)
                    except Empty:
                        # The timeout may have raced with offer() followed by
                        # finish(). Close admission and observe an empty queue
                        # under the same lock as those two operations.
                        with self._lock:
                            drained = self._finished.is_set() and self._queue.empty()
                        if drained:
                            break
                        continue
                    payload = (self._encode(make_record()) + "\n").encode("utf-8")
                    stream.write(payload)
                    stream.flush()
                    os.fsync(stream.fileno())
                    with self._lock:
                        self.durable += 1
            if self._success:
                # The primary file was flushed, fsynced and closed, or the
                # user-requested short-recording discard succeeded.
                self.path.unlink(missing_ok=True)
        except Exception as exc:
            with self._lock:
                self.error = f"{type(exc).__name__}: {exc}"
            _report("recording.journal_error", error=type(exc).__name__)
        finally:
            # A failed journal may retain only a valid prefix. Release all
            # queued closures; the primary writer/feed still owns its data.
            while True:
                try:
                    self._queue.get_nowait()
                except Empty:
                    break

    def wait(self, seconds):
        self.thread.join(timeout=max(0.0, float(seconds)))
        return not self.thread.is_alive()


class RecordingRecoveryStore:
    """At most one independent journal writer per profile.

    A blocked recovery disk cannot create a growing collection of threads.
    The primary can still record, but the caller reports degraded redundancy.
    """
    def __init__(self, primary, root):
        self.primary = Path(primary).absolute()
        self.root = Path(root).absolute()
        self._lock = threading.RLock()
        self._journal = None
        self._recovery_lock = threading.Lock()
        self._duplicate_proofs = {}
        self._recovery_duplicate_proofs = {}

    def begin(self, token, metadata, encode):
        if session_id(token) is None:
            raise ValueError("Invalid journal session.")
        with self._lock:
            previous = self._journal
            if previous is not None and (previous.thread.is_alive() or not previous._finished.is_set()):
                raise OSError("Previous recovery writer is still active.")
            journal = RecordingJournal(self, token, metadata, encode)
            self._journal = journal
            try:
                journal.start()
            except Exception:
                self._journal = None
                raise
            return journal

    def pending_exists(self):
        # Only a background library task may probe the recovery volume.
        with self._lock:
            active = (self._journal.token if self._journal is not None
                      and self._journal.thread.is_alive()
                      and not self._journal._finished.is_set() else None)
        return any(path.stem != active for path in self.root.glob("*.pending"))

    def save_failed(self, vod):
        from infra.vod_storage import save_recovery_copy
        # Backup-only. The library owns a separate bounded primary fallback
        # lane; it must not block this destination's future retries.
        _require_writable(self.primary, self.root)
        return save_recovery_copy(vod, destination=self.root)

    def save_shutdown_checkpoint(self, vod):
        from infra.vod_storage import save_recovery_copy
        _require_writable(self.primary, self.root)
        return save_recovery_copy(vod, destination=self.root, shutdown_checkpoint=True)

    def recover_pending(self):
        """Recover orphaned complete lines without touching the active writer."""
        from infra.vod_storage import load_vod, _dumps_record, _loads_record

        _require_writable(self.primary, self.root)
        recovered = []
        with self._recovery_lock:
            for path in sorted(self.root.glob("*.pending")):
                token = session_id(path.stem)
                if token is None:
                    continue
                # Recheck ownership per file, not once before enumeration:
                # a newly started recording may appear during the scan.
                with self._lock:
                    active = (self._journal is not None
                              and self._journal.token == token
                              and (self._journal.thread.is_alive() or not self._journal._finished.is_set()))
                    primary_durable = (self._journal is not None and self._journal.token == token
                                       and self._journal._finished.is_set() and self._journal._success)
                if active:
                    continue
                if primary_durable:
                    try:
                        path.unlink(missing_ok=True)
                    except OSError as exc:
                        _report("recording.journal_cleanup_failed", error=type(exc).__name__)
                    continue
                try:
                    result = self._recover_one(path, token, load_vod, _dumps_record, _loads_record)
                    if result is not None:
                        recovered.append(result)
                except (OSError, ValueError) as exc:
                    _report("recording.journal_recovery_failed", error=type(exc).__name__)
        return tuple(recovered)

    @staticmethod
    def _covered_by_memory(prefix, candidate, token, load, decode):
        try:
            if load(candidate).metadata.recovery_id != token:
                return False
            with prefix.open("rb") as stream:
                original_header = decode(stream.readline())
            with candidate.open("rb") as stream:
                recovered_header = decode(stream.readline())
            identity_fields = ("type", "version", "created_at", "snapshot_interval_seconds",
                               "run_seed", "character_id", "character_name", "recovery_id")
            if any(original_header.get(key) != recovered_header.get(key) for key in identity_fields):
                return False
            # The full recovery serializer groups snapshots and effects;
            # compare each ordered stream without dropping any fields.
            def records(path, kind):
                with path.open("rb") as stream:
                    for line in stream:
                        row = decode(line)
                        if row.get("type") == kind:
                            yield row
            for kind in ("snapshot", "powerup_sample"):
                with_prefix = records(prefix, kind)
                candidate_rows = records(candidate, kind)
                try:
                    if any(next(candidate_rows, None) != row for row in with_prefix):
                        return False
                finally:
                    with_prefix.close()
                    candidate_rows.close()
            return True
        except (OSError, ValueError):
            return False

    def confirmed_duplicates(self, originals, recovered):
        """Return display-only duplicate proofs on the primary index lane.

        No recovery file is removed. An unavailable, incomplete, changing or
        nonmatching primary cannot hide the independently saved recovery.
        """
        from infra.vod_storage import load_vod, _loads_record
        by_id = {}
        for entry in originals:
            if entry.recovery_id is not None and not entry.recovered_partial:
                by_id.setdefault(entry.recovery_id, []).append(entry)
        duplicates = {}
        next_cache = {}
        for copy in recovered:
            if copy.recovery_id is None:
                continue
            for primary in by_id.get(copy.recovery_id, ()):
                try:
                    signatures = self._file_signature(primary.path), self._file_signature(copy.path)
                except OSError:
                    continue
                key = (primary.path, copy.path, copy.recovery_id, signatures)
                confirmed = self._duplicate_proofs.get(key)
                if confirmed is None:
                    confirmed = self._finalized_primary_covers(
                        copy.path, primary.path, copy.recovery_id, load_vod, _loads_record)
                    try:
                        confirmed = confirmed and signatures == (
                            self._file_signature(primary.path), self._file_signature(copy.path))
                    except OSError:
                        confirmed = False
                # Only cache positive proof, scoped to currently enumerated
                # pairs and both file signatures; no full scan per repaint.
                if confirmed:
                    next_cache[key] = True
                    duplicates[copy.path] = primary.path
                    break
        self._duplicate_proofs = next_cache
        return duplicates

    def confirmed_recovery_duplicates(self, recovered, *, lane="backup"):
        """Select maximal, verified histories without deleting any copies.

        Each independently owned scan lane has its own bounded positive-proof
        cache. Only the backup lane reads backup files when the primary is
        unavailable. Identity and ordered snapshot/effect prefixes must agree;
        divergent histories with the same session identifier remain visible.
        """
        from infra.vod_storage import load_vod, _loads_record

        previous_extents, previous_pairs = self._recovery_duplicate_proofs.get(lane, ({}, {}))
        extents, pairs = {}, {}
        groups = {}
        for entry in recovered:
            token = session_id(entry.recovery_id)
            if token is not None and entry.recovered_partial:
                groups.setdefault(token, {})[entry.path] = entry

        duplicates = {}
        for token, group in groups.items():
            if len(group) < 2:
                continue
            valid = []
            for path in group:
                try:
                    signature = self._file_signature(path)
                except OSError:
                    continue
                key = (path, token, signature)
                counts = previous_extents.get(key)
                if counts is None:
                    counts = self._recovery_extent(path, token, load_vod, _loads_record, signature)
                if counts is not None:
                    extents[key] = counts
                    valid.append((path, signature, counts))

            # A strict deterministic order prevents cycles even for identical
            # histories. A greater total is only a candidate, never proof.
            valid.sort(key=lambda value: (-sum(value[2]), -value[2][0],
                                          -value[2][1], os.path.normcase(str(value[0])),
                                          str(value[0])))
            representatives = []
            for path, signature, counts in valid:
                for target, target_signature, target_counts in representatives:
                    if any(a > b for a, b in zip(counts, target_counts)):
                        continue
                    key = (path, target, token, signature, target_signature)
                    try:
                        covered = previous_pairs.get(key) or self._covered_by_memory(
                            path, target, token, load_vod, _loads_record)
                        covered = covered and signature == self._file_signature(path) and (
                            target_signature == self._file_signature(target))
                    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError):
                        covered = False
                    if covered:
                        pairs[key] = True
                        duplicates[path] = target
                        break
                else:
                    representatives.append((path, signature, counts))

        self._recovery_duplicate_proofs[lane] = (extents, pairs)
        return duplicates

    @classmethod
    def _recovery_extent(cls, path, token, load, decode, signature):
        """Validate both streams, rejecting trailing/torn/unknown records."""
        try:
            counts = {"snapshot": 0, "powerup_sample": 0}
            first = True
            with path.open("rb") as stream:
                for line in stream:
                    if not line.endswith(b"\n"):
                        return None
                    row = decode(line)
                    if not isinstance(row, dict):
                        return None
                    if first:
                        if row.get("type") != "metadata" or row.get("recovery_id") != token:
                            return None
                        first = False
                    else:
                        kind = row.get("type")
                        if kind not in counts:
                            return None
                        counts[kind] += 1
            if first:
                return None
            vod = load(path)
            history = vod.powerup_history
            if (vod.metadata.recovery_id != token or history is None or history.finalized
                    or len(vod.snapshots) != counts["snapshot"]
                    or len(history.observations) != counts["powerup_sample"]
                    or cls._file_signature(path) != signature):
                return None
            return counts["snapshot"], counts["powerup_sample"]
        except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError):
            return None

    @staticmethod
    def _file_signature(path):
        value = path.stat()
        return value.st_size, value.st_mtime_ns, value.st_ctime_ns, value.st_ino

    @classmethod
    def _finalized_primary_covers(cls, recovery, primary, token, load, decode):
        try:
            before = cls._file_signature(primary), cls._file_signature(recovery)
            # Do not suppress malformed or unexpected recovery data either.
            with recovery.open("rb") as stream:
                first = True
                for line in stream:
                    if not line.endswith(b"\n"):
                        return False
                    record = decode(line)
                    if first:
                        if record.get("type") != "metadata" or record.get("recovery_id") != token:
                            return False
                        first = False
                    elif record.get("type") not in {"snapshot", "powerup_sample"}:
                        return False
                if first:
                    return False
            partial = load(recovery)
            if (partial.metadata.recovery_id != token or partial.powerup_history is None
                    or partial.powerup_history.finalized):
                return False
            # A summary fast path is insufficient: require a complete
            # chronological record stream and a matching actual count.
            with primary.open("rb") as stream:
                last = None
                snapshots = 0
                for line in stream:
                    if not line.endswith(b"\n") or last == "summary":
                        return False
                    row = decode(line)
                    kind = row.get("type")
                    if last is None:
                        if kind != "metadata" or row.get("recovery_id") != token:
                            return False
                    elif kind not in {"snapshot", "powerup_sample", "summary"}:
                        return False
                    if kind == "snapshot":
                        snapshots += 1
                    last = kind
                if (last != "summary" or type(row.get("snapshot_count")) is not int
                        or row["snapshot_count"] != snapshots):
                    return False
            full = load(primary)
            if (full.metadata.recovery_id != token or full.powerup_history is None
                    or not full.powerup_history.finalized or len(full.snapshots) != snapshots):
                return False
            covered = cls._covered_by_memory(recovery, primary, token, load, decode)
            return covered and before == (cls._file_signature(primary), cls._file_signature(recovery))
        except (OSError, ValueError, TypeError, KeyError):
            return False

    @staticmethod
    def _same_legacy_recovery(expected, existing, decode):
        # A previous build may have published the identical recovery before
        # we added its explicit protection marker. Compare the complete body,
        # and tolerate only that one header-field difference.
        try:
            with expected.open("rb") as left, existing.open("rb") as right:
                left_header, right_header = left.readline(), right.readline()
                if not left_header.endswith(b"\n") or not right_header.endswith(b"\n"):
                    return False
                lhs, rhs = decode(left_header), decode(right_header)
                if "recovered_partial" not in rhs:
                    rhs["recovered_partial"] = True
                if lhs != rhs:
                    return False
                while True:
                    a, b = left.readline(), right.readline()
                    if not a and not b:
                        return True
                    if not a.endswith(b"\n") or not b.endswith(b"\n"):
                        return False
                    if a.removesuffix(b"\n").removesuffix(b"\r") != b.removesuffix(b"\n").removesuffix(b"\r"):
                        return False
        except (OSError, ValueError):
            return False

    def _recover_one(self, path, token, load, encode, decode):
        target = self.root / f"recovered-{token}-journal.jsonl"
        temporary = self.root / f".recover-{token}-{uuid4().hex}.tmp"
        # A prior promotion may have finished before removing the journal.
        # Never replace an existing output; verify its bytes against the
        # expected normalized recovery copy instead.
        digest = hashlib.sha256()
        records = 0
        try:
            with path.open("rb") as source, temporary.open("xb") as output:
                for line in source:
                    if not line.endswith(b"\n"):
                        break  # even valid JSON without a newline is unacknowledged
                    record = decode(line)
                    if records == 0:
                        if (record.get("type") != "metadata"
                                or record.get("recovery_id") != token):
                            raise ValueError("Journal identity mismatch.")
                        record = dict(record)
                        record["name"] = "Recovered partial: " + str(record.get("name", "Run"))
                        record["recovered_partial"] = True
                    elif record.get("type") == "summary":
                        # The mirror alone cannot claim the primary finalized.
                        continue
                    elif record.get("type") not in ("snapshot", "powerup_sample"):
                        raise ValueError("Unexpected journal record.")
                    payload = (encode(record) + "\n").encode("utf-8")
                    output.write(payload)
                    digest.update(payload)
                    records += 1
                output.flush()
                os.fsync(output.fileno())
            if records == 0:
                # A crash before the metadata write has no recoverable data.
                # Retain the original for explicit diagnostics.
                return None
            load(temporary)  # strict semantic VOD parsing before publication
            actual = hashlib.sha256()
            with temporary.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    actual.update(chunk)
            if actual.digest() != digest.digest():
                raise OSError("Recovery copy verification failed.")
            # A graceful failure may have saved the complete in-memory
            # recording first. Retire the pending journal only if every
            # surviving record is covered exactly by that verified copy.
            memory_copy = self.root / f"recovered-{token}-memory.jsonl"
            if memory_copy.exists() and self._covered_by_memory(
                    temporary, memory_copy, token, load, decode):
                path.unlink()
                return memory_copy
            if target.exists():
                existing = hashlib.sha256()
                with target.open("rb") as stream:
                    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                        existing.update(chunk)
                if (existing.digest() != digest.digest()
                        and not self._same_legacy_recovery(temporary, target, decode)):
                    raise OSError("Existing recovery copy differs; journal retained.")
            else:
                os.link(temporary, target)
            path.unlink()
            return target
        finally:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
