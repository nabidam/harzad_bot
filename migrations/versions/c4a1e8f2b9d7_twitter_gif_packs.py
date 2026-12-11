"""twitter gif packs: gif_packs + gifs

Revision ID: c4a1e8f2b9d7
Revises: b3e5f7a9c1d2
Create Date: 2026-12-11 12:00:00.000000

Cycle 003 (plan §4.3). Two user-scoped tables:

- gif_packs(tg_id, name): a pack name is unique per user
  case-insensitively — the same UNIQUE INDEX on (tg_id, lower(name)) the
  tags/playlists phase-1 migration uses (a unique CONSTRAINT cannot carry
  the expression under SQLAlchemy 2.1's declarative).
- gifs(tg_id, pack_id?, tweet_id, media_index, ...): one delivered GIF per
  tweet + media index, unique per user; pack_id NULL is the implicit
  Unsorted bucket, and deleting a pack cascades its rows.

Both create_table calls are guarded by has_table: scripts/ci_schema.py
builds the test schema with Base.metadata.create_all, so upgrading such a
database must be a no-op (a fresh `alembic upgrade head` builds the same
schema).
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = 'c4a1e8f2b9d7'
down_revision: Union[str, None] = 'b3e5f7a9c1d2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

PACK_NAME_IDX = 'uq_gif_packs_tg_lower_name'
GIF_LIST_IDX = 'ix_gifs_tg_pack_added'


def _insp():
    return sa.inspect(op.get_bind())


def upgrade() -> None:
    insp = _insp()

    if not insp.has_table('gif_packs'):
        op.create_table('gif_packs',
        sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column('tg_id', sa.Integer(), nullable=False),
        sa.Column('name', sa.String(length=40), nullable=False),
        sa.Column('created_on', sa.TIMESTAMP(), server_default=sa.text('CURRENT_TIMESTAMP'), nullable=False),
        sa.Column('updated_on', sa.TIMESTAMP(), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        )
        op.create_index(PACK_NAME_IDX, 'gif_packs',
                        ['tg_id', sa.text('lower(name)')], unique=True)

    if not insp.has_table('gifs'):
        op.create_table('gifs',
        sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column('tg_id', sa.Integer(), nullable=False),
        sa.Column('pack_id', sa.BigInteger(), nullable=True),
        sa.Column('tweet_id', sa.String(length=20), nullable=False),
        sa.Column('media_index', sa.Integer(), server_default=sa.text('0'), nullable=False),
        sa.Column('tweet_url', sa.Text(), nullable=False),
        sa.Column('author', sa.String(length=120), server_default=sa.text("''"), nullable=False),
        sa.Column('file_id', sa.Text(), nullable=True),
        sa.Column('width', sa.Integer(), nullable=True),
        sa.Column('height', sa.Integer(), nullable=True),
        sa.Column('duration_sec', sa.Integer(), nullable=True),
        sa.Column('chat_id', sa.BigInteger(), nullable=True),
        sa.Column('message_id', sa.BigInteger(), nullable=True),
        sa.Column('added_on', sa.TIMESTAMP(), server_default=sa.text('CURRENT_TIMESTAMP'), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('tg_id', 'tweet_id', 'media_index'),
        sa.ForeignKeyConstraint(['pack_id'], ['gif_packs.id'], ondelete='CASCADE'),
        )
        op.create_index(GIF_LIST_IDX, 'gifs', ['tg_id', 'pack_id', 'id'])


def downgrade() -> None:
    insp = _insp()
    if insp.has_table('gifs'):
        op.drop_table('gifs')
    if insp.has_table('gif_packs'):
        # a partially applied/hand-repaired DB may carry the table without
        # the index; dropping it unguarded would raise.
        if any(index['name'] == PACK_NAME_IDX
               for index in insp.get_indexes('gif_packs')):
            op.drop_index(PACK_NAME_IDX, table_name='gif_packs')
        op.drop_table('gif_packs')
