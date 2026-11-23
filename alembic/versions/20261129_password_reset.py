"""One-time password resets and revocation of legacy access tokens."""
from alembic import op
import sqlalchemy as sa

revision = "password_reset_20261129"
down_revision = "news_images_20261128"


def upgrade():
    op.add_column("users", sa.Column("password_was_reset", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.create_table(
        "password_reset_codes",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("selector_hash", sa.String(64), unique=True, nullable=False),
        sa.Column("code_hash", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True)),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_index("ix_password_reset_codes_user_id", "password_reset_codes", ["user_id"])


def downgrade():
    op.execute("LOCK TABLE users, password_reset_codes IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM password_reset_codes)
               OR EXISTS (SELECT 1 FROM users WHERE password_was_reset) THEN
                RAISE EXCEPTION 'Downgrade would discard password reset or revocation data';
            END IF;
        END $$;
    """)
    op.drop_table("password_reset_codes")
    op.drop_column("users", "password_was_reset")
