"""MemoryManager: scoring, TTL countdown, promotion working -> episodic -> soul.md, and the purge loop.

Time-dependent tests use the `clock` fixture, which freezes the manager's `now()` and lets a
test jump forward by days instead of waiting.
"""

import math
import threading
from datetime import timedelta

import pytest
from conftest import count

from app.llm.memory import manager as memory_module
from app.llm.memory.schema import EpisodicMemory, WorkingMemory


def get(memory, model, id):
    """Load one row; expire_on_commit means we read inside a session."""
    with memory.SessionLocal() as session:
        row = session.get(model, id)
        session.expunge(row)  # attributes are already loaded, so it stays readable after close
        return row


def working_ids_by_rank(memory):
    with memory.SessionLocal.begin() as session:
        return [row.id for row in memory._rescore(session)]


# --- add ---------------------------------------------------------------------------------

def test_adding_working_memory_creates_todays_episode_and_links_it(memory, clock):
    first = memory.add_to_working_mem("hello", "hi", keywords=["greeting"], importance=0.5)
    second = memory.add_to_working_mem("again", "yo")

    a, b = get(memory, WorkingMemory, first), get(memory, WorkingMemory, second)
    assert count(memory, EpisodicMemory) == 1
    assert a.episode_id == b.episode_id is not None
    assert a.keywords == "greeting"

    episode = get(memory, EpisodicMemory, a.episode_id)
    assert episode.day == clock().date()


def test_a_new_working_memory_starts_with_full_ttl_and_a_fresh_score(memory, clock):
    row = get(memory, WorkingMemory, memory.add_to_working_mem("q", "a", importance=0.5))

    assert row.ttl == memory_module.memory_settings.working_ttl_days
    assert row.access_count == 1
    assert row.last_accessed == row.timestamp == clock()
    # rank 0 (p = 1), one access (f = 0.2): 0.5 * (0.7 + 0.06)
    assert row.score == pytest.approx(0.5 * 0.76)


def test_a_new_episode_scores_its_importance(memory, clock):
    ep = get(memory, EpisodicMemory, memory.add_to_episodic_mem(day=clock().date(), importance=0.8))

    assert ep.score == pytest.approx(0.8)  # R = 1 at creation
    assert ep.stability == memory_module.memory_settings.episodic_initial_stability
    assert ep.ttl == memory_module.memory_settings.episodic_ttl_days


def test_add_to_episodic_mem_accepts_a_datetime_for_day(memory, clock):
    ep = get(memory, EpisodicMemory, memory.add_to_episodic_mem(day=clock(), importance=0.5))

    assert ep.day == clock().date()


# --- update ------------------------------------------------------------------------------

def test_using_a_working_memory_counts_it_blends_importance_and_refreshes_ttl(memory, clock):
    id = memory.add_to_working_mem("q", "a", importance=0.5)
    clock.advance(days=3)

    memory.update_working_mem(id, importance=1.0)

    row = get(memory, WorkingMemory, id)
    assert row.access_count == 2
    assert row.importance == pytest.approx(0.7 * 0.5 + 0.3 * 1.0)
    assert row.last_accessed == clock()
    assert row.ttl == memory_module.memory_settings.working_ttl_days
    assert row.score == pytest.approx(0.65 * (0.7 + 0.3 * 2 / 5))


def test_using_an_episode_grows_its_stability(memory, clock):
    id = memory.add_to_episodic_mem(day=clock().date(), importance=1.0)

    memory.update_episodic_mem(id)
    memory.update_episodic_mem(id)

    ep = get(memory, EpisodicMemory, id)
    assert ep.access_count == 3
    assert ep.stability == pytest.approx(3.0 * 2 * 2)  # x (1 + importance) per use


def test_an_explicit_zero_importance_is_applied(memory, clock):
    """Regression: `if importance:` used to silently skip 0.0."""
    id = memory.add_to_episodic_mem(day=clock().date(), importance=0.5)

    memory.update_episodic_mem(id, importance=0.0)

    assert get(memory, EpisodicMemory, id).importance == pytest.approx(0.35)


@pytest.mark.parametrize("method", ["update_working_mem", "update_episodic_mem"])
def test_updating_a_missing_memory_raises(memory, method):
    with pytest.raises(KeyError):
        getattr(memory, method)("no-such-id")


# --- score / ttl -------------------------------------------------------------------------

def test_episodic_score_follows_the_forgetting_curve(memory, clock):
    id = memory.add_to_episodic_mem(day=clock().date(), importance=0.8)
    clock.advance(days=3)  # exactly one stability period

    memory.score_mem()

    assert get(memory, EpisodicMemory, id).score == pytest.approx(0.8 * math.exp(-1))


def test_ttl_counts_down_from_last_use(memory, clock):
    w = memory.add_to_working_mem("q", "a")
    e = get(memory, WorkingMemory, w).episode_id
    clock.advance(days=3)

    memory.score_mem()

    assert get(memory, WorkingMemory, w).ttl == 7 - 3
    assert get(memory, EpisodicMemory, e).ttl == 30 - 3


def test_ttl_never_goes_negative(memory, clock):
    w = memory.add_to_working_mem("q", "a")
    clock.advance(days=100)

    memory.score_mem()

    assert get(memory, WorkingMemory, w).ttl == 0


def test_the_window_ranks_by_last_use(memory, clock):
    older = memory.add_to_working_mem("older", "a")
    clock.advance(minutes=1)
    newer = memory.add_to_working_mem("newer", "b")
    assert working_ids_by_rank(memory) == [newer, older]

    clock.advance(minutes=1)
    memory.update_working_mem(older)  # using it moves it back to the front

    assert working_ids_by_rank(memory) == [older, newer]


# --- prune: working -> episodic ----------------------------------------------------------

def test_expired_working_memories_are_promoted_or_dropped_by_worth(memory, clock):
    keep = memory.add_to_working_mem("remember I prefer tabs", "Noted.", importance=0.9)
    memory.add_to_working_mem("what is 2+2", "4", importance=0.2)
    episode_id = get(memory, WorkingMemory, keep).episode_id
    clock.advance(days=8)  # past the 7-day working ttl, well inside the 30-day episodic one

    stats = memory.prune_mem()

    assert stats["working_promoted"] == 1
    assert stats["working_deleted"] == 1
    assert count(memory, WorkingMemory) == 0

    summary = get(memory, EpisodicMemory, episode_id).summary
    assert "I prefer tabs" in summary
    assert "2+2" not in summary


def test_memories_pushed_out_of_the_window_are_evicted(memory, clock, monkeypatch):
    monkeypatch.setattr(memory_module.memory_settings, "working_window_size", 2)
    for prompt in ("first", "second", "third"):
        memory.add_to_working_mem(prompt, "ok")
        clock.advance(minutes=1)

    stats = memory.prune_mem()

    assert stats["working_deleted"] == 1
    with memory.SessionLocal() as session:
        prompts = {row.user_prompt for row in session.query(WorkingMemory)}
    assert prompts == {"second", "third"}


def test_memories_inside_the_window_are_kept(memory, clock):
    memory.add_to_working_mem("q", "a")
    clock.advance(days=2)

    stats = memory.prune_mem()

    assert stats["working_deleted"] == stats["working_promoted"] == 0
    assert count(memory, WorkingMemory) == 1


# --- prune: episodic -> soul.md ----------------------------------------------------------

def test_well_rehearsed_episodes_reach_soul_and_forgotten_ones_are_dropped(memory, clock):
    strong = memory.add_to_episodic_mem(
        day=clock().date(), summary="Prefers small reversible commits", importance=1.0
    )
    for _ in range(6):  # stability 3 -> 192 days
        memory.update_episodic_mem(strong)
    memory.add_to_episodic_mem(
        day=(clock() - timedelta(days=1)).date(), summary="Asked about the weather", importance=1.0
    )
    clock.advance(days=31)

    stats = memory.prune_mem()

    assert stats["episodic_to_soul"] == 1
    assert stats["episodic_deleted"] == 1
    assert count(memory, EpisodicMemory) == 0

    soul = memory_module.SOUL_PATH.read_text(encoding="utf-8")
    assert "Prefers small reversible commits" in soul
    assert "weather" not in soul


def test_an_expired_episode_without_a_summary_is_not_written_to_soul(memory, clock):
    id = memory.add_to_episodic_mem(day=clock().date(), importance=1.0)
    for _ in range(6):
        memory.update_episodic_mem(id)
    clock.advance(days=31)

    stats = memory.prune_mem()

    assert stats["episodic_deleted"] == 1
    assert not memory_module.SOUL_PATH.exists()


def test_todays_episode_is_never_purged(memory, clock):
    id = memory.add_to_episodic_mem(day=clock().date(), summary="today", importance=0.1)
    with memory.SessionLocal.begin() as session:
        session.get(EpisodicMemory, id).last_accessed = clock() - timedelta(days=40)

    memory.prune_mem()

    assert count(memory, EpisodicMemory) == 1


def test_an_episode_still_referenced_by_working_memory_is_deferred(memory, clock):
    w = memory.add_to_working_mem("q", "a")
    clock.advance(days=31)
    memory.update_working_mem(w)  # kept alive by recent use, while its episode expired

    stats = memory.prune_mem()

    assert stats["episodic_deferred"] == 1
    assert count(memory, EpisodicMemory) == 1
    assert count(memory, WorkingMemory) == 1


# --- files -------------------------------------------------------------------------------

def test_procedure_and_soul_files_are_created_once(memory):
    procedures, soul = memory.create_procedure_and_soul()

    assert procedures.exists() and soul.exists()
    with pytest.raises(FileExistsError):
        memory.create_procedure_and_soul()


def test_soul_and_procedures_are_redirected_away_from_the_source_tree(memory_paths):
    """Guard for the test setup itself: nothing here may write to app/llm/memory/."""
    assert memory_module.SOUL_PATH.parent == memory_paths
    assert memory_module.PROCEDURES_PATH.parent == memory_paths


# --- periodic purge ----------------------------------------------------------------------

def test_periodic_prune_keeps_running_after_a_failure(memory, monkeypatch):
    calls = []
    second_run = threading.Event()

    def flaky():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("boom")
        second_run.set()

    monkeypatch.setattr(memory, "prune_mem", flaky)
    memory.start_periodic_prune(interval_seconds=0.01)

    assert second_run.wait(timeout=2)
    memory.stop_periodic_prune()
    assert memory._prune_thread is None


def test_starting_the_purge_loop_twice_is_a_no_op(memory):
    memory.start_periodic_prune(interval_seconds=60)
    thread = memory._prune_thread

    memory.start_periodic_prune(interval_seconds=60)

    assert memory._prune_thread is thread
    memory.stop_periodic_prune()


def test_the_purge_loop_runs_a_real_prune_on_its_own_thread(memory, monkeypatch):
    """SQLite connections are per-thread; the real prune must work from the background thread."""
    memory.add_to_working_mem("q", "a")
    results = []
    ran = threading.Event()
    real_prune = memory.prune_mem

    def observed():
        results.append(real_prune())
        ran.set()

    monkeypatch.setattr(memory, "prune_mem", observed)
    memory.start_periodic_prune(interval_seconds=0.01)

    assert ran.wait(timeout=2)
    memory.stop_periodic_prune()
    assert results[0]["working_deleted"] == 0
