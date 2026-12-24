from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, Field

from offthehook.protocol.decisions import PolicyViolation
from offthehook.protocol.events import EventType, ToolVerb
from offthehook.recorder.store import RecordedEntry, RunRecorder


class ReplaySnapshot(BaseModel):
    run_id: str
    seq: int
    total_entries: int
    active_stage: str | None = None
    stage_tokens_loaded: int = 0
    loaded_files: list[str] = Field(default_factory=list)
    node_visits: dict[str, int] = Field(default_factory=dict)
    violations: list[PolicyViolation] = Field(default_factory=list)
    last_entry: RecordedEntry | None = None


class RunComparison(BaseModel):
    run_a: str
    run_b: str
    steps_a: int
    steps_b: int
    peak_tokens_a: int
    peak_tokens_b: int
    violations_a: int
    violations_b: int
    stages_visited_a: list[str]
    stages_visited_b: list[str]


class ReplayEngine:
    """Reconstructs ICM traversal state at any recorded step for time-travel UI scrubbing."""

    def __init__(self, workspace_root: str | Path, run_id: str) -> None:
        self.workspace_root = Path(workspace_root).resolve()
        self.run_id = run_id
        self.entries = RunRecorder.load_entries(self.workspace_root, run_id)

    def state_at(self, seq: int) -> ReplaySnapshot:
        loaded_files: list[str] = []
        node_visits: dict[str, int] = {}
        violations: list[PolicyViolation] = []
        active_stage: str | None = None
        stage_tokens = 0
        last_entry: RecordedEntry | None = None

        for entry in self.entries:
            if entry.seq > seq:
                break
            last_entry = entry
            if entry.active_stage != active_stage:
                active_stage = entry.active_stage
                loaded_files = []
            stage_tokens = entry.stage_tokens_loaded
            violations.extend(entry.decision.violations)

            tool = entry.event.tool
            for path in entry.event.visited_paths():
                node_visits[path] = node_visits.get(path, 0) + 1
            if entry.loaded_files is not None:
                loaded_files = list(entry.loaded_files)
            elif tool and tool.target_path:
                if (
                    tool.verb == ToolVerb.READ_FILE
                    and entry.event.event_type == EventType.PRE_TOOL
                    and tool.target_path not in loaded_files
                ):
                    loaded_files.append(tool.target_path)

        return ReplaySnapshot(
            run_id=self.run_id,
            seq=last_entry.seq if last_entry else 0,
            total_entries=len(self.entries),
            active_stage=active_stage,
            stage_tokens_loaded=stage_tokens,
            loaded_files=loaded_files,
            node_visits=node_visits,
            violations=violations,
            last_entry=last_entry,
        )


def compare_runs(workspace_root: str | Path, run_a: str, run_b: str) -> RunComparison:
    ea = RunRecorder.load_entries(workspace_root, run_a)
    eb = RunRecorder.load_entries(workspace_root, run_b)

    def _stats(entries: list[RecordedEntry]) -> tuple[int, int, int, list[str]]:
        peak = max((e.stage_tokens_loaded for e in entries), default=0)
        viols = sum(len(e.decision.violations) for e in entries)
        stages: list[str] = []
        for e in entries:
            if e.active_stage and e.active_stage not in stages:
                stages.append(e.active_stage)
        return len(entries), peak, viols, stages

    sa, pa, va, stg_a = _stats(ea)
    sb, pb, vb, stg_b = _stats(eb)
    return RunComparison(
        run_a=run_a,
        run_b=run_b,
        steps_a=sa,
        steps_b=sb,
        peak_tokens_a=pa,
        peak_tokens_b=pb,
        violations_a=va,
        violations_b=vb,
        stages_visited_a=stg_a,
        stages_visited_b=stg_b,
    )
