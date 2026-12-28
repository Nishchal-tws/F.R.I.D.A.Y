"""Audit log: append/read roundtrip, redaction, output summary, failure handling."""

from app.services.audit import AuditLog, redact_arguments, summarize_output


def test_append_and_read_entries(tmp_path):
    log = AuditLog(tmp_path / "audit.jsonl")
    assert log.append({"tool": "git_status", "decision": "allowed"}) is True
    assert log.append({"tool": "write_file", "decision": "approved"}) is True

    entries = log.read_entries()
    assert [e["tool"] for e in entries] == ["git_status", "write_file"]
    assert all("ts" in e for e in entries)


def test_append_returns_false_when_path_is_blocked(tmp_path):
    blocker = tmp_path / "blocker"
    blocker.write_text("file, not a directory", encoding="utf-8")
    log = AuditLog(blocker / "audit.jsonl")
    assert log.append({"tool": "write_file"}) is False


def test_redact_write_file_content():
    redacted = redact_arguments("write_file", {"path": "a.txt", "content": "body-text-123"})
    assert redacted["path"] == "a.txt"
    assert redacted["content"]["_redacted"] is True
    assert "body-text-123" not in str(redacted)


def test_redact_sensitive_keys_and_secret_like_values():
    redacted = redact_arguments(
        "run_shell",
        {
            "command": "deploy --api_key=sk-ant-supersecret99 now",
            "api_key": "whatever",
            "nested": {"token": "abc", "note": "fine"},
        },
    )
    assert redacted["command"].find("supersecret99") == -1
    assert redacted["api_key"] == "***"
    assert redacted["nested"]["token"] == "***"
    assert redacted["nested"]["note"] == "fine"


def test_redact_truncates_long_strings():
    redacted = redact_arguments("run_shell", {"command": "x" * 5000})
    assert "truncated" in redacted["command"]
    assert len(redacted["command"]) < 1000


def test_summarize_output_extracts_exit_code():
    summary = summarize_output("exit_code=3\nsome output")
    assert summary["exit_code"] == 3
    assert summary["chars"] == len("exit_code=3\nsome output")
    assert len(summary["sha256"]) == 64
