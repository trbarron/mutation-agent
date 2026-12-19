"""One directory per run under ``.mutation_agent_cache/runs/``.

``events.jsonl`` records every prompt, answer, tool call and check, so a run
can be audited or replayed. The other files are summaries for people.
"""

from __future__ import annotations

import json
import threading
from datetime import datetime
from pathlib import Path


class RunLog:
    def __init__(self, cache_dir: Path, run_id: str | None = None):
        self.run_id = run_id or datetime.now().strftime("%Y%m%d_%H%M%S")
        self.dir = cache_dir / "runs" / self.run_id
        self.dir.mkdir(parents=True, exist_ok=True)
        self.events = self.dir / "events.jsonl"
        self.mutmut_log = self.dir / "mutmut.log"
        self._lock = threading.Lock()

    def event(self, kind: str, **data) -> None:
        record = {"time": datetime.now().isoformat(timespec="seconds"), "kind": kind, **data}
        with self._lock, self.events.open("a") as f:
            f.write(json.dumps(record, default=str) + "\n")

    def write(self, name: str, text: str) -> Path:
        path = self.dir / name
        path.write_text(text)
        return path

    def write_json(self, name: str, data) -> Path:
        return self.write(name, json.dumps(data, indent=2, default=str) + "\n")
