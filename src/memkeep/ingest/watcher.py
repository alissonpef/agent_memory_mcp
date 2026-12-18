"""File-system watcher (watchdog) with debounce. Events only say "look at these paths again";
the scanner decides what changed, so a lost or duplicated event is harmless and the daemon's
periodic poll covers watchers that miss events (network drives, OneDrive placeholders)."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Iterable
from pathlib import Path

from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer

log = logging.getLogger(__name__)

SUFFIXES = (".jsonl", ".json")


class _Handler(FileSystemEventHandler):
    def __init__(self, sink: Callable[[str], None]) -> None:
        self.sink = sink

    def on_any_event(self, event: FileSystemEvent) -> None:
        if event.is_directory:
            return
        for raw in (event.src_path, getattr(event, "dest_path", "")):
            path = raw.decode() if isinstance(raw, bytes) else str(raw)
            if path and (path.endswith(SUFFIXES) or ".jsonl.superseded-" in path):
                self.sink(path)


class Watcher:
    def __init__(
        self,
        dirs: Iterable[Path],
        on_change: Callable[[set[str]], None],
        *,
        debounce_s: float = 2.0,
    ) -> None:
        self.dirs = [d for d in dirs if d.is_dir()]
        self.on_change = on_change
        self.debounce_s = debounce_s
        self._pending: set[str] = set()
        self._last_event = 0.0
        self._cv = threading.Condition()
        self._stop = False
        self._observer: Observer | None = None  # type: ignore[valid-type]
        self._thread: threading.Thread | None = None

    def _sink(self, path: str) -> None:
        with self._cv:
            self._pending.add(path)
            self._last_event = time.monotonic()
            self._cv.notify()

    def start(self) -> None:
        observer = Observer()
        handler = _Handler(self._sink)
        for d in self.dirs:
            observer.schedule(handler, str(d), recursive=True)
        observer.daemon = True
        observer.start()
        self._observer = observer
        self._thread = threading.Thread(target=self._loop, name="memkeep-watcher", daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        while True:
            with self._cv:
                while not self._pending and not self._stop:
                    self._cv.wait()
                if self._stop:
                    return
                wait = self._last_event + self.debounce_s - time.monotonic()
                if wait > 0:
                    self._cv.wait(wait)
                    continue
                batch, self._pending = self._pending, set()
            try:
                self.on_change(batch)
            except Exception as exc:  # noqa: BLE001  # keep watching whatever happens downstream
                log.warning("watcher callback failed: %s", type(exc).__name__)

    def stop(self) -> None:
        with self._cv:
            self._stop = True
            self._cv.notify_all()
        if self._observer is not None:
            self._observer.stop()
            self._observer.join(timeout=5)
        if self._thread is not None:
            self._thread.join(timeout=5)
