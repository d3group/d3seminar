"""Reserve permanent material URLs without rewriting uploaded content."""
from alembic import op
import sqlalchemy as sa

revision = '0006_material_links'
down_revision = '0005_mail_drafts'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('presentation_files', sa.Column('path', sa.Text(), nullable=True))
    op.create_table('material_links', sa.Column('path', sa.Text(), primary_key=True),
                    sa.Column('file_id', sa.Text(), nullable=False, unique=True))


def downgrade():
    op.drop_table('material_links')
    op.drop_column('presentation_files', 'path')
