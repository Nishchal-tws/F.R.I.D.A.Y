"""Risk levels (R0-R3), secret-file protection, shell env scrubbing, and audit fail-closed."""

import pytest
from conftest import final_message, tool_call_message

from app.services.agent import FridayAgent
from app.services.permissions import RiskLevel, classify
from app.tools.registry import (
    ToolError,
    read_file,
    search_code,
    shell_environment,
    write_file,
)


def approver(decision, log=None):
    async def approve(tool, arguments, risk_level="R1"):
        if log is not None:
            log.append((tool, arguments, risk_level))
        return decision

    return approve


# --- classify ----------------------------------------------------------------------------

@pytest.mark.parametrize(
    "tool,arguments,level,action",
    [
        ("list_files", {"path": "."}, RiskLevel.R0, "allow"),
        ("read_file", {"path": "src/main.py"}, RiskLevel.R0, "allow"),
        ("read_file", {"path": ".env.example"}, RiskLevel.R0, "allow"),
        ("search_code", {"query": "friday"}, RiskLevel.R0, "allow"),
        ("git_status", {}, RiskLevel.R0, "allow"),
        ("git_diff", {}, RiskLevel.R0, "allow"),
        ("write_file", {"path": "a.txt", "content": "x"}, RiskLevel.R1, "approve"),
        ("run_shell", {"command": "pytest -q"}, RiskLevel.R2, "approve"),
    ],
)
def test_base_risk_levels(tool, arguments, level, action):
    decision = classify(tool, arguments)
    assert decision.risk_level == level
    assert decision.action == action


@pytest.mark.parametrize(
    "tool,arguments",
    [
        ("read_file", {"path": ".env"}),
        ("read_file", {"path": "config/prod.pem"}),
        ("write_file", {"path": ".env", "content": "X=1"}),
        ("write_file", {"path": "id_rsa", "content": "key"}),
        ("run_shell", {"command": "cat .env"}),
        ("run_shell", {"command": "type credentials.json"}),
        ("run_shell", {"command": "echo $OPENAI_API_KEY"}),
        ("run_shell", {"command": "netsh advfirewall set allprofiles state off"}),
        ("delete_everything", {}),
    ],
)
def test_r3_is_always_refused(tool, arguments):
    decision = classify(tool, arguments)
    assert decision.risk_level == RiskLevel.R3
    assert decision.action == "refuse"


# --- registry guards ---------------------------------------------------------------------

def test_read_and_write_refuse_secret_files(context, workspace):
    (workspace / ".env").write_text("OPENAI_API_KEY=sk-secret\n", encoding="utf-8")
    with pytest.raises(ToolError, match="secret"):
        read_file(context, ".env")
    with pytest.raises(ToolError, match="secret"):
        write_file(context, ".env", "X=1")


def test_search_code_skips_secret_files(context, workspace):
    (workspace / ".env").write_text("needle_secret_value\n", encoding="utf-8")
    (workspace / "code.py").write_text("x = 'needle_secret_value'\n", encoding="utf-8")

    results = search_code(context, "needle_secret_value")

    assert "code.py" in results
    assert ".env" not in results


def test_shell_environment_scrubs_secrets(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-secret")
    monkeypatch.setenv("MY_SERVICE_TOKEN", "tok-secret")
    monkeypatch.setenv("NORMAL_SETTING", "keepme")

    env = shell_environment()

    assert "OPENAI_API_KEY" not in env
    assert "ANTHROPIC_API_KEY" not in env
    assert "MY_SERVICE_TOKEN" not in env
    assert env["NORMAL_SETTING"] == "keepme"
    assert "PATH" in env


# --- agent integration -------------------------------------------------------------------

async def test_agent_refuses_secret_read_without_prompting(scripted_llm, workspace):
    seen = []
    scripted_llm(
        [
            tool_call_message("read_file", path=".env"),
            final_message("Refused."),
        ]
    )
    agent = FridayAgent(approval_fn=approver(True, log=seen))

    answer = await agent.chat("read .env")

    assert "refused" in agent.tool_events[0]["output"].lower()
    assert seen == []  # R3 never reaches the approval channel
    assert answer == "Refused."


async def test_r2_passes_risk_level_to_approver(scripted_llm, workspace, state):
    seen = []
    scripted_llm(
        [
            tool_call_message("run_shell", command="echo friday"),
            final_message("Ran it."),
        ]
    )
    agent = FridayAgent(approval_fn=approver(True, log=seen))

    await agent.chat("run echo")

    assert seen == [("run_shell", {"command": "echo friday"}, "R2")]
    assert "exit_code=0" in agent.tool_events[0]["output"]


async def test_approved_write_is_audited_with_content_redacted(scripted_llm, workspace, state):
    scripted_llm(
        [
            tool_call_message("write_file", path="notes.txt", content="UNIQUE_BODY_12345"),
            final_message("Wrote it."),
        ]
    )
    agent = FridayAgent(approval_fn=approver(True))

    await agent.chat("write notes")

    assert (workspace / "notes.txt").read_text() == "UNIQUE_BODY_12345"
    audit_text = state.audit_log.path.read_text(encoding="utf-8")
    assert "UNIQUE_BODY_12345" not in audit_text
    entries = state.audit_log.read_entries()
    assert [e["decision"] for e in entries] == ["approved", "approved"]
    assert entries[0]["arguments"]["content"]["_redacted"] is True
    assert "sha256" in entries[0]["arguments"]["content"]
    assert entries[1]["status"] == "executed"


async def test_audit_failure_blocks_approved_write(scripted_llm, workspace, state, monkeypatch):
    monkeypatch.setattr(state.audit_log, "append", lambda entry: False)
    scripted_llm(
        [
            tool_call_message("write_file", path="notes.txt", content="hello"),
            final_message("Blocked."),
        ]
    )
    agent = FridayAgent(approval_fn=approver(True))

    await agent.chat("write notes")

    assert not (workspace / "notes.txt").exists()
    assert "audit log unavailable" in agent.tool_events[0]["output"]
