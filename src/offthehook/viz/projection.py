from __future__ import annotations

from pydantic import BaseModel, Field

from offthehook.engine.session import RunState
from offthehook.workspace.models import StageStatus, WorkspaceGraph


class VizNode(BaseModel):
    id: str
    label: str
    layer: str
    kind: str
    stage_id: str | None = None
    estimated_tokens: int = 0
    visits: int = 0
    loaded_in_active_stage: bool = False
    is_active_stage: bool = False
    violation_count: int = 0


class VizEdge(BaseModel):
    source: str
    target: str
    kind: str
    resolved: bool = True
    traversals: int = 0


class TokenGauge(BaseModel):
    active_stage: str | None = None
    loaded_tokens: int = 0
    budget_tokens: int = 8000
    ratio: float = 0.0
    loaded_files: list[str] = Field(default_factory=list)


class GraphProjection(BaseModel):
    """UI-agnostic live visualization snapshot for any Web/TUI/IDE frontend."""

    workspace_root: str
    detected_form: str
    mode: str
    directories: list[str] = Field(default_factory=list)
    active_stage: str | None = None
    step_count: int = 0
    nodes: list[VizNode] = Field(default_factory=list)
    edges: list[VizEdge] = Field(default_factory=list)
    stages: list[StageStatus] = Field(default_factory=list)
    token_gauge: TokenGauge = Field(default_factory=TokenGauge)


def build_projection(graph: WorkspaceGraph, state: RunState) -> GraphProjection:
    violation_counts: dict[str, int] = {}
    for v in state.violations:
        if v.target_path:
            violation_counts[v.target_path] = violation_counts.get(v.target_path, 0) + 1

    loaded_set = set(state.loaded_files)
    viz_nodes: list[VizNode] = []
    for nid, node in sorted(graph.nodes.items()):
        viz_nodes.append(
            VizNode(
                id=nid,
                label=node.title or nid,
                layer=node.layer.value,
                kind=node.kind.value,
                stage_id=node.stage_id,
                estimated_tokens=node.estimated_tokens,
                visits=state.node_visit_counts.get(nid, 0),
                loaded_in_active_stage=nid in loaded_set,
                is_active_stage=bool(state.active_stage and node.stage_id == state.active_stage),
                violation_count=violation_counts.get(nid, 0),
            )
        )

    viz_edges: list[VizEdge] = []
    for edge in graph.edges:
        key = f"{edge.source}->{edge.target}"
        viz_edges.append(
            VizEdge(
                source=edge.source,
                target=edge.target,
                kind=edge.kind.value,
                resolved=edge.resolved,
                traversals=state.edge_traversal_counts.get(key, 0),
            )
        )

    ratio = round(state.stage_tokens_loaded / state.token_budget, 3) if state.token_budget > 0 else 0.0
    gauge = TokenGauge(
        active_stage=state.active_stage,
        loaded_tokens=state.stage_tokens_loaded,
        budget_tokens=state.token_budget,
        ratio=ratio,
        loaded_files=list(state.loaded_files),
    )

    return GraphProjection(
        workspace_root=graph.root,
        detected_form=graph.detected_form.value,
        mode=state.mode.value,
        directories=graph.directories,
        active_stage=state.active_stage,
        step_count=state.step_count,
        nodes=viz_nodes,
        edges=viz_edges,
        stages=list(graph.stage_statuses.values()),
        token_gauge=gauge,
    )
