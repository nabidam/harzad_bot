from sqlalchemy import (
    BigInteger,
    Column,
    Index,
    Integer,
    String,
    TIMESTAMP,
    text,
)

from connectors.db import Base


class GifPack(Base):
    """A named collection of the user's X/Twitter GIFs (plan 003 §4.3).

    User-scoped; the name is unique per user case-insensitively —
    enforced as a unique index on (tg_id, lower(name)), the exact shape
    of models/tag.py / models/playlist.py: a unique CONSTRAINT cannot
    carry the lower(name) expression under SQLAlchemy 2.1's
    declarative. `updated_on` moves on every rename or membership
    change.
    """

    __tablename__ = "gif_packs"
    __table_args__ = (
        Index("uq_gif_packs_tg_lower_name", "tg_id", text("lower(name)"),
              unique=True),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    tg_id = Column(Integer, nullable=False)
    name = Column(String(40), nullable=False)
    created_on = Column(TIMESTAMP, nullable=False, server_default=text("CURRENT_TIMESTAMP"))
    updated_on = Column(TIMESTAMP, nullable=True)
