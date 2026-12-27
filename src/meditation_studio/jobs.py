"""Background jobs with status persisted as ``<root>/<id>.json``."""

from __future__ import annotations

import json
import logging
import os
import threading
import uuid
from pathlib import Path
from typing import Callable

logger = logging.getLogger(__name__)

DEFAULT_ROOT = Path(".meditation-studio") / "jobs"

Progress = Callable[[float, str], None]


class JobStore:
    def __init__(self, root: Path | str = DEFAULT_ROOT) -> None:
        self.root = Path(root)
        self._lock = threading.Lock()

    def _path(self, job_id: str) -> Path:
        if not job_id or Path(job_id).name != job_id or job_id in (".", ".."):
            raise KeyError(job_id)
        return self.root / f"{job_id}.json"

    def _write(self, record: dict) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        path = self._path(record["id"])
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(record), encoding="utf-8")
        os.replace(tmp, path)

    def _update(self, job_id: str, **changes) -> None:
        with self._lock:
            record = {**self.status(job_id), **changes}
            self._write(record)

    def start(self, kind: str, fn: Callable[[Progress], dict]) -> str:
        job_id = uuid.uuid4().hex[:12]
        with self._lock:
            self._write(
                {
                    "id": job_id,
                    "kind": kind,
                    "state": "running",
                    "progress": 0.0,
                    "message": "",
                    "result": None,
                    "error": None,
                }
            )

        def progress(fraction: float, message: str = "") -> None:
            self._update(job_id, progress=float(fraction), message=message)

        def fail(exc: BaseException) -> None:
            try:
                self._update(
                    job_id,
                    state="failed",
                    error=f"{type(exc).__name__}: {exc}",
                    result=None,
                )
            except Exception:  # state unwritable (disk full, permissions)
                logger.exception("could not record failure for job %s", job_id)

        def run() -> None:
            try:
                result = fn(progress)
            except Exception as exc:  # job boundary: record, never crash the thread
                fail(exc)
                return
            try:
                self._update(job_id, state="done", progress=1.0, result=result)
            except Exception as exc:  # e.g. result not JSON-serializable
                fail(exc)

        threading.Thread(target=run, name=f"job-{job_id}", daemon=True).start()
        return job_id

    def status(self, job_id: str) -> dict:
        path = self._path(job_id)
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise KeyError(job_id) from None
