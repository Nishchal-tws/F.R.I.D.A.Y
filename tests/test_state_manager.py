"""ModelStateManager: the hub between the Ollama client, long-term memory and the agent."""

import json

import pytest

from app.llm.client import OllamaClient
from app.llm.memory import manager as memory_module
from app.llm.memory.schema import WorkingMemory
from app.llm.state import state_manager as state_module
from app.services.agent import FridayAgent


# --- wiring ------------------------------------------------------------------------------

def test_init_memory_creates_the_context_files_and_starts_the_purge_loop(state):
    assert memory_module.SOUL_PATH.exists()
    assert memory_module.PROCEDURES_PATH.exists()
    assert state.memory._prune_thread is not None and state.memory._prune_thread.is_alive()


def test_init_memory_tolerates_existing_files(state):
    """Every start after the first finds the files already there."""
    assert state.init_memory(state.memory) is state.memory


def test_agents_share_the_process_wide_state_manager(state):
    assert state_module.get_state_manager() is state
    assert FridayAgent().state is state


def test_update_memory_stores_the_exchange(state):
    id = state.update_memory("what is FRIDAY?", "Your assistant.", keywords=["friday"])

    with state.memory.SessionLocal() as session:
        row = session.get(WorkingMemory, id)
        assert (row.user_prompt, row.llm_output, row.keywords) == (
            "what is FRIDAY?", "Your assistant.", "friday"
        )


# --- trim_context ------------------------------------------------------------------------

@pytest.fixture
def tiny_context(state, monkeypatch):
    """num_ctx 100 with uncapped output -> 25 tokens reserved, a 75-token prompt budget."""
    monkeypatch.setattr(state.config, "num_ctx", 100)
    monkeypatch.setattr(state.config, "num_predict", -1)


def msg(role, chars):
    return {"role": role, "content": "x" * chars}


def test_a_prompt_within_budget_is_returned_unchanged(state, tiny_context):
    messages = [msg("system", 10), msg("user", 20), msg("assistant", 20)]

    assert state.trim_context(messages) == messages


def test_the_oldest_messages_are_dropped_first(state, tiny_context):
    system, old_q, old_a, new_q = msg("system", 1), msg("user", 200), msg("assistant", 200), msg("user", 40)

    trimmed = state.trim_context([system, old_q, old_a, new_q])

    # Dropping old_q alone fits the budget, but old_a would then open the history
    # without its question, so it goes too.
    assert trimmed == [system, new_q]


def test_trimming_never_modifies_the_callers_list(state, tiny_context):
    messages = [msg("system", 1), msg("user", 400), msg("assistant", 400), msg("user", 10)]
    snapshot = list(messages)

    state.trim_context(messages)

    assert messages == snapshot


def test_the_system_prompt_and_newest_message_always_survive(state, tiny_context):
    system, huge = msg("system", 1), msg("user", 5000)

    assert state.trim_context([system, msg("user", 10), msg("assistant", 10), huge]) == [system, huge]


def test_a_capped_num_predict_is_what_gets_reserved(state, monkeypatch):
    monkeypatch.setattr(state.config, "num_ctx", 100)
    monkeypatch.setattr(state.config, "num_predict", 60)  # budget 40 tokens

    trimmed = state.trim_context([msg("user", 80), msg("assistant", 80), msg("user", 80)])

    assert trimmed == [msg("user", 80)]


# --- update_client_params ----------------------------------------------------------------

def test_updating_params_swaps_the_client_and_saves_the_config(state):
    old_client = state.client

    state.update_client_params(temperature=0.2, num_ctx=4096)

    assert state.config.temperature == 0.2
    assert state.client is not old_client
    assert isinstance(state.client, OllamaClient)
    assert state.client.settings.num_ctx == 4096
    saved = json.loads(open(state.config_path, encoding="utf-8").read())
    assert saved["temperature"] == 0.2


def test_an_unknown_param_is_rejected(state):
    with pytest.raises(ValueError, match="Unknown model settings"):
        state.update_client_params(temprature=0.2)


def test_a_remote_endpoint_is_refused_and_nothing_changes(state):
    """The local-only guard runs before the swap, so a bad update leaves the old config in place."""
    config, client = state.config, state.client
    saved_before = open(state.config_path, encoding="utf-8").read()

    with pytest.raises(RuntimeError, match="local-only"):
        state.update_client_params(ollama_base_url="https://api.example.com")

    assert state.config is config
    assert state.client is client
    assert open(state.config_path, encoding="utf-8").read() == saved_before


def test_the_agent_sees_a_swapped_client_immediately(state):
    agent = FridayAgent()

    state.update_client_params(temperature=0.3)

    assert agent.llm is state.client


def test_a_missing_config_file_falls_back_to_defaults(memory, memory_paths):
    fallback = state_module.ModelStateManager(
        config_path=memory_paths / "does-not-exist.json", memory=memory
    )
    try:
        assert fallback.config.ollama_model == "test-model"  # from the global settings sources
    finally:
        fallback.shutdown()
