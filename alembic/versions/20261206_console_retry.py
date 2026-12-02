"""Durable console delivery after the final D2 migration."""
from alembic import op
import sqlalchemy as sa

revision = 'console_retry_20261206'
down_revision = 'clinical_log_20261205'
TABLES = ('support_tickets', 'support_user_replies', 'content_reports', 'feature_usage_events')


def upgrade():
    for table in TABLES:
        op.add_column(table, sa.Column('console_state', sa.String(16), nullable=False, server_default='pending'))
        op.add_column(table, sa.Column('console_payload', sa.JSON()))
        op.add_column(table, sa.Column('console_attempts', sa.Integer(), nullable=False, server_default='0'))
        op.add_column(table, sa.Column('console_last_attempt_at', sa.DateTime(timezone=True)))
        op.add_column(table, sa.Column('console_next_attempt_at', sa.DateTime(timezone=True)))
        op.add_column(table, sa.Column('console_error_code', sa.String(64)))
        op.create_index('ix_' + table + '_console_due', table, ['console_state', 'console_next_attempt_at'])
        if op.get_context().dialect.name == 'postgresql':
            op.create_check_constraint('ck_' + table + '_console_state', table,
                                       "console_state IN ('pending','sent','rejected') AND console_attempts >= 0")
    op.add_column('support_tickets', sa.Column('console_closed_at', sa.DateTime(timezone=True)))
    # A receipt already stored by the old integration is evidence of delivery.
    op.execute("UPDATE support_tickets SET console_state='sent' WHERE ticket_number IS NOT NULL")


def downgrade():
    if op.get_context().dialect.name == 'postgresql':
        op.execute('LOCK TABLE ' + ', '.join(TABLES) + ' IN ACCESS EXCLUSIVE MODE')
        conditions = ' OR '.join(
            f"EXISTS (SELECT 1 FROM {table} WHERE console_payload IS NOT NULL OR console_state='rejected' OR console_attempts>0)"
            for table in TABLES)
        op.execute("DO $$ BEGIN IF " + conditions + " OR EXISTS (SELECT 1 FROM support_tickets WHERE console_closed_at IS NOT NULL) "
                   "THEN RAISE EXCEPTION 'Back up and resolve console delivery metadata before downgrade'; END IF; END $$;")
    else:
        for table in TABLES:
            if op.get_bind().scalar(sa.text(f"SELECT COUNT(*) FROM {table} WHERE console_payload IS NOT NULL OR console_state='rejected' OR console_attempts>0")):
                raise RuntimeError('Back up console delivery metadata before downgrade')
        if op.get_bind().scalar(sa.text('SELECT COUNT(*) FROM support_tickets WHERE console_closed_at IS NOT NULL')):
            raise RuntimeError('Back up closed tickets before downgrade')
    op.drop_column('support_tickets', 'console_closed_at')
    for table in reversed(TABLES):
        op.drop_index('ix_' + table + '_console_due', table_name=table)
        if op.get_context().dialect.name == 'postgresql':
            op.drop_constraint('ck_' + table + '_console_state', table, type_='check')
        for column in ('console_error_code', 'console_next_attempt_at', 'console_last_attempt_at',
                       'console_attempts', 'console_payload', 'console_state'):
            op.drop_column(table, column)
