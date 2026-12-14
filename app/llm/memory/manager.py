import logging
import math
import threading
from datetime import date, datetime
from pathlib import Path

from sqlalchemy import create_engine, event, select, func
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import memory_settings
from app.llm.memory.base import Base
# Importing the models registers their tables on Base.metadata so create_all() builds them
from app.llm.memory.schema import EpisodicMemory, WorkingMemory, now

MEMORY_DIR = Path(__file__).parent
PROCEDURES_PATH = MEMORY_DIR / "procedures.md"
SOUL_PATH = MEMORY_DIR / "soul.md"

logger = logging.getLogger(__name__)


class MemoryManager:
    def __init__(self, db_url: str = memory_settings.db_url, echo: bool = memory_settings.db_echo):

        self.init_session_memory(db_url=db_url, echo=echo)

        # Background prune thread, started by start_periodic_prune()
        self._stop_prune = threading.Event()
        self._prune_thread: threading.Thread | None = None

    def init_session_memory(self, db_url, echo):

        self.engine = create_engine(db_url, echo = echo)

        if self.engine.dialect.name == "sqlite":
            @event.listens_for(self.engine, "connect")
            def _set_sqlite_pragma(dbapi_connection, connection_record):
                cursor = dbapi_connection.cursor()
                cursor.execute("PRAGMA foreign_keys=ON;")
                cursor.close()

        Base.metadata.create_all(bind = self.engine)

        self.SessionLocal = sessionmaker(bind = self.engine)

        return self.SessionLocal

    def _working_score(
        self,
        access_count: int,
        rank: int = 0,
        N: int = memory_settings.working_window_size,
        importance: float = 0.5) -> float:

        p = max(0, 1 - (rank / N))
        f = min(access_count, 5) / 5

        score = importance * (0.7 * p + 0.3 * f)

        return score

    def _episodic_score(
        self,
        now: datetime,
        last_accessed: datetime,
        stability: float = memory_settings.episodic_initial_stability,
        importance: float = 0.5) -> float:

        day_since_last_access = (now - last_accessed).total_seconds() / 86400
        R = math.exp( -day_since_last_access / stability)

        score = importance * R

        return score

    def _remaining_ttl(self, base_days: int, last_accessed: datetime, at: datetime | None = None) -> int:

        elapsed = ((at or now()) - last_accessed).days
        return max(0, base_days - elapsed)

    def add_to_working_mem(
        self,
        user_prompt: str,
        llm_output: str | None = None,
        keywords: list[str] | None = None,
        importance: float = 0.5) -> str:

        # Read the clock once so the entry's timestamp and its episode's day can never disagree
        timestamp = now()

        # begin() commits on success and rolls back on any exception: one transaction for everything
        with self.SessionLocal.begin() as session:

            episode = session.scalar(
                select(EpisodicMemory).where(EpisodicMemory.day == timestamp.date())
            )

            score = self._working_score(
                access_count=1,
                importance=importance,
            )

            if episode is None:
                episode_id = self.add_to_episodic_mem(
                    day = timestamp.date(),
                    session = session,
                    importance=importance)
            else:
                episode_id = episode.id

            entry = WorkingMemory(
                timestamp = timestamp,
                last_accessed = timestamp,
                user_prompt = user_prompt,
                llm_output = llm_output,
                keywords = ",".join(keywords) if keywords else None,
                episode_id = episode_id,
                score=score,
                importance=importance,
                ttl = memory_settings.working_ttl_days,
            )

            session.add(entry)
            session.flush()  # runs the INSERT so the id default is filled in
            return entry.id

    def add_to_episodic_mem(
        self,
        day: date | None = None,
        summary: str | None = None,
        session: Session | None = None,
        importance: float = 0.5
        ) -> str:
        """
        Insert an episode. With `session`, it joins the caller's transaction and the caller commits.
        Without one, it opens and commits its own. `day` defaults to today (see schema.today).
        """
        if session is None:
            with self.SessionLocal.begin() as own_session:
                return self.add_to_episodic_mem(
                    importance=importance,
                    day = day,
                    summary = summary,
                    session = own_session)

        timestamp = now()
        stability = memory_settings.episodic_initial_stability

        # last_accessed == now, so R = 1 and the score starts at `importance`
        score = self._episodic_score(
            now=timestamp,
            last_accessed=timestamp,
            stability=stability,
            importance=importance
           )

        entry = EpisodicMemory(
            summary = summary,
            score=score,
            importance=importance,
            stability=stability,
            last_accessed=timestamp,
            ttl=memory_settings.episodic_ttl_days)

        if day is not None:  # leave it unset so the schema default applies; passing None would insert NULL
            entry.day = day.date() if isinstance(day, datetime) else day

        session.add(entry)
        session.flush()  # sends the INSERT inside the transaction, so entry.id is set, but doesn't commit
        return entry.id

    def update_working_mem(
        self,
        id: str,
        importance: float | None = None
    ) -> str:

        # Read the clock once so the entry's timestamp and its episode's day can never disagree
        timestamp = now()

        # begin() commits on success and rolls back on any exception: one transaction for everything
        with self.SessionLocal.begin() as session:

            entry = session.get(WorkingMemory, id)

            if entry is None:
                raise KeyError(f"WorkingMemory {id} not found.")

            entry.access_count += 1
            entry.last_accessed = timestamp
            entry.ttl = memory_settings.working_ttl_days

            if importance is not None: # blending averages
                entry.importance = 0.7 * entry.importance + 0.3 *  importance

            entry.score = self._working_score(
                rank=0,
                access_count=entry.access_count,
                importance=entry.importance,
            )

            return entry.id

    def update_episodic_mem(
        self,
        id: str,
        importance: float | None = None
        ) -> str:

        timestamp = now()

        with self.SessionLocal.begin() as session:
            ep = session.get(EpisodicMemory, id)

            if not ep:
                raise KeyError(f"EpisodicMemory {id} not found.")

            if importance is not None:  # `if importance:` would skip an explicit 0.0
                ep.importance = 0.7 * ep.importance + 0.3 * importance

            ep.access_count += 1
            ep.last_accessed = timestamp
            ep.ttl = memory_settings.episodic_ttl_days
            ep.stability *= (1 + ep.importance)

            ep.score = self._episodic_score(
                now = timestamp,
                last_accessed=ep.last_accessed,
                stability=ep.stability,
                importance=ep.importance
            )

            return ep.id

    def score_mem(self) -> None:
        """Recompute score and ttl for every row in both tables against one clock reading, and commit."""
        with self.SessionLocal.begin() as session:
            self._rescore(session)

    def _rescore(self, session: Session) -> list[WorkingMemory]:
        """
        score_mem's work inside the caller's transaction. Returns the working memories ranked
        newest-first (list index == rank), so prune_mem can apply the sliding window without
        querying again. The rows are only usable while `session` is open.
        """
        at = now()

        # Sliding window: rank by last use, so touching a memory moves it back to the front (LRU)
        ranked = session.scalars(
            select(WorkingMemory).order_by(WorkingMemory.last_accessed.desc(), WorkingMemory.id)
        ).all()
        for rank, row in enumerate(ranked):
            row.score = self._working_score(
                access_count=row.access_count, rank=rank, importance=row.importance
            )
            row.ttl = self._remaining_ttl(memory_settings.working_ttl_days, row.last_accessed, at)

        # Ebbinghaus: retention decays from the last use, slower for higher stability
        for ep in session.scalars(select(EpisodicMemory)):
            ep.score = self._episodic_score(
                now=at, last_accessed=ep.last_accessed,
                stability=ep.stability, importance=ep.importance,
            )
            ep.ttl = self._remaining_ttl(memory_settings.episodic_ttl_days, ep.last_accessed, at)

        return list(ranked)

    def prune_mem(self) -> dict[str, int]:
        """
        One purge pass, in one transaction:
          1. rescore everything (same as score_mem)
          2. working memories outside the window or with ttl 0 -> merged into their episode
             if worth keeping, then deleted
          3. episodes with ttl 0 -> appended to soul.md if their score is high, then deleted
        """
        stats = dict.fromkeys(
            ("working_promoted", "working_deleted",
             "episodic_to_soul", "episodic_deleted", "episodic_deferred"), 0)
        soul_entries: list[str] = []

        with self.SessionLocal.begin() as session:
            ranked = self._rescore(session)
            today = now().date()

            # 1. Working -> episodic
            for rank, row in enumerate(ranked):
                if rank < memory_settings.working_window_size and row.ttl > 0:
                    continue  # still inside the window

                # An evicted memory is by definition old, so its stored score is always low.
                # Judge it on what it was worth while fresh: same formula with the recency term reset.
                promotion_score = self._working_score(
                    access_count=row.access_count, rank=0, importance=row.importance
                )
                episode = row.episode
                if episode is not None and promotion_score >= memory_settings.working_promote_threshold:
                    line = self._format_working(row)
                    episode.summary = f"{episode.summary}\n{line}" if episode.summary else line
                    # An episode is as important as the most important memory merged into it
                    episode.importance = max(episode.importance, row.importance)
                    stats["working_promoted"] += 1
                else:
                    stats["working_deleted"] += 1
                session.delete(row)

            session.flush()  # apply the deletes so the child count below sees them

            # 2. Episodic -> soul.md
            for ep in session.scalars(select(EpisodicMemory)).all():
                if ep.ttl > 0 or ep.day == today:
                    continue  # not expired, and today's episode is never purged

                children = session.scalar(
                    select(func.count()).select_from(WorkingMemory)
                    .where(WorkingMemory.episode_id == ep.id)
                )
                if children:
                    # A working memory still points here (kept alive by recent use); try next run
                    stats["episodic_deferred"] += 1
                    continue

                if ep.summary and ep.score >= memory_settings.soul_threshold:
                    soul_entries.append(
                        f"## {ep.day.isoformat()} (score {ep.score:.2f})\n{ep.summary.strip()}\n"
                    )
                    stats["episodic_to_soul"] += 1
                else:
                    stats["episodic_deleted"] += 1
                session.delete(ep)

            # Write soul.md before the commit: if the commit then fails, the worst case is a
            # duplicate entry on the next run, never a memory that was deleted without being saved
            if soul_entries:
                self._append_to_soul(soul_entries)

        logger.info("Memory prune: %s", stats)
        return stats

    def start_periodic_prune(self, interval_seconds: float | None = None) -> None:
        """Run prune_mem() every `interval_seconds` on a daemon thread. Calling it twice is a no-op."""
        if self._prune_thread is not None and self._prune_thread.is_alive():
            return

        interval = interval_seconds or memory_settings.prune_interval_seconds
        self._stop_prune.clear()

        def _loop() -> None:
            # wait() returns True as soon as stop is requested, so shutdown never waits a full interval
            while not self._stop_prune.wait(interval):
                try:
                    self.prune_mem()
                except Exception:
                    # One failed pass must not kill the thread; the next run retries
                    logger.exception("Periodic memory prune failed")

        self._prune_thread = threading.Thread(target=_loop, name="memory-prune", daemon=True)
        self._prune_thread.start()

    def stop_periodic_prune(self, timeout: float = 5.0) -> None:
        self._stop_prune.set()
        if self._prune_thread is not None:
            self._prune_thread.join(timeout)
            self._prune_thread = None

    @staticmethod
    def _format_working(row: WorkingMemory, max_chars: int = 300) -> str:
        """One-line Q/A digest of a working memory for its episode summary. Swap for an LLM summary later."""
        def clip(text: str | None) -> str:
            text = " ".join((text or "").split())
            return text if len(text) <= max_chars else text[:max_chars - 1] + "…"

        return f"- Q: {clip(row.user_prompt)} → A: {clip(row.llm_output)}"

    @staticmethod
    def _append_to_soul(entries: list[str]) -> None:
        # "a" creates soul.md if it doesn't exist yet
        with open(SOUL_PATH, "a", encoding="utf-8") as f:
            for entry in entries:
                f.write(entry + "\n")

    def create_procedure_and_soul(self) -> tuple[Path, Path]:
        """
        Create empty procedures.md and soul.md in this directory. They hold the constant context
        for every chat: procedures.md stores procedures from successes and failures,
        soul.md stores behaviours.

        Raises FileExistsError if either file already exists; in that case neither is created.
        """
        existing = [p for p in (PROCEDURES_PATH, SOUL_PATH) if p.exists()]
        if existing:
            raise FileExistsError(
                f"File(s) already exist: {', '.join(str(p) for p in existing)}"
            )

        # "x" mode creates the file and also raises FileExistsError if it appeared in the meantime
        for path in (PROCEDURES_PATH, SOUL_PATH):
            with open(path, "x", encoding="utf-8"):
                pass

        return PROCEDURES_PATH, SOUL_PATH

    def group_similar_entries(self,):
        pass
