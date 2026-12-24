from __future__ import annotations

from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field


class ICMLayer(str, Enum):
    L0_ENTRY = "L0"
    L1_ROUTER = "L1"
    L2_CONTRACT = "L2"
    L3_FACTORY = "L3"
    L4_PRODUCT = "L4"
    META = "META"
    UNKNOWN = "UNKNOWN"


class NodeKind(str, Enum):
    CATALOG = "catalog"
    CONTRACT = "contract"
    FACTORY = "factory"
    PRODUCT = "product"
    TEMPLATE = "template"
    TOOL = "tool"
    CHECK = "check"
    OTHER = "other"


class EdgeKind(str, Enum):
    ROUTES_TO = "routes_to"
    WORKING_INPUT = "working_input"
    REFERENCE_INPUT = "reference_input"
    DO_NOT_LOAD = "do_not_load"
    OUTPUTS_TO = "outputs_to"
    LINKS_TO = "links_to"
    CONSUMES = "consumes"
    PRODUCES = "produces"


class ICMForm(str, Enum):
    PIPELINE = "pipeline"
    RECORD_LIBRARY = "record_library"
    KNOWLEDGE_BUNDLE = "knowledge_bundle"
    CONTEXT_MAP = "context_map"
    SYSTEM_MAP = "system_map"
    CUSTOM = "custom"


class CheckVerdict(BaseModel):
    status: Literal["pass", "fail", "missing", "human"] = "missing"
    reason: str | None = None
    path: str | None = None


class StageContract(BaseModel):
    stage_id: str
    name: str
    contract_path: str
    stage_dir: str
    one_job: str = ""
    working_inputs: list[str] = Field(default_factory=list)
    reference_inputs: list[str] = Field(default_factory=list)
    do_not_load: list[str] = Field(default_factory=list)
    process_steps: list[str] = Field(default_factory=list)
    outputs: list[str] = Field(default_factory=list)
    check_spec: str = ""
    estimated_stage_tokens: int = 0

    @property
    def declared_inputs(self) -> list[str]:
        return [*self.working_inputs, *self.reference_inputs]


class WorkspaceNode(BaseModel):
    id: str
    path: str
    title: str = ""
    layer: ICMLayer = ICMLayer.UNKNOWN
    kind: NodeKind = NodeKind.OTHER
    size_bytes: int = 0
    estimated_tokens: int = 0
    frontmatter: dict[str, Any] = Field(default_factory=dict)
    stage_id: str | None = None


class WorkspaceEdge(BaseModel):
    source: str
    target: str
    kind: EdgeKind
    resolved: bool = True


class StageStatus(BaseModel):
    stage_id: str
    name: str
    contract_path: str
    output_files: list[str] = Field(default_factory=list)
    check: CheckVerdict = Field(default_factory=CheckVerdict)
    state: Literal["pending", "in_progress", "passed", "failed"] = "pending"


class WorkspaceGraph(BaseModel):
    root: str
    detected_form: ICMForm = ICMForm.CUSTOM
    entry_file: str | None = None
    directories: list[str] = Field(default_factory=list)
    nodes: dict[str, WorkspaceNode] = Field(default_factory=dict)
    edges: list[WorkspaceEdge] = Field(default_factory=list)
    stages: dict[str, StageContract] = Field(default_factory=dict)
    stage_statuses: dict[str, StageStatus] = Field(default_factory=dict)

    def get_stage_for_path(self, rel_path: str) -> str | None:
        norm = rel_path.strip("/")
        stage = max(
            (
                (stage_id, contract)
                for stage_id, contract in self.stages.items()
                if norm == contract.stage_dir.rstrip("/") or norm.startswith(contract.stage_dir.rstrip("/") + "/")
            ),
            key=lambda item: len(item[1].stage_dir),
            default=None,
        )
        return stage[0] if stage else None
