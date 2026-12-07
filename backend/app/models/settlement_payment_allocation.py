from sqlalchemy import (
    Column,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    UniqueConstraint,
)
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from backend.app.database.base import Base


class SettlementPaymentAllocation(Base):
    """Permanent link: which payment remainder a settlement cleared."""

    __tablename__ = "settlement_payment_allocations"
    __table_args__ = (
        UniqueConstraint(
            "settlement_id",
            "payment_id",
            name="uq_settlement_payment_allocation",
        ),
    )

    id = Column(Integer, primary_key=True, index=True)
    finance_owner_id = Column(
        Integer,
        ForeignKey("finance_owners.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    settlement_id = Column(
        Integer,
        ForeignKey("agent_settlements.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    payment_id = Column(
        Integer,
        ForeignKey("payments.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    agent_id = Column(
        Integer,
        ForeignKey("agents.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    amount = Column(Numeric(14, 2), nullable=False, default=0)
    principal_amount = Column(Numeric(14, 2), nullable=False, default=0)
    profit_amount = Column(Numeric(14, 2), nullable=False, default=0)
    penalty_amount = Column(Numeric(14, 2), nullable=False, default=0)

    created_at = Column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    settlement = relationship("AgentSettlement", backref="payment_allocations")
    payment = relationship("Payment")
