from __future__ import annotations

import re
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from offthehook.workspace.models import EdgeKind, WorkspaceGraph
from offthehook.workspace.parser import parse_workspace

_QUOTE_RE = re.compile(r'"([^"]{20,})"')


class ValidationIssue(BaseModel):
    severity: Literal["error", "warning"]
    code: str
    path: str
    message: str


class WalkTestReport(BaseModel):
    passed: bool
    workspace_root: str
    detected_form: str
    issues: list[ValidationIssue] = Field(default_factory=list)
    stage_tokens: dict[str, int] = Field(default_factory=dict)
    unresolved_links: list[tuple[str, str]] = Field(default_factory=list)


def check_links(graph: WorkspaceGraph, source: str | None = None) -> list[ValidationIssue]:
    """Report references that lead nowhere, in the whole workspace or in one file."""
    issues: list[ValidationIssue] = []
    for edge in graph.edges if source is None else [edge for edge in graph.edges if edge.source == source]:
        if edge.resolved or edge.kind == EdgeKind.OUTPUTS_TO:
            continue
        if edge.kind == EdgeKind.WORKING_INPUT and "/output/" in edge.target:
            issues.append(
                ValidationIssue(
                    severity="warning",
                    code="PENDING_STAGE_OUTPUT",
                    path=edge.source,
                    message=f"Pending upstream stage output '{edge.target}' (not yet produced).",
                )
            )
            continue
        issues.append(
            ValidationIssue(
                severity="error",
                code="UNRESOLVED_LINK",
                path=edge.source,
                message=f"Unresolved {edge.kind.value} reference to '{edge.target}'",
            )
        )
    return issues


def check_quotes(
    workspace_root: str | Path,
    sources_dir: str = "sources/raw",
    concepts_dir: str = "concepts",
) -> list[ValidationIssue]:
    root = Path(workspace_root).resolve()
    src_path = root / sources_dir
    concepts_path = root / concepts_dir
    if not src_path.is_dir() or not concepts_path.is_dir():
        return []

    corpus_text = "\n".join(
        p.read_text(encoding="utf-8", errors="replace")
        for p in src_path.rglob("*")
        if p.is_file()
    )
    issues: list[ValidationIssue] = []
    for concept_file in sorted(concepts_path.rglob("*.md")):
        text = concept_file.read_text(encoding="utf-8", errors="replace")
        rel = concept_file.relative_to(root).as_posix()
        for quote in _QUOTE_RE.findall(text):
            if quote not in corpus_text:
                issues.append(
                    ValidationIssue(
                        severity="error",
                        code="UNVERIFIED_QUOTE",
                        path=rel,
                        message=f"Quote not found verbatim in {sources_dir}: {quote[:60]!r}...",
                    )
                )
    return issues


def run_walk_test(root: str | Path, token_budget: int = 8000) -> WalkTestReport:
    graph = parse_workspace(root)
    root_path = Path(graph.root)
    issues: list[ValidationIssue] = []

    # 1. Check root entry file
    if "AGENTS.md" not in graph.nodes:
        issues.append(
            ValidationIssue(
                severity="error",
                code="MISSING_ENTRY",
                path="AGENTS.md",
                message="Root AGENTS.md entry file is missing.",
            )
        )
    else:
        entry_lines = (root_path / "AGENTS.md").read_text(encoding="utf-8", errors="replace").splitlines()
        if len(entry_lines) > 65:
            issues.append(
                ValidationIssue(
                    severity="warning",
                    code="BLOATED_ENTRY",
                    path="AGENTS.md",
                    message=f"AGENTS.md has {len(entry_lines)} lines (recommended <= 60; move content to a shelf).",
                )
            )

    # 2. Check duplicate agent pointer files (CLAUDE.md / GEMINI.md should be 1-line pointers)
    for alt in ("CLAUDE.md", "GEMINI.md"):
        if alt in graph.nodes:
            alt_lines = [
                ln for ln in (root_path / alt).read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()
            ]
            if len(alt_lines) > 3:
                issues.append(
                    ValidationIssue(
                        severity="warning",
                        code="DUPLICATE_ENTRY",
                        path=alt,
                        message=f"{alt} has {len(alt_lines)} non-empty lines; should be a one-line pointer to AGENTS.md.",
                    )
                )

    # 3. Check each stage contract completeness and token budget
    stage_tokens: dict[str, int] = {}
    for stage_id, contract in graph.stages.items():
        stage_tokens[stage_id] = contract.estimated_stage_tokens
        if not contract.declared_inputs:
            issues.append(
                ValidationIssue(
                    severity="warning",
                    code="CONTRACT_NO_INPUTS",
                    path=contract.contract_path,
                    message=f"Stage '{stage_id}' contract has no backticked paths under ## Inputs.",
                )
            )
        if not contract.outputs:
            issues.append(
                ValidationIssue(
                    severity="warning",
                    code="CONTRACT_NO_OUTPUTS",
                    path=contract.contract_path,
                    message=f"Stage '{stage_id}' contract has no backticked paths under ## Outputs.",
                )
            )
        if not contract.check_spec:
            issues.append(
                ValidationIssue(
                    severity="error",
                    code="CONTRACT_NO_CHECK",
                    path=contract.contract_path,
                    message=f"Stage '{stage_id}' contract is missing a ## Check section.",
                )
            )
        if contract.estimated_stage_tokens > token_budget:
            issues.append(
                ValidationIssue(
                    severity="warning",
                    code="TOKEN_BUDGET_EXCEEDED",
                    path=contract.contract_path,
                    message=(
                        f"Stage '{stage_id}' estimated context is {contract.estimated_stage_tokens} tokens "
                        f"(budget: {token_budget})."
                    ),
                )
            )

    # 4. Link resolution & quote checks
    link_issues = check_links(graph)
    issues.extend(link_issues)
    issues.extend(check_quotes(root_path))

    unresolved = [
        (edge.source, edge.target)
        for edge in graph.edges
        if not edge.resolved and edge.kind != EdgeKind.OUTPUTS_TO
    ]
    has_errors = any(i.severity == "error" for i in issues)

    return WalkTestReport(
        passed=not has_errors,
        workspace_root=graph.root,
        detected_form=graph.detected_form.value,
        issues=issues,
        stage_tokens=stage_tokens,
        unresolved_links=unresolved,
    )
