"""Test configuration.

`app.core.config` builds `model_settings` at import time from the JSON file named by
MODEL_CONFIG_PATH, and `ModelSettings.workspace` has no default. So a test model config is
written and pinned here before anything imports the package. An explicit env var also wins
over a developer's local `.env` (load_dotenv never overrides), which keeps CI and a working
machine on identical settings.

Every test also gets its own ModelStateManager with a throwaway SQLite DB and its own
soul.md / procedures.md paths, so no test ever touches the real memory files or another
test's rows.
"""

import json
import os
import shutil
import subprocess
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="friday-tests-"))
_WORKSPACE = _TMP / "workspace"
_WORKSPACE.mkdir()

_MODEL_CONFIG = _TMP / "model_config.json"
_MODEL_CONFIG.write_text(json.dumps({
    "workspace": str(_WORKSPACE),
    "ollama_base_url": "http://127.0.0.1:11434",
    "ollama_model": "test-model",
    "approval_timeout_seconds": 2,
    "max_tool_iterations": 6,
}))

os.environ["MODEL_CONFIG_PATH"] = str(_MODEL_CONFIG)
# Fallback only: the autouse `state` fixture gives each test its own DB
os.environ["DB_URL"] = f"sqlite:///{_TMP / 'unused.db'}"

import pytest  # noqa: E402
from sqlalchemy import func, select  # noqa: E402

from app.llm.keys.store import InMemoryKeyStore  # noqa: E402
from app.llm.memory import manager as memory_module  # noqa: E402
from app.llm.memory.manager import MemoryManager  # noqa: E402
from app.llm.providers.base import Response, ToolCall  # noqa: E402
from app.llm.state import state_manager as state_module  # noqa: E402
from app.llm.state.state_manager import ModelStateManager  # noqa: E402
from app.services.audit import AuditLog  # noqa: E402
from app.tools.registry import ToolContext  # noqa: E402


class FakeLLM:
    """Stands in for an LLMProvider so tests never need a running model."""

    name = "fake"

    def __init__(self, responses=None, model="test-model"):
        self.base_url = "http://127.0.0.1:11434"
        self.model = model
        self.responses = list(responses or [])
        self.calls = []

    async def chat(self, messages, tools=None):
        self.calls.append(messages)
        if not self.responses:
            return final_message("(script exhausted)")
        return self.responses.pop(0)

    async def health(self):
        return {"models": [{"name": self.model}]}


def tool_call_message(name, **arguments):
    """An assistant turn that asks for one tool call."""
    return Response(
        text="",
        tool_calls=[ToolCall(id=f"call_{name}", name=name, arguments=arguments)],
    )


def final_message(text):
    """An assistant turn with no tool calls, which ends the agent loop."""
    return Response(text=text)


def count(memory: MemoryManager, model) -> int:
    """Number of rows in `model`'s table."""
    with memory.SessionLocal() as session:
        return session.scalar(select(func.count()).select_from(model))


class Clock:
    """A controllable replacement for schema.now() as seen by the memory manager."""

    def __init__(self, start: datetime):
        self.current = start

    def __call__(self) -> datetime:
        return self.current

    def advance(self, **delta) -> None:
        self.current += timedelta(**delta)


@pytest.fixture(autouse=True)
def memory_paths(tmp_path_factory, monkeypatch):
    """Point soul.md / procedures.md at a temp dir (the manager reads these module globals per call)."""
    directory = tmp_path_factory.mktemp("memory")
    monkeypatch.setattr(memory_module, "SOUL_PATH", directory / "soul.md")
    monkeypatch.setattr(memory_module, "PROCEDURES_PATH", directory / "procedures.md")
    return directory


@pytest.fixture
def memory(memory_paths, state):
    """A MemoryManager on its own throwaway SQLite file, starting with no soul.md / procedures.md.

    Depends on `state` so the autouse state manager's init_memory has already run; its files are
    removed here so file-creation tests start from a clean directory.
    """
    memory_module.SOUL_PATH.unlink(missing_ok=True)
    memory_module.PROCEDURES_PATH.unlink(missing_ok=True)
    manager = MemoryManager(db_url=f"sqlite:///{memory_paths / 'memory.db'}")
    yield manager
    manager.stop_periodic_prune()
    manager.engine.dispose()


@pytest.fixture(autouse=True)
def state(memory_paths, monkeypatch):
    """The process-wide ModelStateManager, replaced per test so agents, routes and tests share it."""
    config_path = memory_paths / "model_config.json"
    shutil.copy(_MODEL_CONFIG, config_path)  # update_client_params() saves to it

    memory = MemoryManager(db_url=f"sqlite:///{memory_paths / 'state.db'}")
    manager = ModelStateManager(
        config_path=config_path,
        memory=memory,
        key_store=InMemoryKeyStore(),
        audit_log=AuditLog(memory_paths / "audit.jsonl"),
    )
    monkeypatch.setattr(state_module, "_state_manager", manager)

    yield manager

    manager.shutdown()
    memory.engine.dispose()


@pytest.fixture
def clock(monkeypatch):
    """Freeze the memory manager's clock at a known time; tests move it with clock.advance(days=...)."""
    fake = Clock(datetime(2026, 1, 10, 12, 0, 0))
    monkeypatch.setattr(memory_module, "now", fake)
    return fake


@pytest.fixture
def workspace(tmp_path, state, monkeypatch):
    """An isolated workspace that both ToolContext and the model config point at."""
    monkeypatch.setattr(state.config, "workspace", tmp_path)
    return tmp_path


@pytest.fixture
def context(workspace):
    return ToolContext(
        workspace=workspace, max_file_bytes=1000, shell_timeout_seconds=10
    )


@pytest.fixture
def git_workspace(workspace):
    """A workspace that is a git repo with one committed file."""
    identity = [
        "-c", "user.email=tests@example.invalid",
        "-c", "user.name=FRIDAY tests",
        "-c", "commit.gpgsign=false",
    ]
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=workspace, check=True)
    (workspace / "tracked.txt").write_text("original\n", encoding="utf-8")
    subprocess.run([*identity[:0], "git", "add", "-A"], cwd=workspace, check=True)
    subprocess.run(
        ["git", *identity, "commit", "-qm", "initial"], cwd=workspace, check=True
    )
    return workspace


@pytest.fixture
def scripted_llm(state, monkeypatch):
    """Install a FakeLLM as the state manager's client (agents read it via `agent.llm`).

    Returns a factory so each test scripts its own model turns.
    """

    def install(responses):
        fake = FakeLLM(responses=responses)
        monkeypatch.setattr(state, "client", fake)
        return fake

    return install
