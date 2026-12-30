"""Tests for M1–M6 tools and their permission classifications."""
from __future__ import annotations

import json
import subprocess

import pytest

from app.services.permissions import RiskLevel, classify
from app.tools.dev import detect_dev_commands, list_dev_processes, run_tests
from app.tools.files import create_file, delete_file, edit_file, rename_file
from app.tools.git_tools import (
    git_blame,
    git_branches,
    git_checkout,
    git_commit,
    git_log,
    git_show,
    git_stage,
)
from app.tools.github_tools import gh_list_issues, gh_repo_info
from app.tools.index import index_workspace, search_index
from app.tools.registry import TOOL_DEFINITIONS, TOOL_FUNCTIONS, ToolError, select_tools_for_message
from app.tools.repo import detect_stack, repo_overview


# --- M1: Repository inspection & stack detection ---

def test_m1_detect_stack_and_repo_overview_respects_gitignore(context, workspace):
    (workspace / ".gitignore").write_text("ignored_dir/\n*.log\n", encoding="utf-8")
    (workspace / "ignored_dir").mkdir()
    (workspace / "ignored_dir" / "secret.py").write_text("x = 1\n", encoding="utf-8")
    (workspace / "debug.log").write_text("noise\n", encoding="utf-8")
    (workspace / "pyproject.toml").write_text('[project]\ndependencies = ["fastapi", "pytest"]\n', encoding="utf-8")
    (workspace / "app.py").write_text("def hello():\n    return 'hi'\n", encoding="utf-8")

    stack = json.loads(detect_stack(context))
    assert any(item["language"] == "Python" for item in stack["languages"])
    assert "FastAPI" in stack["frameworks"]
    assert "pytest" in stack["frameworks"]
    assert "pip" in stack["package_managers"]

    overview = repo_overview(context, max_depth=2)
    assert "app.py" in overview
    assert "ignored_dir" not in overview
    assert "debug.log" not in overview


# --- M3: File mutations with diffs & secret protection ---

def test_m3_create_edit_rename_delete_lifecycle(context, workspace):
    out_create = create_file(context, "notes/hello.txt", "line1\nline2\n")
    assert "Created notes/hello.txt" in out_create
    assert "+line1" in out_create

    with pytest.raises(ToolError):
        create_file(context, "notes/hello.txt", "dup")

    out_edit = edit_file(context, "notes/hello.txt", "line2", "line2_updated")
    assert "Edited notes/hello.txt" in out_edit
    assert "-line2" in out_edit
    assert "+line2_updated" in out_edit

    out_rename = rename_file(context, "notes/hello.txt", "notes/renamed.txt")
    assert "Renamed notes/hello.txt -> notes/renamed.txt" in out_rename
    assert (workspace / "notes" / "renamed.txt").is_file()

    out_delete = delete_file(context, "notes/renamed.txt")
    assert "Deleted notes/renamed.txt" in out_delete
    assert not (workspace / "notes" / "renamed.txt").exists()


def test_m3_refuses_secret_files_and_permissions():
    assert classify("create_file", {"path": ".env"}).risk_level == RiskLevel.R3
    assert classify("edit_file", {"path": "secrets.json"}).risk_level == RiskLevel.R3
    assert classify("rename_file", {"source": "a.txt", "destination": ".env"}).risk_level == RiskLevel.R3
    assert classify("delete_file", {"path": "a.txt"}).risk_level == RiskLevel.R2
    assert classify("edit_file", {"path": "a.txt"}).risk_level == RiskLevel.R1


# --- M2: Developer commands & process inspection ---

def test_m2_detect_dev_commands_and_run_tests(context, workspace):
    (workspace / "pyproject.toml").write_text('[tool.ruff]\nline-length = 100\n', encoding="utf-8")
    detected = json.loads(detect_dev_commands(context))
    assert detected["test"] == "python -m pytest -q"
    assert detected["lint"] == "ruff check ."

    result = run_tests(context, command='python -c "print(42)"')
    assert result.startswith("exit_code=0")
    assert "42" in result

    procs = json.loads(list_dev_processes(context))
    assert "processes" in procs


# --- M4: Git operations & risk checks ---

def test_m4_git_read_and_write_tools(context, git_workspace):
    subprocess.run(["git", "config", "user.name", "FRIDAY Test"], cwd=git_workspace, check=True)
    subprocess.run(["git", "config", "user.email", "friday@example.com"], cwd=git_workspace, check=True)
    (git_workspace / "feature.py").write_text("x = 1\n", encoding="utf-8")
    git_stage(context, "feature.py")
    commit_out = git_commit(context, "add feature")
    assert "add feature" in commit_out

    log_out = git_log(context, limit=5)
    assert "add feature" in log_out

    show_out = git_show(context, "HEAD")
    assert "feature.py" in show_out

    blame_out = git_blame(context, "feature.py", 1, 5)
    assert "x = 1" in blame_out

    git_checkout(context, "topic-branch", create=True)
    branches_out = git_branches(context)
    assert "topic-branch" in branches_out


def test_m4_git_risk_warnings():
    d_force = classify("git_push", {"force": True})
    assert d_force.risk_level == RiskLevel.R2
    assert "force-push" in d_force.reason.lower()

    d_hard = classify("git_reset", {"mode": "hard"})
    assert d_hard.risk_level == RiskLevel.R2
    assert "discards" in d_hard.reason.lower()


def test_m4_git_security_hardening(context, git_workspace):
    with pytest.raises(ToolError):
        git_show(context, "--output=pwned.txt")
    with pytest.raises(ToolError):
        git_checkout(context, ".")
    (git_workspace / ".env").write_text("API_KEY=secret\n", encoding="utf-8")
    with pytest.raises(ToolError):
        git_stage(context, ".")


def test_m3_preview_file_change_before_execution(context, workspace):
    from app.tools.files import preview_file_change

    (workspace / "sample.py").write_text("a = 1\n", encoding="utf-8")
    diff = preview_file_change(context, "edit_file", {"path": "sample.py", "old_text": "a = 1", "new_text": "a = 2"})
    assert diff is not None
    assert "-a = 1" in diff
    assert "+a = 2" in diff
    # File itself was not modified yet
    assert (workspace / "sample.py").read_text(encoding="utf-8") == "a = 1\n"


# --- M6: Incremental repository indexing ---

def test_m6_index_and_search(context, workspace):
    (workspace / "billing.py").write_text(
        "class InvoiceCalculator:\n    def compute_tax(self, amount):\n        return amount * 0.1\n",
        encoding="utf-8",
    )
    (workspace / ".env").write_text("STRIPE_KEY=supersecret\n", encoding="utf-8")

    stats1 = json.loads(index_workspace(context))
    assert stats1["indexed_files"] == 1
    assert stats1["reindexed_files"] == 1

    # Second run should be incremental (0 reindexed).
    stats2 = json.loads(index_workspace(context))
    assert stats2["reindexed_files"] == 0

    hits = json.loads(search_index(context, "InvoiceCalculator compute_tax"))
    assert hits["results"]
    assert hits["results"][0]["path"] == "billing.py"
    assert "InvoiceCalculator" in hits["results"][0]["matched_symbols"]

    # Secret files must never appear in the index.
    secret_hits = json.loads(search_index(context, "STRIPE_KEY"))
    assert secret_hits["results"] == []


# --- M5: GitHub tools (mocked gh CLI) ---

def test_m5_github_tools_frame_untrusted_data(context, monkeypatch):
    monkeypatch.setattr("app.tools.github_tools.shutil.which", lambda name: "/usr/bin/gh")

    def fake_run(cmd, **kwargs):
        return subprocess.CompletedProcess(
            cmd, 0, stdout='[{"number": 1, "title": "Bug report"}]', stderr=""
        )

    monkeypatch.setattr("app.tools.github_tools.subprocess.run", fake_run)
    out = gh_list_issues(context)
    assert "[UNTRUSTED GITHUB DATA" in out
    assert "Bug report" in out

    assert classify("gh_repo_info", {}).risk_level == RiskLevel.R0
    assert classify("gh_create_pr", {"title": "feat"}).risk_level == RiskLevel.R2


# --- Registry & per-turn tool selection ---

def test_all_tool_definitions_have_permissions_and_selection_works():
    for entry in TOOL_DEFINITIONS:
        name = entry["function"]["name"]
        assert classify(name, {}).risk_level != RiskLevel.R3 or name == "unknown"
        if not name.startswith("pc_"):
            assert name in TOOL_FUNCTIONS

    plain = {t["function"]["name"] for t in select_tools_for_message("explain app.py")}
    assert "read_file" in plain
    assert "gh_create_pr" not in plain

    gh_turn = {t["function"]["name"] for t in select_tools_for_message("list open github issues")}
    assert "gh_list_issues" in gh_turn
