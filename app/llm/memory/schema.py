import uuid
from datetime import datetime, date
from sqlalchemy import String, ForeignKey, func
from sqlalchemy.orm import Mapped, mapped_column, relationship
from base import Base

def new_id() -> str:
    return str(uuid.uuid4())

class EpisodicMemory(Base):
    
    __tablename__ = "EpisodicMemory"
    
    id: Mapped[str] = mapped_column(String(100), primary_key=True, default = new_id)
    day: Mapped[date] = mapped_column(unique = True)
    summary: Mapped[str | None]
    
    working_memories: Mapped[list["WorkingMemory"]] = relationship(
        back_populates="episode",
        order_by="WorkingMemory.timestamp",
    )
    
    def __repr__(self) -> str:
        return f"<Episode day = {self.day} summary = {self.summary!r}>"

class WorkingMemory(Base):
    
    __tablename__ = "WorkingMemory"
    
    id: Mapped[str] = mapped_column(String(100), primary_key=True)
    timestamp: Mapped[datetime] = mapped_column(server_default = func.now())
    keywords: Mapped[str | None]
    user_prompt: Mapped[str]
    llm_output: Mapped[str | None]
    episode_id: Mapped[str | None] = mapped_column(
        String(100), ForeignKey("EpisodicMemory.id"), index=True
    )
    
    episode: Mapped["EpisodicMemory | None"] = relationship(
        back_populates="working_memories"
    )