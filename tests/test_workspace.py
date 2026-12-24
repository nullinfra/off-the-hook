from __future__ import annotations

from pathlib import Path

from offthehook.viz.exporters import to_dot, to_mermaid
from offthehook.workspace import ICMForm, ICMLayer, parse_workspace, run_walk_test


def make_sample_icm(root: Path, fail_check: bool = False) -> Path:
    (root / "AGENTS.md").write_text(
        "# Demo Workspace\n\nSee [CONTEXT.md](CONTEXT.md) for the pipeline.\n",
        encoding="utf-8",
    )
    (root / "CONTEXT.md").write_text(
        "# Pipeline Router\n\n1. [01_research](stages/01_research/CONTEXT.md)\n"
        "2. [02_script](stages/02_script/CONTEXT.md)\n",
        encoding="utf-8",
    )
    (root / "_shared").mkdir(parents=True)
    (root / "_shared" / "voice.md").write_text("# Voice\nBe crisp and direct.\n", encoding="utf-8")
    (root / "_shared" / "secret_notes.md").write_text("# Secret\nDo not load in stage 02.\n", encoding="utf-8")

    s1 = root / "stages" / "01_research"
    (s1 / "output").mkdir(parents=True)
    (s1 / "CONTEXT.md").write_text(
        "# 01_research - gather facts\n\n"
        "One job: gather verified facts.\n\n"
        "## Inputs\n"
        "- Reference (every run): `../../_shared/voice.md`\n\n"
        "## Process\n"
        "1. Research topic.\n\n"
        "## Outputs\n"
        "- `research.md` -> `output/`\n\n"
        "## Check\n"
        "Script verifies links and writes check.md.\n",
        encoding="utf-8",
    )
    (s1 / "output" / "research.md").write_text("# Research\nKey finding 1.\n", encoding="utf-8")
    verdict = "fail: missing citations\n" if fail_check else "pass\n"
    (s1 / "output" / "check.md").write_text(verdict, encoding="utf-8")

    s2 = root / "stages" / "02_script"
    (s2 / "output").mkdir(parents=True)
    (s2 / "CONTEXT.md").write_text(
        "# 02_script - turn research into a script\n\n"
        "One job: write the script.\n\n"
        "## Inputs\n"
        "- Working (this run): `../01_research/output/research.md`\n"
        "- Reference (every run): `../../_shared/voice.md`\n\n"
        "Do NOT load: `../../_shared/secret_notes.md`\n\n"
        "## Process\n"
        "1. Draft script.\n\n"
        "## Outputs\n"
        "- `script.md` -> `output/`\n\n"
        "## Check\n"
        "A person reads the draft aloud.\n",
        encoding="utf-8",
    )
    return root


def test_parse_workspace_layers_and_contracts(tmp_path: Path) -> None:
    ws = make_sample_icm(tmp_path)
    graph = parse_workspace(ws)

    assert graph.detected_form == ICMForm.PIPELINE
    assert graph.nodes["AGENTS.md"].layer == ICMLayer.L0_ENTRY
    assert graph.nodes["CONTEXT.md"].layer == ICMLayer.L1_ROUTER
    assert graph.nodes["stages/02_script/CONTEXT.md"].layer == ICMLayer.L2_CONTRACT
    assert graph.nodes["_shared/voice.md"].layer == ICMLayer.L3_FACTORY
    assert graph.nodes["stages/01_research/output/research.md"].layer == ICMLayer.L4_PRODUCT

    c2 = graph.stages["stages/02_script"]
    assert "stages/01_research/output/research.md" in c2.working_inputs
    assert "_shared/voice.md" in c2.reference_inputs
    assert "_shared/secret_notes.md" in c2.do_not_load
    assert graph.stage_statuses["stages/01_research"].state == "passed"
    assert graph.stage_statuses["stages/02_script"].check.status == "human"


def test_walk_test_and_exporters(tmp_path: Path) -> None:
    ws = make_sample_icm(tmp_path)
    report = run_walk_test(ws)
    assert report.passed is True
    assert report.unresolved_links == []

    graph = parse_workspace(ws)
    mermaid = to_mermaid(graph)
    dot = to_dot(graph)
    assert "flowchart LR" in mermaid
    assert "digraph ICM" in dot
