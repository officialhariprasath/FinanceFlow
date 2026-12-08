from datetime import date, datetime, time
from decimal import Decimal

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from backend.app.models.customer import Customer
from backend.app.models.enums import CollectionModel, ScheduleStatus
from backend.app.models.loan import Loan
from backend.app.models.loan_schedule import LoanSchedule
from backend.app.models.payment import Payment
from backend.app.models.payment_allocation import PaymentAllocation
from backend.app.schemas.payment import PaymentCreate
from backend.app.services.capital_service import (
    record_principal_recovery,
)
from backend.app.services.payment_allocation_service import (
    allocate_payment_amount,
    normalize_allocation_mode,
)
from backend.app.services.penalty_service import (
    compute_loan_payables_for_loan,
    ensure_loan_penalty_from_settings,
)
from backend.app.services.profit_service import (
    record_penalty_recognition,
    record_profit_recognition,
)
from backend.app.services.schedule_service import (
    get_open_schedules_for_loan,
    get_schedule_for_payment,
    get_schedules_for_dates,
    mark_overdue_schedules,
    schedule_pending_amount,
    update_schedule_after_payment,
)
from backend.app.utils.date_helpers import business_today
from backend.app.utils.interest_calculator import calculate_interest

ZERO = Decimal("0.00")
TWOPLACES = Decimal("0.01")


def _loan_all_schedules(db: Session, loan_id: int) -> list[LoanSchedule]:
    return (
        db.query(LoanSchedule)
        .filter(LoanSchedule.loan_id == loan_id)
        .order_by(LoanSchedule.schedule_date.asc())
        .all()
    )


def _daily_loan_penalty_outstanding(
    loan: Loan,
    schedules: list[LoanSchedule],
    *,
    as_of: date,
    settings=None,
) -> Decimal:
    """Sum late-fee still owed across installments (after current payment applied)."""
    payables = compute_loan_payables_for_loan(
        loan, schedules, as_of=as_of, settings=settings
    )
    total = ZERO
    for payable in payables.values():
        total += Decimal(payable.penalty_outstanding or ZERO)
    return total.quantize(TWOPLACES)


def _maybe_close_daily_loan_after_payment(
    loan: Loan,
    schedules: list[LoanSchedule],
    *,
    as_of: date,
    settings=None,
) -> None:
    """Close only when principal is done AND no installment late fees remain.

    DUE_ONLY can finish principal while assessed penalties are still open — those
    loans must stay ACTIVE so penalty can still be collected.
    """
    if loan.remaining_principal > ZERO:
        return
    loan.remaining_principal = ZERO
    penalty_left = _daily_loan_penalty_outstanding(
        loan, schedules, as_of=as_of, settings=settings
    )
    if penalty_left > ZERO:
        # Keep open for remaining late fees; clear any stale close stamp.
        loan.closed_at = None
        if loan.status == "CLOSED":
            loan.status = "ACTIVE"
        return
    loan.status = "CLOSED"
    loan.closed_at = datetime.utcnow()


def _pending_for(
    schedule: LoanSchedule,
    loan: Loan,
    all_schedules: list[LoanSchedule],
    as_of: date | None = None,
    settings=None,
) -> Decimal:
    return schedule_pending_amount(
        schedule,
        loan=loan,
        all_schedules=all_schedules,
        as_of=as_of or date.today(),
        settings=settings,
    )


def calculate_outstanding_amount(
    loan: Loan,
    payment_date: date,
):
    interest_due = calculate_interest(
        principal=loan.remaining_principal,
        rate=loan.interest_rate,
        method=loan.interest_method,
        start_date=loan.last_interest_calculated_on,
        end_date=payment_date,
    )

    principal_due = loan.remaining_principal
    total_due = principal_due + interest_due

    return {
        "principal_due": principal_due,
        "interest_due": interest_due,
        "total_due": total_due,
    }


def _resolve_installment_schedules(
    db: Session,
    loan: Loan,
    payment: PaymentCreate,
) -> list[LoanSchedule]:
    if payment.schedule_dates:
        try:
            schedules = get_schedules_for_dates(db, loan.id, payment.schedule_dates)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(exc),
            ) from exc
    else:
        schedule = get_schedule_for_payment(db, loan, payment.payment_date)
        if schedule is None:
            today = date.today()
            if payment.payment_date > today:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="No installment scheduled for that date. Pick dates from the unpaid schedule list.",
                )
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="No open installment found for this payment date.",
            )
        schedules = [schedule]

    for schedule in schedules:
        if schedule.status == ScheduleStatus.PAID.value:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Installment on {schedule.schedule_date} is already paid.",
            )

    return schedules


def _order_schedules_for_allocation(
    schedules: list[LoanSchedule],
    prefer_date: date | None,
) -> list[LoanSchedule]:
    """
    Apply cash to the preferred (clicked / collection) day first, then later
    selected days, then earlier arrears — so multi-select keeps chosen days
    covered and only surplus goes back to earlier dues.
    """
    if not schedules:
        return schedules
    chronological = sorted(schedules, key=lambda s: s.schedule_date)
    if prefer_date is None:
        return chronological
    prefer = [s for s in chronological if s.schedule_date == prefer_date]
    if not prefer:
        return chronological
    later = [s for s in chronological if s.schedule_date > prefer_date]
    # Newest-first among earlier days so multi-select (e.g. 5+6) stays covered
    # before surplus lands on the oldest arrears.
    earlier = sorted(
        [s for s in chronological if s.schedule_date < prefer_date],
        key=lambda s: s.schedule_date,
        reverse=True,
    )
    return prefer + later + earlier


def _expand_schedules_for_amount(
    db: Session,
    loan: Loan,
    schedules: list[LoanSchedule],
    amount: Decimal,
    all_schedules: list[LoanSchedule],
    as_of: date | None = None,
    settings=None,
) -> list[LoanSchedule]:
    """
    When the customer pays more than the selected days owe, first include
    earlier unpaid installments (arrears), then later days (advance).
    """
    if not schedules:
        return schedules

    as_of = as_of or date.today()
    expanded = list(schedules)
    known_ids = {s.id for s in expanded}
    pending_total = sum(
        (_pending_for(s, loan, all_schedules, as_of, settings) for s in expanded), ZERO
    ).quantize(TWOPLACES)

    while amount > pending_total + Decimal("0.001"):
        first_date = min(s.schedule_date for s in expanded)
        last_date = max(s.schedule_date for s in expanded)
        open_rows = get_open_schedules_for_loan(db, loan.id)
        # Walk backward from the current selection (nearest previous day),
        # not oldest-first — avoids skipping neighbors like day 6 when day 7 is clicked.
        earlier = [
            s
            for s in open_rows
            if s.id not in known_ids and s.schedule_date < first_date
        ]
        nxt = earlier[-1] if earlier else None
        if nxt is None:
            nxt = next(
                (
                    s
                    for s in open_rows
                    if s.id not in known_ids and s.schedule_date > last_date
                ),
                None,
            )
        if nxt is None:
            break
        expanded.append(nxt)
        known_ids.add(nxt.id)
        pending_total += _pending_for(nxt, loan, all_schedules, as_of, settings)

    return expanded


def _max_open_schedule_pending(
    db: Session,
    loan: Loan,
    all_schedules: list[LoanSchedule],
    as_of: date | None = None,
    settings=None,
) -> Decimal:
    as_of = as_of or date.today()
    rows = get_open_schedules_for_loan(db, loan.id)
    return sum(
        (_pending_for(s, loan, all_schedules, as_of, settings) for s in rows), ZERO
    ).quantize(TWOPLACES)


def _prepare_schedules_for_payment(
    db: Session,
    loan: Loan,
    payment: PaymentCreate,
    amount: Decimal,
    all_schedules: list[LoanSchedule] | None = None,
    as_of: date | None = None,
    settings=None,
) -> list[LoanSchedule]:
    as_of = as_of or date.today()
    all_schedules = all_schedules or _loan_all_schedules(db, loan.id)
    schedules = _resolve_installment_schedules(db, loan, payment)
    schedules = _expand_schedules_for_amount(
        db, loan, schedules, amount, all_schedules, as_of, settings
    )

    max_payable = _max_open_schedule_pending(db, loan, all_schedules, as_of, settings)
    if amount > max_payable:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Amount ₹{amount} exceeds ₹{max_payable} total pending on this loan."
            ),
        )

    expected_total = sum(
        (_pending_for(s, loan, all_schedules, as_of, settings) for s in schedules), ZERO
    ).quantize(TWOPLACES)
    if amount > expected_total:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Amount ₹{amount} is more than ₹{expected_total} pending "
                f"on the selected installment(s). Reduce the amount or select more dates."
            ),
        )

    return schedules


# payments.remarks is String(255) — keep auto notes well under that.
_REMARKS_MAX_LEN = 255


def _payment_coverage_note(
    breakdown: list[tuple[LoanSchedule, Decimal, Decimal, Decimal, Decimal]],
    expected_total: Decimal,
    applied: Decimal,
    pending_before_by_id: dict[int, Decimal] | None = None,
) -> str | None:
    if not breakdown:
        return None

    applied_dates = [row[0].schedule_date for row in breakdown]
    first_date = min(applied_dates)
    last_date = max(applied_dates)
    pending_before_by_id = pending_before_by_id or {}

    if len(breakdown) > 1:
        # Detailed per-day split for a few days (advance/partial).
        # For settling many days at once, use a compact summary — a long
        # "day1 ₹120; day2 ₹120; ..." string exceeds the 255-char remarks column
        # and the whole payment insert fails (e.g. ~38 days × ₹120 = ₹4560).
        if len(breakdown) <= 5:
            parts = []
            for schedule, _, _, penalty_paid, paid_total in breakdown:
                pending_before = pending_before_by_id.get(
                    schedule.id, paid_total
                )
                if paid_total >= pending_before - Decimal("0.001"):
                    if penalty_paid > ZERO:
                        parts.append(
                            f"{schedule.schedule_date} ₹{paid_total} paid "
                            f"(incl. ₹{penalty_paid} penalty)"
                        )
                    else:
                        parts.append(f"{schedule.schedule_date} ₹{paid_total} paid")
                else:
                    left = (pending_before - paid_total).quantize(TWOPLACES)
                    parts.append(
                        f"{schedule.schedule_date} ₹{paid_total} paid, ₹{left} pending"
                    )
            return f"Covers {len(breakdown)} day(s): " + "; ".join(parts)

        partial_days = 0
        for schedule, _, _, _, paid_total in breakdown:
            pending_before = pending_before_by_id.get(schedule.id, paid_total)
            if paid_total < pending_before - Decimal("0.001"):
                partial_days += 1
        note = (
            f"Covers {len(breakdown)} day(s) from {first_date} to {last_date}"
            f" · ₹{applied} applied"
        )
        if partial_days:
            note += f" ({partial_days} partial)"
        return note

    if applied < expected_total:
        pending_left = (expected_total - applied).quantize(TWOPLACES)
        return (
            f"Partial on {first_date}: paid ₹{applied}, ₹{pending_left} still pending"
        )

    if first_date != last_date:
        return f"Covers installment on {first_date}"
    return None


def _combine_remarks(coverage_note: str | None, user_remarks: str | None) -> str | None:
    user = (user_remarks or "").strip() or None
    if coverage_note and user:
        combined = f"{coverage_note}. {user}"
    else:
        combined = coverage_note or user
    if combined and len(combined) > _REMARKS_MAX_LEN:
        return combined[: _REMARKS_MAX_LEN - 1].rstrip() + "…"
    return combined


def _allocate_across_schedules(
    amount: Decimal,
    schedules: list[LoanSchedule],
    loan: Loan,
    all_schedules: list[LoanSchedule],
    as_of: date | None = None,
    settings=None,
    allocation_mode: str = "BOTH",
) -> tuple[
    Decimal,
    Decimal,
    Decimal,
    list[tuple[LoanSchedule, Decimal, Decimal, Decimal, Decimal]],
]:
    """
    Apply payment amount across schedules in the order provided
    (caller should prefer the clicked / payment_date day first).

    Returns total principal, total profit, total penalty, and per-schedule
    breakdown tuples: (schedule, principal, profit, penalty, paid_total).

    allocation_mode:
      BOTH         — profit → principal → penalty
      DUE_ONLY     — installment only (skip penalty)
      PENALTY_ONLY — penalty only (skip installment)
    """
    mode = normalize_allocation_mode(allocation_mode)
    as_of = as_of or date.today()
    payables = compute_loan_payables_for_loan(
        loan, all_schedules, as_of=as_of, settings=settings
    )

    remaining = amount.quantize(TWOPLACES)
    total_principal = ZERO
    total_profit = ZERO
    total_penalty = ZERO
    breakdown: list[tuple[LoanSchedule, Decimal, Decimal, Decimal, Decimal]] = []

    for schedule in schedules:
        if remaining <= ZERO:
            break

        payable = payables[schedule.id]
        if mode == "DUE_ONLY":
            pending = payable.installment_outstanding
        elif mode == "PENALTY_ONLY":
            pending = payable.penalty_outstanding
        else:
            pending = payable.total_payable
        if pending <= ZERO:
            continue

        profit_remaining = (schedule.expected_profit - schedule.paid_profit).quantize(
            TWOPLACES
        )
        principal_remaining = (
            schedule.expected_principal - schedule.paid_principal
        ).quantize(TWOPLACES)
        penalty_remaining = payable.penalty_outstanding

        alloc_amount = min(remaining, pending)
        principal_paid, profit_paid, penalty_paid = allocate_payment_amount(
            amount=alloc_amount,
            profit_remaining=profit_remaining,
            principal_remaining=principal_remaining,
            penalty_remaining=penalty_remaining,
            allocation_mode=mode,
        )
        # Installment portion recorded on paid_amount (excludes penalty).
        installment_paid = (principal_paid + profit_paid).quantize(TWOPLACES)
        paid_total = (installment_paid + penalty_paid).quantize(TWOPLACES)
        if paid_total <= ZERO:
            continue

        breakdown.append(
            (schedule, principal_paid, profit_paid, penalty_paid, paid_total)
        )
        total_principal += principal_paid
        total_profit += profit_paid
        total_penalty += penalty_paid
        remaining -= paid_total

    return (
        total_principal.quantize(TWOPLACES),
        total_profit.quantize(TWOPLACES),
        total_penalty.quantize(TWOPLACES),
        breakdown,
    )


def _create_daily_collection_payment(
    db: Session,
    payment: PaymentCreate,
    finance_owner_id: int,
    loan: Loan,
    collected_by_agent_id: int | None = None,
) -> Payment:
    amount = payment.amount_paid.quantize(TWOPLACES)

    if amount <= ZERO:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Payment amount must be greater than zero.",
        )

    as_of = date.today()
    mark_overdue_schedules(db, finance_owner_id, as_of)
    all_schedules = _loan_all_schedules(db, loan.id)
    settings = ensure_loan_penalty_from_settings(db, loan)

    allocation_mode = normalize_allocation_mode(
        getattr(payment, "allocation_mode", None)
    )
    schedules = _prepare_schedules_for_payment(
        db,
        loan,
        payment,
        amount,
        all_schedules=all_schedules,
        as_of=as_of,
        settings=settings,
    )
    schedules = _order_schedules_for_allocation(schedules, payment.payment_date)
    payables = compute_loan_payables_for_loan(
        loan, all_schedules, as_of=as_of, settings=settings
    )

    def _mode_pending(schedule_id: int) -> Decimal:
        payable = payables.get(schedule_id)
        if payable is None:
            return ZERO
        if allocation_mode == "DUE_ONLY":
            return payable.installment_outstanding
        if allocation_mode == "PENALTY_ONLY":
            return payable.penalty_outstanding
        return payable.total_payable

    pending_before_by_id = {s.id: _mode_pending(s.id) for s in schedules}
    expected_total = sum(pending_before_by_id.values(), ZERO).quantize(TWOPLACES)

    total_principal, total_profit, total_penalty, breakdown = _allocate_across_schedules(
        amount,
        schedules,
        loan,
        all_schedules,
        as_of=as_of,
        settings=settings,
        allocation_mode=allocation_mode,
    )

    if total_principal + total_profit + total_penalty <= ZERO:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Payment does not match any outstanding schedule amount.",
        )

    applied = (total_principal + total_profit + total_penalty).quantize(TWOPLACES)
    if applied != amount:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Could not fully apply the payment amount to selected installments.",
        )

    applied_dates = [row[0].schedule_date for row in breakdown]
    first_date = (
        payment.payment_date
        if payment.payment_date in applied_dates
        else min(applied_dates)
    )
    last_date = max(applied_dates)

    coverage_note = _payment_coverage_note(
        breakdown, expected_total, applied, pending_before_by_id
    )
    remarks = _combine_remarks(coverage_note, payment.remarks)

    loan.remaining_principal -= total_principal
    loan.total_principal_paid += total_principal
    loan.total_profit_paid = (loan.total_profit_paid or ZERO) + total_profit
    loan.total_interest_paid = loan.total_profit_paid
    loan.last_interest_calculated_on = last_date

    db_payment = Payment(
        finance_owner_id=finance_owner_id,
        loan_id=loan.id,
        payment_date=first_date,
        amount_paid=applied,
        interest_paid=total_profit,
        principal_paid=total_principal,
        payment_mode=payment.payment_mode,
        remarks=remarks,
        collected_by_agent_id=collected_by_agent_id,
        payment_reference=payment.payment_reference,
        is_locked=True,
    )
    db.add(db_payment)
    db.flush()

    allocation = PaymentAllocation(
        payment_id=db_payment.id,
        loan_id=loan.id,
        principal_amount=total_principal,
        profit_amount=total_profit,
        late_fee_amount=total_penalty,
        other_amount=ZERO,
        total_amount=applied,
    )
    db.add(allocation)

    recorded_on = business_today()
    for schedule, principal_paid, profit_paid, penalty_paid, paid_total in breakdown:
        installment_paid = (principal_paid + profit_paid).quantize(TWOPLACES)
        update_schedule_after_payment(
            schedule=schedule,
            principal_paid=principal_paid,
            profit_paid=profit_paid,
            amount_paid=installment_paid,
            penalty_paid=penalty_paid,
            loan=loan,
            all_schedules=all_schedules,
            as_of=as_of,
            settings=settings,
            paid_on=recorded_on,
        )

    # After schedules reflect this payment: close only if principal + late fees done.
    _maybe_close_daily_loan_after_payment(
        loan, all_schedules, as_of=as_of, settings=settings
    )

    if total_principal > ZERO:
        record_principal_recovery(
            db=db,
            finance_owner_id=finance_owner_id,
            loan_id=loan.id,
            payment_id=db_payment.id,
            amount=total_principal,
        )

    if total_profit > ZERO:
        record_profit_recognition(
            db=db,
            finance_owner_id=finance_owner_id,
            loan_id=loan.id,
            payment_id=db_payment.id,
            amount=total_profit,
        )

    if total_penalty > ZERO:
        record_penalty_recognition(
            db=db,
            finance_owner_id=finance_owner_id,
            loan_id=loan.id,
            payment_id=db_payment.id,
            amount=total_penalty,
        )

    if collected_by_agent_id is not None:
        from backend.app.services.agent_wallet_service import (
            credit_agent_wallet,
            payment_mode_to_channel,
        )

        credit_agent_wallet(
            db=db,
            agent_id=collected_by_agent_id,
            finance_owner_id=finance_owner_id,
            channel=payment_mode_to_channel(payment.payment_mode),
            amount=applied,
            payment_id=db_payment.id,
            payment_reference=payment.payment_reference,
            notes=remarks,
        )

    db.commit()
    db.refresh(db_payment)
    return db_payment


def create_payment(
    db: Session,
    payment: PaymentCreate,
    finance_owner_id: int,
    collected_by_agent_id: int | None = None,
):
    loan = (
        db.query(Loan)
        .filter(
            Loan.id == payment.loan_id,
            Loan.finance_owner_id == finance_owner_id,
        )
        .first()
    )

    if loan is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Loan not found.",
        )

    if loan.status == "CLOSED":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Loan is already closed.",
        )

    if loan.collection_model == CollectionModel.DAILY_COLLECTION.value:
        return _create_daily_collection_payment(
            db=db,
            payment=payment,
            finance_owner_id=finance_owner_id,
            loan=loan,
            collected_by_agent_id=collected_by_agent_id,
        )

    amount = Decimal(payment.amount_paid)

    if amount <= 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Payment amount must be greater than zero.",
        )

    due = calculate_outstanding_amount(
        loan=loan,
        payment_date=payment.payment_date,
    )

    interest_due = due["interest_due"]

    interest_paid = min(amount, interest_due)
    principal_paid = amount - interest_paid

    if principal_paid > loan.remaining_principal:
        principal_paid = loan.remaining_principal

    loan.remaining_principal -= principal_paid
    loan.total_principal_paid += principal_paid
    loan.total_interest_paid += interest_paid
    loan.last_interest_calculated_on = payment.payment_date

    if loan.remaining_principal <= Decimal("0.00"):
        loan.remaining_principal = Decimal("0.00")
        loan.status = "CLOSED"
        loan.closed_at = datetime.utcnow()

    db_payment = Payment(
        finance_owner_id=finance_owner_id,
        loan_id=loan.id,
        payment_date=payment.payment_date,
        amount_paid=payment.amount_paid,
        interest_paid=interest_paid,
        principal_paid=principal_paid,
        payment_mode=payment.payment_mode,
        remarks=payment.remarks,
        collected_by_agent_id=collected_by_agent_id,
        payment_reference=payment.payment_reference,
        is_locked=True,
    )

    db.add(db_payment)
    db.flush()

    if collected_by_agent_id is not None:
        from backend.app.services.agent_wallet_service import (
            credit_agent_wallet,
            payment_mode_to_channel,
        )

        credit_agent_wallet(
            db=db,
            agent_id=collected_by_agent_id,
            finance_owner_id=finance_owner_id,
            channel=payment_mode_to_channel(payment.payment_mode),
            amount=Decimal(payment.amount_paid).quantize(TWOPLACES),
            payment_id=db_payment.id,
            payment_reference=payment.payment_reference,
            notes=payment.remarks,
        )

    db.commit()
    db.refresh(db_payment)

    from backend.app.services.credit_score.score_service import refresh_customer_score_safe

    refresh_customer_score_safe(db, finance_owner_id, loan.customer_id)

    return db_payment


def get_payment_preview(
    db: Session,
    loan_id: int,
    finance_owner_id: int,
    payment_date: date,
    amount_paid: Decimal,
    schedule_dates: list[date] | None = None,
    allocation_mode: str | None = "BOTH",
):
    loan = (
        db.query(Loan)
        .filter(
            Loan.id == loan_id,
            Loan.finance_owner_id == finance_owner_id,
        )
        .first()
    )

    if loan is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Loan not found.",
        )

    amount = amount_paid.quantize(TWOPLACES)

    if loan.collection_model != CollectionModel.DAILY_COLLECTION.value:
        due = calculate_outstanding_amount(loan=loan, payment_date=payment_date)
        interest_due = due["interest_due"]
        interest_paid = min(amount, interest_due)
        principal_paid = min(amount - interest_paid, loan.remaining_principal)
        total = (principal_paid + interest_paid).quantize(TWOPLACES)
        return {
            "principal_amount": principal_paid.quantize(TWOPLACES),
            "profit_amount": interest_paid.quantize(TWOPLACES),
            "late_fee_amount": ZERO,
            "total_amount": total,
            "installment_count": 1,
            "unapplied_amount": (amount - total).quantize(TWOPLACES),
            "allocation_mode": None,
            "lines": [],
        }

    allocation_mode = normalize_allocation_mode(allocation_mode)
    preview_payment = PaymentCreate(
        loan_id=loan_id,
        payment_date=payment_date,
        amount_paid=amount,
        payment_mode="Cash",
        schedule_dates=schedule_dates,
        allocation_mode=allocation_mode,
    )
    as_of = date.today()
    mark_overdue_schedules(db, finance_owner_id, as_of)
    all_schedules = _loan_all_schedules(db, loan.id)
    settings = ensure_loan_penalty_from_settings(db, loan)
    schedules = _prepare_schedules_for_payment(
        db,
        loan,
        preview_payment,
        amount,
        all_schedules=all_schedules,
        as_of=as_of,
        settings=settings,
    )
    schedules = _order_schedules_for_allocation(schedules, payment_date)
    payables = compute_loan_payables_for_loan(
        loan, all_schedules, as_of=as_of, settings=settings
    )
    total_principal, total_profit, total_penalty, breakdown = _allocate_across_schedules(
        amount,
        schedules,
        loan,
        all_schedules,
        as_of=as_of,
        settings=settings,
        allocation_mode=allocation_mode,
    )
    applied = (total_principal + total_profit + total_penalty).quantize(TWOPLACES)

    applied_by_schedule = {
        s.id: (principal, profit, penalty, paid_total)
        for s, principal, profit, penalty, paid_total in breakdown
    }

    lines = []
    for schedule in schedules:
        payable = payables.get(schedule.id)
        if payable is None:
            continue
        if allocation_mode == "DUE_ONLY":
            pending_before = payable.installment_outstanding
        elif allocation_mode == "PENALTY_ONLY":
            pending_before = payable.penalty_outstanding
        else:
            pending_before = payable.total_payable
        applied_row = applied_by_schedule.get(schedule.id)
        if applied_row is None:
            continue
        principal_paid, profit_paid, penalty_paid, applied_amt = applied_row
        applied_amt = applied_amt.quantize(TWOPLACES)
        if applied_amt <= ZERO:
            continue
        remaining = (pending_before - applied_amt).quantize(TWOPLACES)
        if remaining <= ZERO and applied_amt > ZERO:
            status_after = "PAID"
        elif applied_amt > ZERO:
            status_after = "PARTIAL"
        else:
            status_after = schedule.status
        due_applied = (principal_paid + profit_paid).quantize(TWOPLACES)
        lines.append(
            {
                "schedule_date": schedule.schedule_date,
                "expected_pending": pending_before,
                "applied_amount": applied_amt,
                "remaining_pending": max(remaining, ZERO),
                "status_after": status_after,
                "due_applied": due_applied,
                "penalty_applied": penalty_paid.quantize(TWOPLACES),
            }
        )

    return {
        "principal_amount": total_principal,
        "profit_amount": total_profit,
        "late_fee_amount": total_penalty,
        "total_amount": applied,
        "installment_count": len(breakdown),
        "unapplied_amount": (amount - applied).quantize(TWOPLACES),
        "allocation_mode": allocation_mode,
        "lines": lines,
    }


def get_payment(
    db: Session,
    payment_id: int,
    finance_owner_id: int,
):
    payment = (
        db.query(Payment)
        .filter(
            Payment.id == payment_id,
            Payment.finance_owner_id == finance_owner_id,
        )
        .first()
    )

    if payment is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Payment not found.",
        )

    return payment


def get_loan_payments(
    db: Session,
    loan_id: int,
    finance_owner_id: int,
):
    return (
        db.query(Payment)
        .filter(
            Payment.loan_id == loan_id,
            Payment.finance_owner_id == finance_owner_id,
        )
        .order_by(Payment.payment_date.desc())
        .all()
    )


def delete_payment(
    db: Session,
    payment_id: int,
    finance_owner_id: int,
):
    payment = (
        db.query(Payment)
        .filter(
            Payment.id == payment_id,
            Payment.finance_owner_id == finance_owner_id,
        )
        .first()
    )

    if payment is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Payment not found.",
        )

    if payment.is_locked:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Locked payments cannot be deleted. Request a reversal from the owner.",
        )

    from backend.app.services.settlement_allocation_service import payment_has_allocations

    if payment_has_allocations(db, payment.id):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "This payment is linked to an approved settlement allocation and "
                "cannot be deleted."
            ),
        )

    loan = (
        db.query(Loan)
        .filter(
            Loan.id == payment.loan_id,
            Loan.finance_owner_id == finance_owner_id,
        )
        .first()
    )

    if loan is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Loan not found.",
        )

    if loan.collection_model == CollectionModel.DAILY_COLLECTION.value:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Payment deletion is not supported for daily collection loans yet.",
        )

    latest_payment = (
        db.query(Payment)
        .filter(
            Payment.loan_id == payment.loan_id,
            Payment.finance_owner_id == finance_owner_id,
        )
        .order_by(Payment.payment_date.desc(), Payment.id.desc())
        .first()
    )

    if latest_payment.id != payment.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only the latest payment can be deleted.",
        )

    loan.remaining_principal += payment.principal_paid
    loan.total_principal_paid -= payment.principal_paid
    loan.total_interest_paid -= payment.interest_paid

    previous_payment = (
        db.query(Payment)
        .filter(
            Payment.loan_id == loan.id,
            Payment.finance_owner_id == finance_owner_id,
            Payment.payment_date < payment.payment_date,
        )
        .order_by(Payment.payment_date.desc())
        .first()
    )

    if previous_payment:
        loan.last_interest_calculated_on = previous_payment.payment_date
    else:
        loan.last_interest_calculated_on = loan.issue_date

    if loan.status == "CLOSED":
        loan.status = "ACTIVE"
        loan.closed_at = None

    db.delete(payment)
    db.commit()

    return {
        "message": "Payment deleted successfully"
    }
