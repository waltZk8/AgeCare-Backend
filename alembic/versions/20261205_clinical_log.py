"""Clinical log authorship and bounded private attachments."""
from alembic import op
import sqlalchemy as sa

revision = 'clinical_log_20261205'
down_revision = 'photo_categories_20261204'


def upgrade():
    op.add_column('care_controls', sa.Column('kind', sa.String(16), nullable=False, server_default='control'))
    op.add_column('care_controls', sa.Column('edited_at', sa.DateTime(timezone=True)))
    op.add_column('care_controls', sa.Column('edited_by_id', sa.Uuid()))
    op.create_foreign_key('fk_control_editor', 'care_controls', 'users', ['edited_by_id'], ['id'], ondelete='SET NULL')
    op.drop_constraint('care_controls_author_id_fkey', 'care_controls', type_='foreignkey')
    op.alter_column('care_controls', 'author_id', existing_type=sa.Uuid(), nullable=True)
    op.create_foreign_key('care_controls_author_id_fkey', 'care_controls', 'users', ['author_id'], ['id'], ondelete='SET NULL')
    op.create_check_constraint('ck_control_kind', 'care_controls', "kind IN ('control','exam','instruction','note')")
    op.create_table('control_attachments',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('control_id', sa.Uuid(), sa.ForeignKey('care_controls.id', ondelete='CASCADE'), nullable=False),
        sa.Column('patient_id', sa.Uuid(), sa.ForeignKey('patients.id', ondelete='CASCADE'), nullable=False),
        sa.Column('client_id', sa.Uuid(), nullable=False),
        sa.Column('filename', sa.String(120), nullable=False),
        sa.Column('media_type', sa.String(100), nullable=False),
        sa.Column('byte_size', sa.Integer(), nullable=False),
        sa.Column('source_hash', sa.String(64), nullable=False),
        sa.Column('content', sa.LargeBinary(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint('control_id', 'client_id', name='uq_attachment_client'),
        sa.CheckConstraint('byte_size > 0 AND byte_size <= 5242880', name='ck_attachment_size'))
    op.create_index('ix_control_attachments_control_id', 'control_attachments', ['control_id'])
    op.create_index('ix_control_attachments_patient_id', 'control_attachments', ['patient_id'])


def downgrade():
    # Never silently erase clinical documents or invent the author required by the old schema.
    op.execute("""DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM control_attachments) OR EXISTS
        (SELECT 1 FROM care_controls WHERE kind <> 'control' OR author_id IS NULL)
      THEN RAISE EXCEPTION 'Respalde y resuelva los adjuntos, tipos nuevos y registros sin autor antes de revertir la bitacora';
      END IF;
    END $$;""")
    op.drop_table('control_attachments')
    op.drop_constraint('ck_control_kind', 'care_controls', type_='check')
    op.drop_constraint('fk_control_editor', 'care_controls', type_='foreignkey')
    op.drop_constraint('care_controls_author_id_fkey', 'care_controls', type_='foreignkey')
    op.alter_column('care_controls', 'author_id', existing_type=sa.Uuid(), nullable=False)
    op.create_foreign_key('care_controls_author_id_fkey', 'care_controls', 'users', ['author_id'], ['id'])
    op.drop_column('care_controls', 'edited_by_id')
    op.drop_column('care_controls', 'edited_at')
    op.drop_column('care_controls', 'kind')
