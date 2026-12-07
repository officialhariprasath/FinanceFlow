"""One-time / idempotent repairs for capital double-counting."""

from decimal import Decimal

from fastapi import HTTPException
from sqlalchemy.orm import Session

from backend.app.models.capital_transaction import CapitalTransaction
from backend.app.models.enums import (
    CapitalTransactionType,
    CollectionModel,
    LedgerDirection,
)
from backend.app.models.loan import Loan
from backend.app.models.payment import Payment
from backend.app.models.profit_transaction import ProfitTransaction
from backend.app.services.audit_service import log_audit
from backend.app.services.capital_location_service import get_capital_location_summary
from backend.app.services.capital_service import (
    ZERO,
    TWOPLACES,
    get_or_create_capital_account,
    record_capital_adjustment,
    record_principal_recovery,
)
from backend.app.services.profit_service import (
    get_or_create_profit_account,
    record_profit_recognition,
)

# Known mistaken Add Capital rows on Velumurgan / owner id 2 production
# (settlement approve followed by Add Capital of the same amount).
DEFAULT_RECYCLE_MATCHERS = (
    "settled and reinvested",
)


def _already_reversed(db: Session, capital_account_id: int, capital_added_id: int) -> bool:
    return (
        db.query(CapitalTransaction)
        .filter(
            CapitalTransaction.capital_account_id == capital_account_id,
            CapitalTransaction.type == "CAPITAL_ADJUSTMENT",
            CapitalTransaction.reference_type == "REVERSE_CAPITAL_ADDED",
            CapitalTransaction.reference_id == capital_added_id,
        )
        .first()
        is not None
    )


def find_settlement_recycle_adds(
    db: Session,
    finance_owner_id: int,
) -> list[CapitalTransaction]:
    account = get_or_create_capital_account(db, finance_owner_id)
    rows = (
        db.query(CapitalTransaction)
        .filter(
            CapitalTransaction.capital_account_id == account.id,
            CapitalTransaction.type == "CAPITAL_ADDED",
            CapitalTransaction.direction == "CREDIT",
        )
        .order_by(CapitalTransaction.created_at.asc())
        .all()
    )

    from datetime import timedelta

    from backend.app.models.agent_settlement import AgentSettlement
    from backend.app.models.enums import SettlementStatus

    suspects: list[CapitalTransaction] = []
    for row in rows:
        if _already_reversed(db, account.id, row.id):
            continue
        desc = (row.description or "").strip().lower()
        matched_desc = any(m in desc for m in DEFAULT_RECYCLE_MATCHERS)
        # Also match Add Capital within 10 minutes after a same-amount settlement approve
        window_start = row.created_at - timedelta(minutes=10)
        window_end = row.created_at + timedelta(minutes=1)
        settle = (
            db.query(AgentSettlement)
            .filter(
                AgentSettlement.finance_owner_id == finance_owner_id,
                AgentSettlement.status.in_(
                    [
                        SettlementStatus.COMPLETED.value,
                        SettlementStatus.APPROVED.value,
                    ]
                ),
                AgentSettlement.reviewed_at.isnot(None),
                AgentSettlement.reviewed_at >= window_start,
                AgentSettlement.reviewed_at <= window_end,
                AgentSettlement.total_amount == row.amount,
            )
            .first()
        )
        if matched_desc or settle is not None:
            suspects.append(row)
    return suspects


def preview_settlement_recycle_repair(db: Session, finance_owner_id: int) -> dict:
    suspects = find_settlement_recycle_adds(db, finance_owner_id)
    total = sum((Decimal(r.amount) for r in suspects), ZERO).quantize(TWOPLACES)
    before = get_capital_location_summary(
        db, finance_owner_id, apply_repairs=False
    )
    return {
        "repair_needed": len(suspects) > 0,
        "entries": [
            {
                "capital_transaction_id": r.id,
                "amount": Decimal(r.amount).quantize(TWOPLACES),
                "description": r.description,
                "created_at": r.created_at,
            }
            for r in suspects
        ],
        "total_to_reverse": total,
        "before": before,
        "message": (
            f"Will reverse ₹{total} of Add Capital that recycled approved settlements. "
            "Loans, customers, payments, and agent wallets are not modified."
            if suspects
            else "No settlement-recycle Add Capital entries found (already repaired or clean)."
        ),
    }


def apply_settlement_recycle_repair(
    db: Session,
    finance_owner_id: int,
    owner_id: int,
) -> dict:
    preview = preview_settlement_recycle_repair(db, finance_owner_id)
    if not preview["repair_needed"]:
        return {**preview, "applied": False, "after": preview["before"]}

    created = []
    for entry in preview["entries"]:
        tx = record_capital_adjustment(
            db=db,
            finance_owner_id=finance_owner_id,
            amount=Decimal(entry["amount"]),
            direction=LedgerDirection.DEBIT,
            description=(
                f"Reverse double-counted Add Capital #{entry['capital_transaction_id']} "
                f"({entry['description'] or 'no description'}) — settlement recycle repair"
            ),
            reference_type="REVERSE_CAPITAL_ADDED",
            reference_id=entry["capital_transaction_id"],
            commit=False,
        )
        created.append(tx.id)
        log_audit(
            db,
            finance_owner_id,
            "CAPITAL_RECYCLE_REPAIR",
            "capital_transaction",
            tx.id,
            f"Reversed Add Capital #{entry['capital_transaction_id']} for ₹{entry['amount']}",
            actor_type="owner",
            actor_id=owner_id,
        )

    db.commit()
    after = get_capital_location_summary(
        db, finance_owner_id, apply_repairs=False
    )
    return {
        **preview,
        "applied": True,
        "adjustment_ids": created,
        "after": after,
        "message": (
            f"Reversed ₹{preview['total_to_reverse']} double-counted capital. "
            "Available to lend and Total capital added updated. "
            "Loans and agent wallets unchanged."
        ),
    }


def find_missing_standard_payment_ledger_rows(
    db: Session,
    finance_owner_id: int,
) -> list[dict]:
    """STANDARD payments that never booked capital/profit recognition."""
    capital_account = get_or_create_capital_account(db, finance_owner_id)
    profit_account = get_or_create_profit_account(db, finance_owner_id)

    payments = (
        db.query(Payment, Loan)
        .join(Loan, Loan.id == Payment.loan_id)
        .filter(
            Payment.finance_owner_id == finance_owner_id,
            Loan.collection_model == CollectionModel.STANDARD.value,
        )
        .order_by(Payment.id.asc())
        .all()
    )

    missing: list[dict] = []
    for payment, loan in payments:
        principal = Decimal(str(payment.principal_paid or 0)).quantize(TWOPLACES)
        interest = Decimal(str(payment.interest_paid or 0)).quantize(TWOPLACES)
        need_principal = False
        need_profit = False

        if principal > ZERO:
            exists = (
                db.query(CapitalTransaction.id)
                .filter(
                    CapitalTransaction.capital_account_id == capital_account.id,
                    CapitalTransaction.type
                    == CapitalTransactionType.PRINCIPAL_RECOVERY.value,
                    CapitalTransaction.reference_type == "PAYMENT",
                    CapitalTransaction.reference_id == payment.id,
                )
                .first()
            )
            need_principal = exists is None

        if interest > ZERO:
            exists = (
                db.query(ProfitTransaction.id)
                .filter(
                    ProfitTransaction.profit_account_id == profit_account.id,
                    ProfitTransaction.type == "PROFIT_RECOGNITION",
                    ProfitTransaction.reference_type == "PAYMENT",
                    ProfitTransaction.reference_id == payment.id,
                )
                .first()
            )
            need_profit = exists is None

        if need_principal or need_profit:
            missing.append(
                {
                    "payment_id": payment.id,
                    "loan_id": loan.id,
                    "principal": float(principal) if need_principal else 0.0,
                    "interest": float(interest) if need_profit else 0.0,
                    "need_principal": need_principal,
                    "need_profit": need_profit,
                }
            )
    return missing


def preview_standard_payment_ledger_repair(
    db: Session,
    finance_owner_id: int,
) -> dict:
    missing = find_missing_standard_payment_ledger_rows(db, finance_owner_id)
    principal_total = sum((Decimal(str(m["principal"])) for m in missing), ZERO).quantize(
        TWOPLACES
    )
    interest_total = sum((Decimal(str(m["interest"])) for m in missing), ZERO).quantize(
        TWOPLACES
    )
    before = get_capital_location_summary(
        db, finance_owner_id, apply_repairs=False
    )
    return {
        "repair_needed": len(missing) > 0,
        "payment_count": len(missing),
        "principal_to_credit": float(principal_total),
        "interest_to_credit": float(interest_total),
        "entries": missing[:50],
        "before": before,
        "message": (
            f"Will book missing PRINCIPAL_RECOVERY (₹{principal_total}) and "
            f"PROFIT_RECOGNITION (₹{interest_total}) for {len(missing)} STANDARD "
            "payment(s). This restores available-to-lend when agent collections "
            "raised capital_with_agents without a matching ledger credit."
            if missing
            else "STANDARD payment capital/profit ledgers already in parity."
        ),
    }


def apply_standard_payment_ledger_repair(
    db: Session,
    finance_owner_id: int,
    owner_id: int,
) -> dict:
    preview = preview_standard_payment_ledger_repair(db, finance_owner_id)
    if not preview["repair_needed"]:
        return {**preview, "applied": False, "after": preview["before"]}

    created_capital = []
    created_profit = []
    for entry in find_missing_standard_payment_ledger_rows(db, finance_owner_id):
        payment_id = entry["payment_id"]
        loan_id = entry["loan_id"]
        if entry["need_principal"]:
            tx = record_principal_recovery(
                db=db,
                finance_owner_id=finance_owner_id,
                loan_id=loan_id,
                payment_id=payment_id,
                amount=Decimal(str(entry["principal"])),
            )
            created_capital.append(tx.id)
        if entry["need_profit"]:
            ptx = record_profit_recognition(
                db=db,
                finance_owner_id=finance_owner_id,
                loan_id=loan_id,
                payment_id=payment_id,
                amount=Decimal(str(entry["interest"])),
            )
            created_profit.append(ptx.id)
        log_audit(
            db,
            finance_owner_id,
            "STANDARD_PAYMENT_LEDGER_REPAIR",
            "payment",
            payment_id,
            (
                f"Backfilled ledger for STANDARD payment #{payment_id} "
                f"(principal ₹{entry['principal']}, interest ₹{entry['interest']})"
            ),
            actor_type="owner",
            actor_id=owner_id,
        )

    db.commit()
    after = get_capital_location_summary(
        db, finance_owner_id, apply_repairs=False
    )
    return {
        **preview,
        "applied": True,
        "capital_transaction_ids": created_capital,
        "profit_transaction_ids": created_profit,
        "after": after,
        "message": (
            f"Backfilled {len(created_capital)} principal recovery and "
            f"{len(created_profit)} profit recognition row(s). "
            f"Available to lend: {preview['before'].get('available_to_lend')} → "
            f"{after.get('available_to_lend')}."
        ),
    }


def ensure_standard_payment_ledger_parity(
    db: Session,
    finance_owner_id: int,
) -> dict | None:
    """Idempotent auto-repair used when loading capital summary."""
    missing = find_missing_standard_payment_ledger_rows(db, finance_owner_id)
    if not missing:
        return None
    return apply_standard_payment_ledger_repair(
        db, finance_owner_id, owner_id=finance_owner_id
    )
