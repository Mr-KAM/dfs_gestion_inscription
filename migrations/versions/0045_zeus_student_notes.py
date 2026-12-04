"""zeus student notes: private notes of the teaching staff on a student (never shown to the student)

Revision ID: 0045
Revises: 0044
Create Date: 2026-12-04 10:00:00

"""
import sqlalchemy as sa
from alembic import op

revision = '0045'
down_revision = '0044'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('zeus_student_notes',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('enrollment_id', sa.Integer(), nullable=False),
    sa.Column('author_id', sa.Integer(), nullable=True),
    sa.Column('body', sa.Text(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=True),
    sa.ForeignKeyConstraint(['author_id'], ['users.id'], name=op.f('fk_zeus_student_notes_author_id_users'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['enrollment_id'], ['cohort_enrollments.id'], name=op.f('fk_zeus_student_notes_enrollment_id_cohort_enrollments'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_zeus_student_notes'))
    )
    with op.batch_alter_table('zeus_student_notes', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_zeus_student_notes_created_at'), ['created_at'], unique=False)
        batch_op.create_index(batch_op.f('ix_zeus_student_notes_enrollment_id'), ['enrollment_id'], unique=False)


def downgrade():
    with op.batch_alter_table('zeus_student_notes', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_zeus_student_notes_enrollment_id'))
        batch_op.drop_index(batch_op.f('ix_zeus_student_notes_created_at'))

    op.drop_table('zeus_student_notes')
