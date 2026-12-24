from __future__ import annotations

import os
import posixpath
import re
from pathlib import Path
from typing import Any

import yaml

from offthehook.workspace.models import (
    CheckVerdict,
    EdgeKind,
    ICMForm,
    ICMLayer,
    NodeKind,
    StageContract,
    StageStatus,
    WorkspaceEdge,
    WorkspaceGraph,
    WorkspaceNode,
)

SKIP_DIRS = {
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    "node_modules",
    ".offthehook",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".agents",
    ".claude",
    ".codex",
}

TEXT_EXTENSIONS = {
    ".md",
    ".txt",
    ".yaml",
    ".yml",
    ".json",
    ".toml",
    ".py",
    ".sh",
    ".csv",
    ".tsv",
    ".html",
}

_BACKTICK_PATH_RE = re.compile(r"`([^`\n]+)`")
_MD_LINK_RE = re.compile(r"\[[^\]]*\]\(([^)\s]+)\)")
_STAGE_DIR_RE = re.compile(r"^\d{2}_[a-zA-Z0-9._-]+$")
_HEADING_RE = re.compile(r"^#\s+(.+)$", re.MULTILINE)
_SECTION_RE = re.compile(r"^##\s+(.+)$", re.MULTILINE)


def estimate_tokens(text: str) -> int:
    if not text:
        return 0
    try:
        import tiktoken  # type: ignore[import-not-found]

        enc = tiktoken.get_encoding("cl100k_base")
        return len(enc.encode(text))
    except Exception:
        return max(1, len(text) // 4)


def parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    if not text.startswith("---\n") and not text.startswith("---\r\n"):
        return {}, text
    lines = text.splitlines(keepends=True)
    end_idx = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break
    if end_idx is None:
        return {}, text
    raw_yaml = "".join(lines[1:end_idx])
    body = "".join(lines[end_idx + 1 :])
    try:
        data = yaml.safe_load(raw_yaml)
        if not isinstance(data, dict):
            data = {}
    except Exception:
        data = {}
    return data, body


def _resolve_rel_path(base_file_rel: str, target: str) -> str:
    clean = target.split("#", 1)[0].strip()
    if not clean:
        return ""
    if clean.startswith("/"):
        return clean.lstrip("/")
    base_dir = posixpath.dirname(base_file_rel)
    joined = posixpath.normpath(posixpath.join(base_dir, clean))
    return joined.lstrip("./")


def _looks_like_path(token: str) -> bool:
    t = token.strip()
    if not t or " " in t or t.startswith(("http://", "https://", "mailto:")):
        return False
    return "/" in t or t.endswith(tuple(TEXT_EXTENSIONS)) or t.endswith("/")


def _split_sections(body: str) -> dict[str, str]:
    matches = list(_SECTION_RE.finditer(body))
    sections: dict[str, str] = {}
    for i, match in enumerate(matches):
        name = match.group(1).strip().lower()
        start = match.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(body)
        sections[name] = body[start:end].strip()
    return sections


def _extract_title(body: str, fallback: str) -> str:
    match = _HEADING_RE.search(body)
    return match.group(1).strip() if match else fallback


def parse_stage_contract(contract_file: Path, workspace_root: Path) -> StageContract:
    rel_contract = contract_file.relative_to(workspace_root).as_posix()
    stage_dir = posixpath.dirname(rel_contract)
    stage_name = posixpath.basename(stage_dir) or "root"

    text = contract_file.read_text(encoding="utf-8", errors="replace")
    _, body = parse_frontmatter(text)
    title = _extract_title(body, stage_name)
    sections = _split_sections(body)

    one_job = ""
    for line in body.splitlines():
        if line.lower().startswith("one job:"):
            one_job = line.split(":", 1)[1].strip()
            break

    working_inputs: list[str] = []
    reference_inputs: list[str] = []
    do_not_load: list[str] = []

    inputs_text = sections.get("inputs", "")
    for line in inputs_text.splitlines():
        stripped = line.strip()
        lower = stripped.lower()
        if lower.startswith("do not load"):
            rest = stripped.split(":", 1)[1].strip() if ":" in stripped else ""
            backticked = [p for p in _BACKTICK_PATH_RE.findall(rest) if _looks_like_path(p)]
            if backticked:
                do_not_load.extend(_resolve_rel_path(rel_contract, p) for p in backticked)
            elif rest:
                do_not_load.extend(item.strip() for item in rest.split(",") if item.strip())
            continue

        paths = [p for p in _BACKTICK_PATH_RE.findall(stripped) if _looks_like_path(p)]
        if not paths:
            continue
        resolved = [_resolve_rel_path(rel_contract, p) for p in paths]
        if "reference" in lower or "_shared" in lower or "references/" in lower:
            reference_inputs.extend(resolved)
        else:
            working_inputs.extend(resolved)

    process_steps: list[str] = []
    for line in sections.get("process", "").splitlines():
        s = line.strip()
        if s and (s[0].isdigit() or s.startswith("- ")):
            process_steps.append(s)

    outputs: list[str] = []
    for line in sections.get("outputs", "").splitlines():
        paths = [p for p in _BACKTICK_PATH_RE.findall(line) if _looks_like_path(p)]
        if len(paths) >= 2 and "->" in line:
            filename, dest = paths[0], paths[1]
            outputs.append(_resolve_rel_path(rel_contract, posixpath.join(dest, filename)))
        elif paths:
            outputs.extend(_resolve_rel_path(rel_contract, p) for p in paths)

    check_spec = sections.get("check", "")

    return StageContract(
        stage_id=stage_dir,
        name=title,
        contract_path=rel_contract,
        stage_dir=stage_dir,
        one_job=one_job,
        working_inputs=working_inputs,
        reference_inputs=reference_inputs,
        do_not_load=do_not_load,
        process_steps=process_steps,
        outputs=outputs,
        check_spec=check_spec,
    )


def _classify_node(rel_path: str, stage_ids: set[str]) -> tuple[ICMLayer, NodeKind, str | None]:
    parts = rel_path.split("/")
    filename = parts[-1]
    top = parts[0]

    if rel_path in {"AGENTS.md", "IDENTITY.md", "CLAUDE.md", "GEMINI.md"}:
        return ICMLayer.L0_ENTRY, NodeKind.CATALOG, None
    if rel_path == "CONTEXT.md":
        return ICMLayer.L1_ROUTER, NodeKind.CATALOG, None
    if filename == "_index.md":
        return ICMLayer.L1_ROUTER, NodeKind.CATALOG, None
    if top == "_templates":
        return ICMLayer.L3_FACTORY, NodeKind.TEMPLATE, None
    if top == "_tools":
        return ICMLayer.META, NodeKind.TOOL, None
    if top in {"_shared", "_config", "_meta", "setup"}:
        return ICMLayer.L3_FACTORY, NodeKind.FACTORY, None

    matched_stage: str | None = None
    for sid in sorted(stage_ids, key=len, reverse=True):
        if rel_path == f"{sid}/CONTEXT.md" or rel_path.startswith(f"{sid}/"):
            matched_stage = sid
            break

    if filename == "check.md":
        return ICMLayer.L4_PRODUCT, NodeKind.CHECK, matched_stage
    if filename == "CONTEXT.md" and matched_stage is not None:
        return ICMLayer.L2_CONTRACT, NodeKind.CONTRACT, matched_stage
    if "references" in parts[:-1]:
        return ICMLayer.L3_FACTORY, NodeKind.FACTORY, matched_stage
    if "output" in parts[:-1]:
        return ICMLayer.L4_PRODUCT, NodeKind.PRODUCT, matched_stage
    if filename == "CONTEXT.md":
        return ICMLayer.L2_CONTRACT, NodeKind.CONTRACT, matched_stage
    return ICMLayer.L4_PRODUCT, NodeKind.OTHER, matched_stage


def _read_check_verdict(stage_dir: Path, workspace_root: Path, check_spec: str) -> CheckVerdict:
    candidates = [stage_dir / "output" / "check.md", stage_dir / "check.md"]
    for candidate in candidates:
        if candidate.is_file():
            text = candidate.read_text(encoding="utf-8", errors="replace").strip()
            first_line = text.splitlines()[0].strip() if text else ""
            rel = candidate.relative_to(workspace_root).as_posix()
            lower = first_line.lower()
            if lower == "pass" or lower.startswith("pass:"):
                reason = first_line.split(":", 1)[1].strip() if ":" in first_line else None
                return CheckVerdict(status="pass", reason=reason, path=rel)
            if lower.startswith("fail"):
                reason = first_line.split(":", 1)[1].strip() if ":" in first_line else first_line
                return CheckVerdict(status="fail", reason=reason, path=rel)
            return CheckVerdict(status="fail", reason=f"Invalid check.md first line: {first_line!r}", path=rel)

    if check_spec and any(w in check_spec.lower() for w in ("person", "human", "aloud", "review")):
        return CheckVerdict(status="human", reason=check_spec.splitlines()[0].strip())
    return CheckVerdict(status="missing")


def _detect_form(root: Path, stages: dict[str, StageContract]) -> ICMForm:
    if (root / "effects").is_dir():
        return ICMForm.SYSTEM_MAP
    if (root / "teams").is_dir() and (root / "_meta").is_dir():
        return ICMForm.CONTEXT_MAP
    if (root / "bundle").is_dir() or ((root / "concepts").is_dir() and (root / "sources").is_dir()):
        return ICMForm.KNOWLEDGE_BUNDLE
    if (root / "records").is_dir() and (root / "_templates").is_dir():
        return ICMForm.RECORD_LIBRARY
    if stages:
        return ICMForm.PIPELINE
    return ICMForm.CUSTOM


def parse_workspace(root: str | Path) -> WorkspaceGraph:
    root_path = Path(root).resolve()
    if not root_path.is_dir():
        raise FileNotFoundError(f"Workspace directory not found: {root_path}")

    all_files: list[Path] = []
    directories: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root_path):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        directory = Path(dirpath)
        directories.extend((directory / name).relative_to(root_path).as_posix() for name in dirnames)
        for fname in sorted(filenames):
            all_files.append(directory / fname)

    # First pass: discover stage contracts (numbered folders or any nested CONTEXT.md)
    stages: dict[str, StageContract] = {}
    for file_path in all_files:
        if file_path.name == "CONTEXT.md" and file_path.parent != root_path:
            parent_name = file_path.parent.name
            if _STAGE_DIR_RE.match(parent_name) or "stages" in file_path.relative_to(root_path).parts:
                contract = parse_stage_contract(file_path, root_path)
                stages[contract.stage_id] = contract

    stage_ids = set(stages.keys())
    nodes: dict[str, WorkspaceNode] = {}
    edges: list[WorkspaceEdge] = []
    existing_paths: set[str] = set()

    # Second pass: build nodes
    for file_path in all_files:
        rel = file_path.relative_to(root_path).as_posix()
        existing_paths.add(rel)
        layer, kind, stage_id = _classify_node(rel, stage_ids)
        size_bytes = file_path.stat().st_size

        title = file_path.name
        frontmatter: dict[str, Any] = {}
        tokens = 0
        if file_path.suffix.lower() in TEXT_EXTENSIONS and size_bytes <= 2_000_000:
            text = file_path.read_text(encoding="utf-8", errors="replace")
            frontmatter, body = parse_frontmatter(text)
            title = _extract_title(body, file_path.name)
            tokens = estimate_tokens(text)

        nodes[rel] = WorkspaceNode(
            id=rel,
            path=rel,
            title=title,
            layer=layer,
            kind=kind,
            size_bytes=size_bytes,
            estimated_tokens=tokens,
            frontmatter=frontmatter,
            stage_id=stage_id,
        )

    def _path_exists(rel_target: str) -> bool:
        if not rel_target:
            return False
        if rel_target in existing_paths:
            return True
        return (root_path / rel_target).exists()

    # Third pass: extract edges from contracts, markdown links, and frontmatter
    for contract in stages.values():
        src = contract.contract_path
        for target in contract.working_inputs:
            edges.append(
                WorkspaceEdge(source=src, target=target, kind=EdgeKind.WORKING_INPUT, resolved=_path_exists(target))
            )
        for target in contract.reference_inputs:
            edges.append(
                WorkspaceEdge(source=src, target=target, kind=EdgeKind.REFERENCE_INPUT, resolved=_path_exists(target))
            )
        for target in contract.outputs:
            edges.append(
                WorkspaceEdge(source=src, target=target, kind=EdgeKind.OUTPUTS_TO, resolved=_path_exists(target))
            )

    for rel, node in nodes.items():
        if not rel.endswith(".md"):
            continue
        file_path = root_path / rel
        text = file_path.read_text(encoding="utf-8", errors="replace")
        fm, body = parse_frontmatter(text)

        for raw_link in _MD_LINK_RE.findall(body):
            if raw_link.startswith(("http://", "https://", "mailto:", "#")):
                continue
            target = _resolve_rel_path(rel, raw_link)
            if not target:
                continue
            edge_kind = EdgeKind.ROUTES_TO if node.layer in {ICMLayer.L0_ENTRY, ICMLayer.L1_ROUTER} else EdgeKind.LINKS_TO
            edges.append(WorkspaceEdge(source=rel, target=target, kind=edge_kind, resolved=_path_exists(target)))

        for fm_key, edge_kind in (("consumes", EdgeKind.CONSUMES), ("produces", EdgeKind.PRODUCES)):
            vals = fm.get(fm_key)
            if isinstance(vals, str):
                vals = [vals]
            if isinstance(vals, list):
                for item in vals:
                    if isinstance(item, str) and _looks_like_path(item):
                        target = _resolve_rel_path(rel, item)
                        edges.append(
                            WorkspaceEdge(source=rel, target=target, kind=edge_kind, resolved=_path_exists(target))
                        )

    # Compute estimated stage tokens (L0 + L1 + L2 + declared inputs)
    l0_tokens = nodes["AGENTS.md"].estimated_tokens if "AGENTS.md" in nodes else 0
    l1_tokens = nodes["CONTEXT.md"].estimated_tokens if "CONTEXT.md" in nodes else 0
    stage_statuses: dict[str, StageStatus] = {}

    for stage_id, contract in sorted(stages.items()):
        total = l0_tokens + l1_tokens
        if contract.contract_path in nodes:
            total += nodes[contract.contract_path].estimated_tokens
        for inp in contract.declared_inputs:
            if inp in nodes:
                total += nodes[inp].estimated_tokens
        contract.estimated_stage_tokens = total

        stage_abs = root_path / contract.stage_dir
        out_dir = stage_abs / "output"
        output_files: list[str] = []
        if out_dir.is_dir():
            for child in sorted(out_dir.rglob("*")):
                if child.is_file() and child.name != "check.md":
                    output_files.append(child.relative_to(root_path).as_posix())

        verdict = _read_check_verdict(stage_abs, root_path, contract.check_spec)
        if verdict.status == "pass":
            state = "passed"
        elif verdict.status == "fail":
            state = "failed"
        elif output_files:
            state = "in_progress"
        else:
            state = "pending"

        stage_statuses[stage_id] = StageStatus(
            stage_id=stage_id,
            name=contract.name,
            contract_path=contract.contract_path,
            output_files=output_files,
            check=verdict,
            state=state,
        )

    entry_file = next((f for f in ("AGENTS.md", "IDENTITY.md", "CLAUDE.md", "GEMINI.md") if f in nodes), None)

    return WorkspaceGraph(
        root=str(root_path),
        detected_form=_detect_form(root_path, stages),
        entry_file=entry_file,
        directories=directories,
        nodes=nodes,
        edges=edges,
        stages=stages,
        stage_statuses=stage_statuses,
    )
