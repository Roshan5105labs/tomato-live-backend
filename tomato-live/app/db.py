from sqlalchemy import create_engine, text
from sqlalchemy.orm import DeclarativeBase, sessionmaker
from app.config import DATABASE_URL

class Base(DeclarativeBase):
    pass

engine = create_engine(DATABASE_URL, pool_pre_ping=True, pool_size=8, max_overflow=12)
Session = sessionmaker(engine, expire_on_commit=False)

def init_db():
    from app import models
    with engine.begin() as connection:
        connection.execute(text("SELECT pg_advisory_xact_lock(72358411)"))
        Base.metadata.create_all(connection)
