"""Persist settlement↔payment allocations for capital_with_agents.

Revision ID: o1e2f3a4b5c6
Revises: n0d1e2f3a4b5
Create Date: 2026-12-07
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "o1e2f3a4b5c6"
down_revision: Union[str, None] = "n0d1e2f3a4b5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "settlement_payment_allocations",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("finance_owner_id", sa.Integer(), nullable=False),
        sa.Column("settlement_id", sa.Integer(), nullable=False),
        sa.Column("payment_id", sa.Integer(), nullable=False),
        sa.Column("agent_id", sa.Integer(), nullable=False),
        sa.Column("amount", sa.Numeric(14, 2), nullable=False, server_default="0"),
        sa.Column(
            "principal_amount", sa.Numeric(14, 2), nullable=False, server_default="0"
        ),
        sa.Column(
            "profit_amount", sa.Numeric(14, 2), nullable=False, server_default="0"
        ),
        sa.Column(
            "penalty_amount", sa.Numeric(14, 2), nullable=False, server_default="0"
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["finance_owner_id"], ["finance_owners.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["settlement_id"], ["agent_settlements.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["payment_id"], ["payments.id"], ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(["agent_id"], ["agents.id"], ondelete="CASCADE"),
        sa.UniqueConstraint(
            "settlement_id",
            "payment_id",
            name="uq_settlement_payment_allocation",
        ),
    )
    op.create_index(
        "ix_settlement_payment_allocations_finance_owner_id",
        "settlement_payment_allocations",
        ["finance_owner_id"],
    )
    op.create_index(
        "ix_settlement_payment_allocations_settlement_id",
        "settlement_payment_allocations",
        ["settlement_id"],
    )
    op.create_index(
        "ix_settlement_payment_allocations_payment_id",
        "settlement_payment_allocations",
        ["payment_id"],
    )
    op.create_index(
        "ix_settlement_payment_allocations_agent_id",
        "settlement_payment_allocations",
        ["agent_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_settlement_payment_allocations_agent_id",
        table_name="settlement_payment_allocations",
    )
    op.drop_index(
        "ix_settlement_payment_allocations_payment_id",
        table_name="settlement_payment_allocations",
    )
    op.drop_index(
        "ix_settlement_payment_allocations_settlement_id",
        table_name="settlement_payment_allocations",
    )
    op.drop_index(
        "ix_settlement_payment_allocations_finance_owner_id",
        table_name="settlement_payment_allocations",
    )
    op.drop_table("settlement_payment_allocations")
