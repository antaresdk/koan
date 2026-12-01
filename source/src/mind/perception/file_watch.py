"""File-watch perception processor (autonomy phase 9).

Polls a configured set of directories on each ``scan_once`` call and emits
``external_signal`` events into the supplied canonical importer whenever a file
appears, disappears or changes mtime since the last scan.

Design notes:
    - No watchdog dependency — single-shot polling keeps the build clean
      and lets the caller pick cadence (typical: every housekeep cycle).
    - Per-scan cap (``max_events_per_scan``) protects ``on_file_change``
      from accidental flood (e.g. a build folder churn).
    - Optional extension allow-list (``allowed_extensions``) — when set,
      only files with matching suffix are tracked. ``None`` = track all.
    - Hidden files (basename starts with ``.``) and ``__pycache__``
      contents are always skipped.
    - Recursive scan with a configurable depth cap (``max_depth``) to keep
      latency bounded even on large trees.

The processor never raises on per-path errors (missing dir, permission
denied) — it logs nothing and continues. The first ``scan_once`` call
populates baseline state and emits zero events (so initial wiring does
not flood the window with one event per existing file).
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Iterable, Optional


_SKIP_BASENAMES = frozenset({"__pycache__", ".git", ".venv", "node_modules", ".idea"})


def _normalise_ext(ext: str) -> str:
    e = ext.lower().strip()
    if not e:
        return ""
    return e if e.startswith(".") else "." + e


@dataclass(slots=True)
class FileSnapshot:
    mtime_ns: int
    size: int


@dataclass(slots=True)
class ScanResult:
    added: int = 0
    modified: int = 0
    removed: int = 0
    skipped_capped: int = 0
    files_seen: int = 0
    is_baseline: bool = False
    emitted_signal_ids: list[str] = field(default_factory=list)


class FileWatchProcessor:
    """Polls watched paths and writes ``external_signal`` events.

    Args:
        on_file_change: Dedicated importer(change, ts=..., device_id=...) returning a durable fact ID.
        watched_paths: Iterable of directory paths to scan.
        allowed_extensions: Optional iterable of file suffixes (with or
            without leading dot, case-insensitive). ``None`` tracks all.
        max_events_per_scan: Hard cap on events emitted per ``scan_once``
            call. Excess changes are counted in ``skipped_capped``.
        max_depth: Max recursion depth (0 = only the directory itself).
        source_device_id: Device id stamped on emitted events.
    """

    def __init__(
        self,
        *,
        on_file_change,
        watched_paths: Iterable[str],
        allowed_extensions: Optional[Iterable[str]] = None,
        max_events_per_scan: int = 200,
        max_depth: int = 6,
        source_device_id: str = "host",
    ):
        self._deliver = on_file_change
        self._paths = [str(p) for p in watched_paths]
        self._allowed_exts: Optional[set[str]] = (
            {_normalise_ext(e) for e in allowed_extensions}
            if allowed_extensions is not None
            else None
        )
        self._cap = int(max_events_per_scan)
        self._max_depth = max(0, int(max_depth))
        self._device = str(source_device_id)
        self._snapshots: dict[str, FileSnapshot] = {}
        self._baseline_done = False

    # ── public ──

    def scan_once(self, *, now_ts):
        from copy import deepcopy
        attributes = ("_snapshots", "_baseline_done", "_state", "_seen", "_scan_count")
        saved = {key: deepcopy(getattr(self, key)) for key in attributes if hasattr(self, key)}
        delivery_ts = getattr(self, "_pending_scan_ts", None)
        if delivery_ts is None:
            delivery_ts = now_ts
        self._pending_scan_ts = delivery_ts
        try:
            result = self._scan_once(now_ts=delivery_ts)
            self._pending_scan_ts = None
            return result
        except Exception:
            for key, value in saved.items():
                setattr(self, key, value)
            raise

    def _scan_once(self, *, now_ts: float) -> ScanResult:
        """Single polling pass. Emits signals for added/modified/removed."""
        result = ScanResult(is_baseline=not self._baseline_done)
        current: dict[str, FileSnapshot] = {}

        for root in self._paths:
            if not os.path.isdir(root):
                continue
            self._scan_dir(root, current, result, depth=0)

        # Diff vs previous snapshots
        prev = self._snapshots
        added: list[tuple[str, FileSnapshot]] = []
        modified: list[tuple[str, FileSnapshot]] = []
        for path, snap in current.items():
            old = prev.get(path)
            if old is None:
                added.append((path, snap))
            elif old.mtime_ns != snap.mtime_ns or old.size != snap.size:
                modified.append((path, snap))

        removed = [p for p in prev if p not in current]

        # Advance each file only after its canonical importer confirms success.

        if not self._baseline_done:
            # First scan: just populate baseline, no events
            self._snapshots = current
            self._baseline_done = True
            return result

        # Emit, respecting per-scan cap
        emitted = 0
        for path, snap in added:
            if emitted >= self._cap:
                result.skipped_capped += 1
                continue
            self._emit("file_added", now_ts, path, snap, result)
            self._snapshots[path] = snap
            result.added += 1
            emitted += 1
        for path, snap in modified:
            if emitted >= self._cap:
                result.skipped_capped += 1
                continue
            self._emit("file_modified", now_ts, path, snap, result)
            self._snapshots[path] = snap
            result.modified += 1
            emitted += 1
        for path in removed:
            if emitted >= self._cap:
                result.skipped_capped += 1
                continue
            self._emit("file_removed", now_ts, path, None, result)
            self._snapshots.pop(path, None)
            result.removed += 1
            emitted += 1

        return result

    # ── internal ──

    def _scan_dir(
        self,
        root: str,
        current: dict[str, FileSnapshot],
        result: ScanResult,
        *,
        depth: int,
    ) -> None:
        try:
            entries = list(os.scandir(root))
        except (PermissionError, OSError):
            return
        for entry in entries:
            name = entry.name
            if name.startswith(".") or name in _SKIP_BASENAMES:
                continue
            try:
                if entry.is_dir(follow_symlinks=False):
                    if depth < self._max_depth:
                        self._scan_dir(entry.path, current, result, depth=depth + 1)
                    continue
                if not entry.is_file(follow_symlinks=False):
                    continue
            except OSError:
                continue
            if self._allowed_exts is not None:
                ext = os.path.splitext(name)[1].lower()
                if ext not in self._allowed_exts:
                    continue
            try:
                st = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            current[entry.path] = FileSnapshot(mtime_ns=st.st_mtime_ns, size=st.st_size)
            result.files_seen += 1

    def _emit(
        self,
        event_type: str,
        now_ts: float,
        path: str,
        snap: Optional[FileSnapshot],
        result: ScanResult,
    ) -> None:
        payload: dict[str, object] = {
            "event_type": event_type,
            "path": path,
            "ext": os.path.splitext(path)[1].lower(),
        }
        if snap is not None:
            payload["size"] = int(snap.size)
            payload["mtime_ns"] = int(snap.mtime_ns)
        delivery_id = self._deliver(payload, ts=float(now_ts), device_id=self._device)
        if not delivery_id:
            raise RuntimeError("file change canonical import failed")
        result.emitted_signal_ids.append(str(delivery_id))


__all__ = ["FileSnapshot", "FileWatchProcessor", "ScanResult"]
