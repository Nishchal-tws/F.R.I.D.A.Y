from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session, sessionmaker
from datetime import date
from pathlib import Path
from app.core.config import memory_settings
from app.llm.memory.base import Base
# Importing the models registers their tables on Base.metadata so create_all() builds them
from app.llm.memory.schema import EpisodicMemory, WorkingMemory, now


class MemoryManager:
    def __init__(self, db_url: str = memory_settings.db_url, echo: bool = memory_settings.db_echo):
        
        self.init_session_memory(db_url=db_url, echo=echo)
    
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
    
    
    def add_to_working_mem(
        self, 
        user_prompt: str,
        llm_output: str | None = None,
        keywords: list[str] | None = None) -> str:
        
        # Read the clock once so the entry's timestamp and its episode's day can never disagree
        timestamp = now()

        # begin() commits on success and rolls back on any exception: one transaction for everything
        with self.SessionLocal.begin() as session:

            episode = session.scalar(
                select(EpisodicMemory).where(EpisodicMemory.day == timestamp.date())
            )

            if episode is None:
                episode_id = self.add_to_episodic_mem(day = timestamp.date(), session = session)
            else:
                episode_id = episode.id

            entry = WorkingMemory(
                timestamp = timestamp,
                user_prompt = user_prompt,
                llm_output = llm_output,
                keywords = ",".join(keywords) if keywords else None,
                episode_id = episode_id
            )

            session.add(entry)
            session.flush()  # runs the INSERT so the id default is filled in
            return entry.id

    def add_to_episodic_mem(
        self,
        day: date | None = None,
        summary: str | None = None,
        session: Session | None = None,
        ) -> str:
        """
        Insert an episode. With `session`, it joins the caller's transaction and the caller commits.
        Without one, it opens and commits its own. `day` defaults to today (see schema.today).
        """
        if session is None:
            with self.SessionLocal.begin() as own_session:
                return self.add_to_episodic_mem(day = day, summary = summary, session = own_session)

        entry = EpisodicMemory(summary = summary)
        if day is not None:  # leave it unset so the schema default applies; passing None would insert NULL
            entry.day = day

        session.add(entry)
        session.flush()  # sends the INSERT inside the transaction, so entry.id is set, but doesn't commit
        return entry.id
            
    
    def create_procedure_and_soul(self) -> tuple[Path, Path]:
        """
        Create empty procedures.md and soul.md in this directory. They hold the constant context
        for every chat: procedures.md stores procedures from successes and failures,
        soul.md stores behaviours.

        Raises FileExistsError if either file already exists; in that case neither is created.
        """
        memory_dir = Path(__file__).parent
        procedures_path = memory_dir / "procedures.md"
        soul_path = memory_dir / "soul.md"

        existing = [p for p in (procedures_path, soul_path) if p.exists()]
        if existing:
            raise FileExistsError(
                f"File(s) already exist: {', '.join(str(p) for p in existing)}"
            )

        # "x" mode creates the file and also raises FileExistsError if it appeared in the meantime
        for path in (procedures_path, soul_path):
            with open(path, "x", encoding="utf-8"):
                pass

        return procedures_path, soul_path
    
    def prune_mem(self,):
        pass
    
    def group_similar_entries(self,):
        pass
    

