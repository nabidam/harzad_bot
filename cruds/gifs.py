"""Per-user X/Twitter GIF packs (plan 003 §4.3).

Every query is scoped by `tg_id`: a callback can only ever resolve rows
of the user who tapped it. A pack is a named collection; a GIF belongs to
at most one pack (`pack_id` NULL = the implicit **Unsorted** bucket).
Membership changes move the pack's `updated_on` (the sort signal).
"""
from datetime import datetime

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError

from models.gif import Gif
from models.gif_pack import GifPack

# Distinguish "argument not given" from an explicit None (moving a GIF
# back to Unsorted, or a re-send that must not clear a stored handle).
_UNSET = object()


# --- packs -------------------------------------------------------------------

def create_pack(db, tg_id: int, name: str) -> GifPack | None:
    """Create a pack; None when the name is already taken
    (case-insensitive unique per user — the DB index is authoritative)."""
    pack = GifPack(tg_id=tg_id, name=name)
    db.add(pack)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return None
    db.refresh(pack)
    return pack


def find_pack(db, tg_id: int, name: str) -> GifPack | None:
    """Case-insensitive lookup by name — the same `lower()` the unique
    index uses, so the lookup and the constraint can never disagree."""
    return (
        db.query(GifPack)
        .filter(
            GifPack.tg_id == tg_id,
            func.lower(GifPack.name) == name.lower(),
        )
        .first()
    )


def get_pack(db, tg_id: int, pack_id: int) -> GifPack | None:
    return (
        db.query(GifPack)
        .filter(GifPack.tg_id == tg_id, GifPack.id == pack_id)
        .first()
    )


def list_packs(db, tg_id: int, *, limit: int | None = None):
    """Every pack of the user, name-ordered (no cap unless one is asked
    for — `/gifs`, the picker and the delivered-animation keyboard show
    them all)."""
    query = (
        db.query(GifPack)
        .filter(GifPack.tg_id == tg_id)
        .order_by(func.lower(GifPack.name), GifPack.id)
    )
    if limit is not None:
        query = query.limit(limit)
    return query.all()


def list_packs_with_counts(db, tg_id: int):
    """Every pack of the user as (GifPack, gif_count), name-ordered."""
    counts = (
        db.query(Gif.pack_id, func.count(Gif.id))
        .filter(Gif.tg_id == tg_id, Gif.pack_id.isnot(None))
        .group_by(Gif.pack_id)
        .all()
    )
    count_by_id = dict(counts)
    return [(pack, count_by_id.get(pack.id, 0))
            for pack in list_packs(db, tg_id)]


def rename_pack(db, tg_id: int, pack_id: int, name: str) -> bool:
    pack = get_pack(db, tg_id, pack_id)
    if pack is None:
        return False
    pack.name = name
    pack.updated_on = datetime.now()
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return False
    return True


def delete_pack(db, tg_id: int, pack_id: int) -> tuple[bool, int]:
    """Delete the pack and its GIFs. Returns (ok, removed_count)."""
    pack = get_pack(db, tg_id, pack_id)
    if pack is None:
        return False, 0
    removed = (
        db.query(Gif)
        .filter(Gif.tg_id == tg_id, Gif.pack_id == pack.id)
        .delete(synchronize_session=False)
    )
    db.delete(pack)
    db.commit()
    return True, removed


# --- gifs --------------------------------------------------------------------

def upsert_gif(
    db,
    tg_id: int,
    *,
    tweet_id: str,
    media_index: int,
    tweet_url: str,
    author: str | None = None,
    file_id=_UNSET,
    width: int | None = None,
    height: int | None = None,
    duration_sec: int | None = None,
    pack_id=_UNSET,
    chat_id=_UNSET,
    message_id=_UNSET,
) -> Gif:
    """Insert-or-update one delivered GIF row (one per tweet + media).

    Only the fields it is given are merged: a re-send must never clear a
    stored Telegram `file_id` or a filed `pack_id`, and an explicit
    `pack_id=None` moves the GIF back to **Unsorted**.
    """
    def _query():
        return (
            db.query(Gif)
            .filter(
                Gif.tg_id == tg_id,
                Gif.tweet_id == tweet_id,
                Gif.media_index == media_index,
            )
            .first()
        )

    def _merge(target):
        if tweet_url:
            target.tweet_url = tweet_url
        if author is not None:
            target.author = author
        if width is not None:
            target.width = width
        if height is not None:
            target.height = height
        if duration_sec is not None:
            target.duration_sec = duration_sec
        if file_id is not _UNSET and file_id is not None:
            target.file_id = file_id
        if pack_id is not _UNSET:
            target.pack_id = pack_id
        if chat_id is not _UNSET and chat_id is not None:
            target.chat_id = chat_id
        if message_id is not _UNSET and message_id is not None:
            target.message_id = message_id

    row = _query()
    if row is None:
        row = Gif(
            tg_id=tg_id,
            tweet_id=tweet_id,
            media_index=media_index,
            tweet_url=tweet_url,
        )
        db.add(row)
    _merge(row)
    try:
        db.commit()
    except IntegrityError:
        # a concurrent delivery inserted the same (tg_id, tweet_id, index)
        # first: merge into the winner instead of losing the row/refs.
        db.rollback()
        row = _query()
        if row is None:
            raise
        _merge(row)
        db.commit()
    db.refresh(row)
    return row


def get_gif(db, tg_id: int, gif_id: int) -> Gif | None:
    return (
        db.query(Gif)
        .filter(Gif.tg_id == tg_id, Gif.id == gif_id)
        .first()
    )


def find_gif(db, tg_id: int, tweet_id: str, media_index: int) -> Gif | None:
    """The stored row for one tweet media — the repeat-link lookup.

    Scoped by `tg_id`: another user's row for the same tweet (and its
    Telegram handle) is never reused."""
    return (
        db.query(Gif)
        .filter(
            Gif.tg_id == tg_id,
            Gif.tweet_id == tweet_id,
            Gif.media_index == media_index,
        )
        .first()
    )


def set_gif_pack(db, tg_id: int, gif_id: int, pack_id: int | None) -> bool:
    """File or move one GIF; `None` = Unsorted. False when the GIF or the
    target pack is not the user's."""
    row = get_gif(db, tg_id, gif_id)
    if row is None:
        return False
    if pack_id is not None:
        pack = get_pack(db, tg_id, pack_id)
        if pack is None:
            return False
    else:
        pack = None
    if row.pack_id == pack_id:
        return True
    row.pack_id = pack_id
    if pack is not None:
        pack.updated_on = datetime.now()
    db.commit()
    return True


def _pack_filter(query, pack_id: int | None):
    if pack_id is None:
        return query.filter(Gif.pack_id.is_(None))
    return query.filter(Gif.pack_id == pack_id)


def list_gifs(db, tg_id: int, pack_id: int | None, *, limit: int,
              before_id: int = 0):
    """Newest first; `before_id` is the keyset cursor (0 = newest batch)."""
    query = _pack_filter(db.query(Gif).filter(Gif.tg_id == tg_id), pack_id)
    if before_id:
        query = query.filter(Gif.id < before_id)
    return query.order_by(Gif.id.desc()).limit(limit).all()


def count_gifs(db, tg_id: int, pack_id: int | None) -> int:
    query = _pack_filter(
        db.query(func.count(Gif.id)).filter(Gif.tg_id == tg_id), pack_id)
    return query.scalar() or 0


def delete_gif(db, tg_id: int, gif_id: int) -> bool:
    row = get_gif(db, tg_id, gif_id)
    if row is None:
        return False
    pack_id = row.pack_id
    db.delete(row)
    if pack_id is not None:
        pack = get_pack(db, tg_id, pack_id)
        if pack is not None:
            pack.updated_on = datetime.now()
    db.commit()
    return True
