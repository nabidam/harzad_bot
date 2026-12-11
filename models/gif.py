from sqlalchemy import (
    BigInteger,
    Column,
    ForeignKey,
    Index,
    Integer,
    String,
    TIMESTAMP,
    Text,
    UniqueConstraint,
    text,
)

from connectors.db import Base


class Gif(Base):
    """One delivered X/Twitter GIF (plan 003 §4.3).

    Metadata only — the MP4 is staged, sent, and deleted; the Telegram
    `file_id` and the message refs persist. A tweet contributes one row
    per media index (`media_index`), unique per user. `pack_id` is NULL
    for the implicit **Unsorted** bucket; deleting a pack cascades its
    GIFs.
    """

    __tablename__ = "gifs"
    __table_args__ = (
        UniqueConstraint("tg_id", "tweet_id", "media_index"),
        Index("ix_gifs_tg_pack_added", "tg_id", "pack_id", "id"),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    tg_id = Column(Integer, nullable=False)
    pack_id = Column(
        BigInteger, ForeignKey("gif_packs.id", ondelete="CASCADE"),
        nullable=True,
    )
    tweet_id = Column(String(20), nullable=False)
    media_index = Column(Integer, nullable=False, default=0,
                         server_default=text("0"))
    tweet_url = Column(Text, nullable=False)
    author = Column(String(120), nullable=False, default="",
                    server_default=text("''"))
    file_id = Column(Text, nullable=True)
    width = Column(Integer, nullable=True)
    height = Column(Integer, nullable=True)
    duration_sec = Column(Integer, nullable=True)
    chat_id = Column(BigInteger, nullable=True)
    message_id = Column(BigInteger, nullable=True)
    added_on = Column(TIMESTAMP, nullable=False, server_default=text("CURRENT_TIMESTAMP"))
