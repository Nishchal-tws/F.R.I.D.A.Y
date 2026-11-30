from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlite3 import Connection as SQLite3Connection
from base import Base
class MemoryManager:
    def __init__(self, db_url: str = DB_URL, echo: bool = False):
        
        self.db = self.init_session_memory(db_url=db_url, echo=echo)
    
    def init_session_memory(self, db_url, echo):
        
        self.engine = create_engine(db_url, echo = echo)
        
        @event.listens_for(self.engine, "connect")
        def _set_sqlite_pragma(dbapi_connection, connection_record):
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON;")
            cursor.close()
            
        Base.metadata.create_all(bind = self.engine)
        
        self.SessionLocal = sessionmaker(bind = self.engine)
        
        return self.SessionLocal 
    
    
    def add_to_working_mem(self,):
        pass
    
    def prune_mem(self,):
        pass
    
    def group_similar_entries(self,):
        pass
    
    def add_to_episodic_mem(self, ):
        pass
    
    def write_procedure_and_soul(self,):
        """
        write md files for procedure and soul which will be a constant context file for every chat and storing procedures of successes and failures 
        in procedures.MD and behaviours in soul.md saved in this directory"""
        
        
        
        pass
    
    

