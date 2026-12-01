"""initial schema: 11 tables (users, push_subscriptions, rooms, participants,
draw_constraints, assignments, wishlist_items, chat_threads, chat_messages,
orders, promo_codes) + 6 PostgreSQL ENUM types.

Generated from app.models metadata via autogenerate; enum types are dropped
explicitly in downgrade (drop_table does not drop them), keeping the
up/down/up round-trip clean.
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table('promo_codes',
    sa.Column('code', sa.String(length=32), nullable=False),
    sa.Column('discount_percent', sa.Integer(), nullable=False),
    sa.Column('grant_plan', sa.String(length=32), nullable=True),
    sa.Column('max_uses', sa.Integer(), nullable=False),
    sa.Column('used_count', sa.Integer(), server_default='0', nullable=False),
    sa.Column('expires_at', sa.DateTime(timezone=True), nullable=True),
    sa.CheckConstraint("grant_plan IN ('free', 'cupid_plus', 'team_25', 'office_60', 'corp_unlimited')", name='ck_promo_codes_grant_plan'),
    sa.CheckConstraint('discount_percent BETWEEN 0 AND 100', name='ck_promo_codes_discount_percent'),
    sa.PrimaryKeyConstraint('code')
    )
    op.create_table('users',
    sa.Column('telegram_id', sa.BigInteger(), nullable=True),
    sa.Column('telegram_username', sa.String(length=64), nullable=False),
    sa.Column('display_name', sa.String(length=120), nullable=False),
    sa.Column('avatar_url', sa.String(length=512), nullable=False),
    sa.Column('email', sa.String(length=320), nullable=True),
    sa.Column('birthday', sa.Date(), nullable=True),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('telegram_id')
    )
    op.create_table('push_subscriptions',
    sa.Column('user_id', sa.Uuid(), nullable=False),
    sa.Column('endpoint', sa.String(length=1024), nullable=False),
    sa.Column('p256dh', sa.String(length=256), nullable=False),
    sa.Column('auth', sa.String(length=256), nullable=False),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('endpoint')
    )
    op.create_index(op.f('ix_push_subscriptions_user_id'), 'push_subscriptions', ['user_id'], unique=False)
    op.create_table('rooms',
    sa.Column('code', sa.String(length=12), nullable=False),
    sa.Column('title', sa.String(length=200), nullable=False),
    sa.Column('description', sa.Text(), nullable=True),
    sa.Column('organizer_id', sa.Uuid(), nullable=False),
    sa.Column('budget_min', sa.Integer(), nullable=True),
    sa.Column('budget_max', sa.Integer(), nullable=True),
    sa.Column('currency', sa.String(length=3), server_default='RUB', nullable=False),
    sa.Column('draw_date', sa.DateTime(timezone=True), nullable=True),
    sa.Column('exchange_date', sa.DateTime(timezone=True), nullable=True),
    sa.Column('draw_mode', sa.Enum('honest', 'cupid', 'director', name='room_draw_mode'), nullable=False),
    sa.Column('status', sa.Enum('lobby', 'drawn', 'finished', name='room_status'), nullable=False),
    sa.Column('plan_code', sa.String(length=32), server_default='free', nullable=False),
    sa.Column('max_participants', sa.Integer(), server_default='10', nullable=False),
    sa.Column('theme_preset', sa.String(length=64), server_default='midnight_velvet', nullable=False),
    sa.Column('no_mutual_pairs', sa.Boolean(), server_default='true', nullable=False),
    sa.Column('custom_logo_url', sa.String(length=512), nullable=True),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("plan_code IN ('free', 'cupid_plus', 'team_25', 'office_60', 'corp_unlimited')", name='ck_rooms_plan_code'),
    sa.ForeignKeyConstraint(['organizer_id'], ['users.id'], ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('code')
    )
    op.create_index(op.f('ix_rooms_organizer_id'), 'rooms', ['organizer_id'], unique=False)
    op.create_table('orders',
    sa.Column('room_id', sa.Uuid(), nullable=False),
    sa.Column('user_id', sa.Uuid(), nullable=False),
    sa.Column('plan_code', sa.String(length=32), nullable=False),
    sa.Column('amount_rub', sa.Integer(), nullable=False),
    sa.Column('provider', sa.String(length=32), nullable=False),
    sa.Column('provider_order_id', sa.String(length=128), nullable=False),
    sa.Column('status', sa.Enum('pending', 'paid', 'failed', 'refunded', name='order_status'), nullable=False),
    sa.Column('paid_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("plan_code IN ('free', 'cupid_plus', 'team_25', 'office_60', 'corp_unlimited')", name='ck_orders_plan_code'),
    sa.ForeignKeyConstraint(['room_id'], ['rooms.id'], ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('provider_order_id')
    )
    op.create_index(op.f('ix_orders_room_id'), 'orders', ['room_id'], unique=False)
    op.create_index(op.f('ix_orders_user_id'), 'orders', ['user_id'], unique=False)
    op.create_table('participants',
    sa.Column('room_id', sa.Uuid(), nullable=False),
    sa.Column('user_id', sa.Uuid(), nullable=False),
    sa.Column('display_name_override', sa.String(length=120), nullable=True),
    sa.Column('wishlist_note', sa.Text(), nullable=True),
    sa.Column('gift_status', sa.Enum('pending', 'bought', 'gifted', name='participant_gift_status'), nullable=False),
    sa.Column('joined_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.ForeignKeyConstraint(['room_id'], ['rooms.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('room_id', 'user_id', name='uq_participants_room_user')
    )
    op.create_index(op.f('ix_participants_room_id'), 'participants', ['room_id'], unique=False)
    op.create_index(op.f('ix_participants_user_id'), 'participants', ['user_id'], unique=False)
    op.create_table('wishlist_items',
    sa.Column('user_id', sa.Uuid(), nullable=False),
    sa.Column('room_id', sa.Uuid(), nullable=True),
    sa.Column('title', sa.String(length=200), nullable=False),
    sa.Column('url', sa.String(length=1024), nullable=True),
    sa.Column('price_rub', sa.Integer(), nullable=True),
    sa.Column('image_url', sa.String(length=512), nullable=True),
    sa.Column('comment', sa.Text(), nullable=True),
    sa.Column('sort_order', sa.Integer(), server_default='0', nullable=False),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['room_id'], ['rooms.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_wishlist_items_room_id'), 'wishlist_items', ['room_id'], unique=False)
    op.create_index(op.f('ix_wishlist_items_user_id'), 'wishlist_items', ['user_id'], unique=False)
    op.create_table('assignments',
    sa.Column('room_id', sa.Uuid(), nullable=False),
    sa.Column('giver_participant_id', sa.Uuid(), nullable=False),
    sa.Column('receiver_participant_id', sa.Uuid(), nullable=False),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['giver_participant_id'], ['participants.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['receiver_participant_id'], ['participants.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['room_id'], ['rooms.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('giver_participant_id'),
    sa.UniqueConstraint('receiver_participant_id')
    )
    op.create_index(op.f('ix_assignments_room_id'), 'assignments', ['room_id'], unique=False)
    op.create_table('draw_constraints',
    sa.Column('room_id', sa.Uuid(), nullable=False),
    sa.Column('giver_participant_id', sa.Uuid(), nullable=False),
    sa.Column('receiver_participant_id', sa.Uuid(), nullable=False),
    sa.Column('constraint_type', sa.Enum('force', 'exclude', name='draw_constraint_type'), nullable=False),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.ForeignKeyConstraint(['giver_participant_id'], ['participants.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['receiver_participant_id'], ['participants.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['room_id'], ['rooms.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('room_id', 'giver_participant_id', 'receiver_participant_id', name='uq_draw_constraints_room_giver_receiver')
    )
    op.create_index(op.f('ix_draw_constraints_room_id'), 'draw_constraints', ['room_id'], unique=False)
    op.create_table('chat_threads',
    sa.Column('room_id', sa.Uuid(), nullable=False),
    sa.Column('assignment_id', sa.Uuid(), nullable=False),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['assignment_id'], ['assignments.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['room_id'], ['rooms.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('assignment_id')
    )
    op.create_index(op.f('ix_chat_threads_room_id'), 'chat_threads', ['room_id'], unique=False)
    op.create_table('chat_messages',
    sa.Column('thread_id', sa.Uuid(), nullable=False),
    sa.Column('sender_role', sa.Enum('santa', 'giftee', name='chat_sender_role'), nullable=False),
    sa.Column('sender_participant_id', sa.Uuid(), nullable=False),
    sa.Column('body', sa.Text(), nullable=False),
    sa.Column('image_url', sa.String(length=512), nullable=True),
    sa.Column('tg_message_id', sa.BigInteger(), nullable=True),
    sa.Column('read_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['sender_participant_id'], ['participants.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['thread_id'], ['chat_threads.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_chat_messages_thread_id'), 'chat_messages', ['thread_id'], unique=False)


def downgrade() -> None:
    op.drop_index(op.f('ix_chat_messages_thread_id'), table_name='chat_messages')
    op.drop_table('chat_messages')
    op.drop_index(op.f('ix_chat_threads_room_id'), table_name='chat_threads')
    op.drop_table('chat_threads')
    op.drop_index(op.f('ix_draw_constraints_room_id'), table_name='draw_constraints')
    op.drop_table('draw_constraints')
    op.drop_index(op.f('ix_assignments_room_id'), table_name='assignments')
    op.drop_table('assignments')
    op.drop_index(op.f('ix_wishlist_items_user_id'), table_name='wishlist_items')
    op.drop_index(op.f('ix_wishlist_items_room_id'), table_name='wishlist_items')
    op.drop_table('wishlist_items')
    op.drop_index(op.f('ix_participants_user_id'), table_name='participants')
    op.drop_index(op.f('ix_participants_room_id'), table_name='participants')
    op.drop_table('participants')
    op.drop_index(op.f('ix_orders_user_id'), table_name='orders')
    op.drop_index(op.f('ix_orders_room_id'), table_name='orders')
    op.drop_table('orders')
    op.drop_index(op.f('ix_rooms_organizer_id'), table_name='rooms')
    op.drop_table('rooms')
    op.drop_index(op.f('ix_push_subscriptions_user_id'), table_name='push_subscriptions')
    op.drop_table('push_subscriptions')
    op.drop_table('users')
    op.drop_table('promo_codes')
    # drop_table does not drop PG enum types; drop them explicitly so the
    # round-trip leaves a clean database.
    op.execute("DROP TYPE IF EXISTS chat_sender_role")
    op.execute("DROP TYPE IF EXISTS draw_constraint_type")
    op.execute("DROP TYPE IF EXISTS participant_gift_status")
    op.execute("DROP TYPE IF EXISTS room_draw_mode")
    op.execute("DROP TYPE IF EXISTS room_status")
    op.execute("DROP TYPE IF EXISTS order_status")
    # ### end Alembic commands ###
