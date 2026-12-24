from __future__ import annotations

import re

from offthehook.workspace.models import WorkspaceGraph


def _safe_id(raw: str) -> str:
    return "n_" + re.sub(r"[^a-zA-Z0-9_]", "_", raw)


def to_mermaid(graph: WorkspaceGraph) -> str:
    """Export an ICM WorkspaceGraph as a Mermaid flowchart grouped by layer."""
    lines = ["flowchart LR"]
    by_layer: dict[str, list[str]] = {}
    for nid, node in sorted(graph.nodes.items()):
        by_layer.setdefault(node.layer.value, []).append(nid)

    for layer, nids in sorted(by_layer.items()):
        lines.append(f'  subgraph {layer}["{layer}"]')
        for nid in nids:
            node = graph.nodes[nid]
            label = f"{nid} ({node.estimated_tokens}t)".replace('"', "'")
            lines.append(f'    {_safe_id(nid)}["{label}"]')
        lines.append("  end")

    for edge in graph.edges:
        arrow = "-->" if edge.resolved else "-.->"
        lines.append(f"  {_safe_id(edge.source)} {arrow}|{edge.kind.value}| {_safe_id(edge.target)}")

    return "\n".join(lines) + "\n"


def to_dot(graph: WorkspaceGraph) -> str:
    """Export an ICM WorkspaceGraph as Graphviz DOT."""
    lines = ["digraph ICM {", '  rankdir="LR";']
    for nid, node in sorted(graph.nodes.items()):
        label = f"{nid}\\n[{node.layer.value} | {node.estimated_tokens}t]".replace('"', "'")
        lines.append(f'  "{nid}" [label="{label}"];')
    for edge in graph.edges:
        style = "solid" if edge.resolved else "dashed"
        lines.append(f'  "{edge.source}" -> "{edge.target}" [label="{edge.kind.value}", style={style}];')
    lines.append("}")
    return "\n".join(lines) + "\n"
