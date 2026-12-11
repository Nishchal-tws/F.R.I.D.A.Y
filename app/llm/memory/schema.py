import uuid
from datetime import datetime, date
from sqlalchemy import String, ForeignKey
from sqlalchemy.orm import Mapped, mapped_column, relationship
from app.llm.memory.base import Base

def new_id() -> str:
    return str(uuid.uuid4())

# Single clock for all memory tables: Python's local time, never the database's.
# (SQLite's CURRENT_TIMESTAMP is UTC, which disagrees with local dates around midnight.)
def now() -> datetime:
    return datetime.now()

def today() -> date:
    return now().date()

class EpisodicMemory(Base):
    
    __tablename__ = "EpisodicMemory"
    
    id: Mapped[str] = mapped_column(String(100), primary_key=True, default = new_id)
    day: Mapped[date] = mapped_column(unique = True, default = today)
    summary: Mapped[str | None]
    ttl : Mapped[int] = mapped_column(default = 30)
    
    working_memories: Mapped[list["WorkingMemory"]] = relationship(
        back_populates="episode",
        order_by="WorkingMemory.timestamp",
    )
    
    score: Mapped[float]
    importance: Mapped[float]
    access_count: Mapped[int] = mapped_column(default = 1)
    last_accessed: Mapped[datetime] = mapped_column(default=now)
    stability: Mapped[float]
    
    def __repr__(self) -> str:
        return f"<Episode day = {self.day} summary = {self.summary!r}>"

class WorkingMemory(Base):
    
    __tablename__ = "WorkingMemory"
    
    id: Mapped[str] = mapped_column(String(100), primary_key=True, default = new_id)
    timestamp: Mapped[datetime] = mapped_column(default = now)
    keywords: Mapped[str | None]
    user_prompt: Mapped[str]
    llm_output: Mapped[str | None]
    episode_id: Mapped[str | None] = mapped_column(
        String(100), ForeignKey("EpisodicMemory.id"), index=True
    )
    ttl: Mapped[int] = mapped_column(default = 7)
    
    score: Mapped[float]
    importance: Mapped[float]
    access_count: Mapped[int] = mapped_column(default = 1)
    last_accessed: Mapped[datetime] = mapped_column(default=now)
    
    episode: Mapped["EpisodicMemory | None"] = relationship(
        back_populates="working_memories"
    )