"""zeus course owner: who added a course to the programme (a class manager edits the courses he added)

Revision ID: 0044
Revises: 0043
Create Date: 2026-12-02 10:00:00

"""
import sqlalchemy as sa
from alembic import op

revision = '0044'
down_revision = '0043'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('zeus_courses', schema=None) as batch_op:
        batch_op.add_column(sa.Column('created_by', sa.Integer(), nullable=True))
        batch_op.create_foreign_key(batch_op.f('fk_zeus_courses_created_by_users'), 'users', ['created_by'], ['id'],
                                    ondelete='SET NULL')


def downgrade():
    with op.batch_alter_table('zeus_courses', schema=None) as batch_op:
        batch_op.drop_constraint(batch_op.f('fk_zeus_courses_created_by_users'), type_='foreignkey')
        batch_op.drop_column('created_by')
