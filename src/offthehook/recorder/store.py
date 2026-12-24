from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from pydantic import BaseModel, Field

from offthehook.protocol.decisions import ControlDecision
from offthehook.protocol.events import CanonicalEvent


class RecordedEntry(BaseModel):
    seq: int
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    event: CanonicalEvent
    decision: ControlDecision
    active_stage: str | None = None
    stage_tokens_loaded: int = 0
    loaded_files: list[str] | None = None  # None in recordings made before this was stored.
    snapshot_path: str | None = None
    snapshot_hash: str | None = None


class RunRecorder:
    """Append-only JSONL event log + content-addressed file snapshot store."""

    def __init__(self, workspace_root: str | Path, run_id: str | None = None) -> None:
        self.workspace_root = Path(workspace_root).resolve()
        self.run_id = run_id or f"run_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}_{uuid4().hex[:6]}"
        self.base_dir = self.workspace_root / ".offthehook"
        self.runs_dir = self.base_dir / "runs"
        self.blobs_dir = self.base_dir / "blobs"
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        self.blobs_dir.mkdir(parents=True, exist_ok=True)
        self.log_path = self.runs_dir / f"{self.run_id}.jsonl"
        self._seq = 0

    def snapshot_file(self, rel_path: str) -> str | None:
        full = self.workspace_root / rel_path
        if not full.is_file():
            return None
        raw = full.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()[:16]
        blob_path = self.blobs_dir / digest
        if not blob_path.exists():
            blob_path.write_bytes(raw)
        return digest

    def read_blob(self, digest: str) -> str | None:
        blob_path = self.blobs_dir / digest
        if not blob_path.is_file():
            return None
        return blob_path.read_text(encoding="utf-8", errors="replace")

    def record(
        self,
        event: CanonicalEvent,
        decision: ControlDecision,
        active_stage: str | None = None,
        stage_tokens_loaded: int = 0,
        snapshot_rel_path: str | None = None,
        loaded_files: list[str] | None = None,
    ) -> RecordedEntry:
        self._seq += 1
        snap_hash = self.snapshot_file(snapshot_rel_path) if snapshot_rel_path else None
        entry = RecordedEntry(
            seq=self._seq,
            event=event,
            decision=decision,
            active_stage=active_stage,
            stage_tokens_loaded=stage_tokens_loaded,
            loaded_files=loaded_files,
            snapshot_path=snapshot_rel_path if snap_hash else None,
            snapshot_hash=snap_hash,
        )
        with self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(entry.model_dump_json() + "\n")
        return entry

    @classmethod
    def list_runs(cls, workspace_root: str | Path) -> list[str]:
        runs_dir = Path(workspace_root).resolve() / ".offthehook" / "runs"
        if not runs_dir.is_dir():
            return []
        return sorted(p.stem for p in runs_dir.glob("*.jsonl"))

    @classmethod
    def load_entries(cls, workspace_root: str | Path, run_id: str) -> list[RecordedEntry]:
        path = Path(workspace_root).resolve() / ".offthehook" / "runs" / f"{run_id}.jsonl"
        if not path.is_file():
            raise FileNotFoundError(f"Run log not found: {path}")
        entries: list[RecordedEntry] = []
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                entries.append(RecordedEntry.model_validate(json.loads(line)))
        return entries
