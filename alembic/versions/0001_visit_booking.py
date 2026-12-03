"""参观预约：visit_slot / visit_booking / visit_booking_no_seq

Revision ID: 0001_visit_booking
Revises:
Create Date: 2026-12-03

说明：枚举一律以 VARCHAR + CHECK 落地（native_enum=False），与 ORM 模型逐列对齐；
PostgreSQL 16 与 SQLite 都能原样执行，便于在两种环境下用同一份迁移做核对。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0001_visit_booking"
down_revision = None
branch_labels = None
depends_on = None

ACTIVE_MOBILE_WHERE = sa.text(
    "status IN ('pending', 'confirmed', 'rescheduled', 'checked_in')"
)


def upgrade() -> None:
    op.create_table(
        "visit_slot",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("org_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("site_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("start_time", sa.Time(), nullable=False),
        sa.Column("end_time", sa.Time(), nullable=False),
        sa.Column("capacity", sa.Integer(), server_default="3", nullable=False),
        sa.Column("booked_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("space_scope", sa.String(length=64), nullable=True),
        sa.Column(
            "status",
            sa.Enum(
                "open",
                "closed",
                name="visit_slot_status",
                native_enum=False,
                create_constraint=True,
                length=16,
            ),
            server_default="open",
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column("created_by", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("capacity >= 1", name="visit_slot_capacity_min"),
        sa.CheckConstraint("booked_count >= 0", name="visit_slot_booked_min"),
        sa.CheckConstraint(
            "booked_count <= capacity", name="visit_slot_booked_within_capacity"
        ),
        sa.CheckConstraint("end_time > start_time", name="visit_slot_time_order"),
        sa.PrimaryKeyConstraint("id", name="pk_visit_slot"),
    )
    op.create_index(
        "ix_visit_slot_site_date", "visit_slot", ["site_id", "date"], unique=False
    )
    op.create_index(
        "uq_visit_slot_window",
        "visit_slot",
        ["site_id", "date", "start_time", "space_scope"],
        unique=True,
    )

    op.create_table(
        "visit_booking",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("org_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("site_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("booking_no", sa.String(length=20), nullable=False),
        sa.Column("slot_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("visitor_name", sa.String(length=64), nullable=False),
        sa.Column("mobile", sa.String(length=255), nullable=False),
        sa.Column("mobile_hash", sa.String(length=64), nullable=False),
        sa.Column("company_name", sa.String(length=128), nullable=True),
        sa.Column("visitor_count", sa.Integer(), nullable=False),
        sa.Column("interest_space_slug", sa.String(length=64), nullable=True),
        sa.Column(
            "purpose",
            sa.Enum(
                "office",
                "event",
                "membership",
                "other",
                name="visit_booking_purpose",
                native_enum=False,
                create_constraint=True,
                length=16,
            ),
            nullable=False,
        ),
        sa.Column("note", sa.String(length=200), nullable=True),
        sa.Column(
            "status",
            sa.Enum(
                "pending",
                "confirmed",
                "rescheduled",
                "cancelled",
                "checked_in",
                "no_show",
                name="visit_booking_status",
                native_enum=False,
                create_constraint=True,
                length=16,
            ),
            server_default="pending",
            nullable=False,
        ),
        sa.Column("verify_code", sa.String(length=6), nullable=False),
        sa.Column("manage_token_hash", sa.String(length=64), nullable=False),
        sa.Column(
            "source",
            sa.Enum(
                "site",
                "mini",
                "front_desk",
                name="visit_booking_source",
                native_enum=False,
                create_constraint=True,
                length=16,
            ),
            nullable=False,
        ),
        sa.Column("consent_version", sa.String(length=32), nullable=True),
        sa.Column("cancelled_reason", sa.String(length=200), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column("created_by", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "visitor_count BETWEEN 1 AND 5", name="visit_booking_visitor_count_range"
        ),
        sa.CheckConstraint("length(note) <= 200", name="visit_booking_note_len"),
        sa.CheckConstraint(
            "length(cancelled_reason) <= 200", name="visit_booking_cancel_reason_len"
        ),
        sa.CheckConstraint(
            "length(verify_code) = 6", name="visit_booking_verify_code_len"
        ),
        sa.ForeignKeyConstraint(
            ["slot_id"],
            ["visit_slot.id"],
            name="fk_visit_booking_slot_id_visit_slot",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_visit_booking"),
    )
    op.create_index("uq_visit_booking_no", "visit_booking", ["booking_no"], unique=True)
    op.create_index(
        "ix_visit_booking_mobile_hash",
        "visit_booking",
        ["org_id", "mobile_hash"],
        unique=False,
    )
    op.create_index(
        "uq_visit_booking_active_mobile",
        "visit_booking",
        ["org_id", "mobile_hash", "slot_id"],
        unique=True,
        postgresql_where=ACTIVE_MOBILE_WHERE,
        sqlite_where=ACTIVE_MOBILE_WHERE,
    )
    op.create_index(
        "ix_visit_booking_slot_status",
        "visit_booking",
        ["slot_id", "status"],
        unique=False,
    )
    op.create_index(
        "ix_visit_booking_manage_token",
        "visit_booking",
        ["manage_token_hash"],
        unique=False,
    )

    op.create_table(
        "visit_booking_no_seq",
        sa.Column("seq_date", sa.Date(), nullable=False),
        sa.Column("last_seq", sa.Integer(), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.CheckConstraint("last_seq >= 1", name="visit_booking_no_seq_min"),
        sa.PrimaryKeyConstraint("seq_date", name="pk_visit_booking_no_seq"),
    )


def downgrade() -> None:
    op.drop_table("visit_booking_no_seq")
    op.drop_table("visit_booking")
    op.drop_table("visit_slot")