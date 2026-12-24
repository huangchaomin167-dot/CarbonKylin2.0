"""Atomic checkpoints, with a process lock preventing concurrent controllers."""

from contextlib import contextmanager
import fcntl
import json
from pathlib import Path
import sqlite3
import threading


class StateStore:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # LangChain runs tools on worker threads. Serialize this connection
        # explicitly rather than relying on its creator-thread restriction.
        self._mutex = threading.RLock()
        self.connection = sqlite3.connect(self.path, check_same_thread=False)
        self.connection.execute("CREATE TABLE IF NOT EXISTS state (id INTEGER PRIMARY KEY CHECK(id=1), payload TEXT NOT NULL)")
        self.connection.execute("CREATE TABLE IF NOT EXISTS events (seq INTEGER PRIMARY KEY, event TEXT NOT NULL, payload TEXT NOT NULL)")
        self.connection.commit()

    @contextmanager
    def locked(self):
        if not self._mutex.acquire(blocking=False):
            raise RuntimeError("Another controller thread is using this run")
        try:
            with self.path.with_suffix(".lock").open("a") as handle:
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError as exc:
                    raise RuntimeError("Another controller is using this run") from exc
                try:
                    yield
                finally:
                    fcntl.flock(handle, fcntl.LOCK_UN)
        finally:
            self._mutex.release()

    def load(self) -> dict | None:
        with self._mutex:
            row = self.connection.execute("SELECT payload FROM state WHERE id=1").fetchone()
            return json.loads(row[0]) if row else None

    def save(self, state: dict, event: str):
        payload = json.dumps(state, ensure_ascii=False, allow_nan=False, sort_keys=True)
        with self._mutex, self.connection:
            self.connection.execute("INSERT INTO state VALUES(1, ?) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload", (payload,))
            self.connection.execute("INSERT INTO events(event, payload) VALUES(?, ?)", (event, payload))

    def close(self):
        with self._mutex:
            self.connection.close()
