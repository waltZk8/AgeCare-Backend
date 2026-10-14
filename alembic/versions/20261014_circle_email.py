"""Perfiles, confirmación de correo e integrantes/chat del círculo."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ENUM
revision = "circle_email_20261014"
down_revision = "ee94d4920ece"
branch_labels = None
depends_on = None
role = ENUM("family","caregiver","doctor","elder",name="role_type",create_type=False)

def upgrade():
    op.add_column("users",sa.Column("profile_role",role,nullable=False,server_default="family"))
    op.add_column("users",sa.Column("email_verified",sa.Boolean(),nullable=False,server_default=sa.false()))
    op.create_table("circle_invitations",
        sa.Column("id",sa.UUID(),primary_key=True),sa.Column("patient_id",sa.UUID(),sa.ForeignKey("patients.id",ondelete="CASCADE"),nullable=False),
        sa.Column("created_by",sa.UUID(),sa.ForeignKey("users.id"),nullable=False),sa.Column("email",sa.String(255),nullable=False),sa.Column("role",role,nullable=False),
        sa.Column("token_hash",sa.String(64),nullable=False,unique=True),sa.Column("expires_at",sa.DateTime(timezone=True),nullable=False),sa.Column("accepted_at",sa.DateTime(timezone=True)))
    op.create_index("ix_circle_invitations_patient_id","circle_invitations",["patient_id"])
    op.create_table("circle_messages",
        sa.Column("id",sa.UUID(),primary_key=True),sa.Column("patient_id",sa.UUID(),sa.ForeignKey("patients.id",ondelete="CASCADE"),nullable=False),
        sa.Column("author_id",sa.UUID(),sa.ForeignKey("users.id"),nullable=False),sa.Column("author_role",role,nullable=False),sa.Column("text",sa.Text(),nullable=False),
        sa.Column("created_at",sa.DateTime(timezone=True),nullable=False,server_default=sa.func.now()))
    op.create_index("ix_circle_messages_patient_id","circle_messages",["patient_id"])
    op.create_table("email_confirmations",
        sa.Column("id",sa.UUID(),primary_key=True),sa.Column("user_id",sa.UUID(),sa.ForeignKey("users.id",ondelete="CASCADE"),nullable=False),
        sa.Column("token_hash",sa.String(64),nullable=False,unique=True),sa.Column("expires_at",sa.DateTime(timezone=True),nullable=False),sa.Column("used_at",sa.DateTime(timezone=True)),
        sa.Column("created_at",sa.DateTime(timezone=True),nullable=False,server_default=sa.func.now()))
    op.create_index("ix_email_confirmations_user_id","email_confirmations",["user_id"])

def downgrade():
    op.drop_table("email_confirmations")
    op.drop_table("circle_messages")
    op.drop_table("circle_invitations")
    op.drop_column("users","email_verified")
    op.drop_column("users","profile_role")
