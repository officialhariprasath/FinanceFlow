import type { AllocationMode } from "../types/payment";
import type { UnpaidSchedule } from "../types/loan";

/** API may return YYYY-MM-DD or a full ISO datetime. */
export function normalizeScheduleDate(value: string): string {
  return String(value ?? "").slice(0, 10);
}

export function rowDueOutstanding(row: UnpaidSchedule): number {
  if (row.installment_outstanding != null && row.installment_outstanding !== "") {
    return Number(row.installment_outstanding);
  }
  const total = Number(row.total_payable ?? row.pending_amount);
  const penalty = Number(row.penalty_outstanding ?? 0);
  return Math.max(total - penalty, 0);
}

export function rowPenaltyOutstanding(row: UnpaidSchedule): number {
  return Number(row.penalty_outstanding ?? 0);
}

export function rowModeAmount(row: UnpaidSchedule, mode: AllocationMode): number {
  if (mode === "DUE_ONLY") return rowDueOutstanding(row);
  if (mode === "PENALTY_ONLY") return rowPenaltyOutstanding(row);
  return Number(row.total_payable ?? row.pending_amount);
}

export function sumPending(
  rows: UnpaidSchedule[],
  dates: string[],
  mode: AllocationMode
): number {
  const wanted = new Set(dates.map(normalizeScheduleDate));
  return rows
    .filter((r) => wanted.has(normalizeScheduleDate(r.schedule_date)))
    .reduce((sum, r) => sum + rowModeAmount(r, mode), 0);
}

/**
 * Pick unpaid days whose mode totals cover `target`.
 *
 * Without `preferDate`: earliest unpaid first (classic FIFO).
 * With `preferDate`: that day first, then earlier arrears (asc), then later days.
 * Returned dates are sorted ascending for stable checkbox UI.
 */
export function pickDatesForAmount(
  rows: UnpaidSchedule[],
  target: number,
  mode: AllocationMode,
  preferDate?: string | null
): string[] {
  if (!(target > 0)) return [];

  const eligible = rows.filter((r) => rowModeAmount(r, mode) > 0.009);
  if (eligible.length === 0) return [];

  const prefer = preferDate ? normalizeScheduleDate(preferDate) : "";
  const hasPrefer = Boolean(
    prefer &&
      eligible.some((r) => normalizeScheduleDate(r.schedule_date) === prefer)
  );

  let ordered: UnpaidSchedule[];
  if (hasPrefer) {
    const before = eligible.filter(
      (r) => normalizeScheduleDate(r.schedule_date) < prefer
    );
    const anchor = eligible.filter(
      (r) => normalizeScheduleDate(r.schedule_date) === prefer
    );
    const after = eligible.filter(
      (r) => normalizeScheduleDate(r.schedule_date) > prefer
    );
    ordered = [...anchor, ...before, ...after];
  } else {
    ordered = eligible;
  }

  let running = 0;
  const picked: string[] = [];
  for (const row of ordered) {
    picked.push(normalizeScheduleDate(row.schedule_date));
    running += rowModeAmount(row, mode);
    if (running >= target - 0.001) break;
  }
  return picked.sort();
}

/**
 * Auto-expand checkboxes only when the amount is manually locked
 * (amountFollowsSelection === false). When the user toggles / Clear / All,
 * amount follows selection — never fight their clicks.
 */
export function shouldAutoCoverAmount(opts: {
  amountFollowsSelection: boolean;
  amountNum: number;
  selectedTotal: number;
}): boolean {
  if (opts.amountFollowsSelection) return false;
  return opts.amountNum > opts.selectedTotal + 0.01;
}

export type DayApplicationStatus = "none" | "partial" | "covered";

export type DayApplication = {
  date: string;
  pending: number;
  applied: number;
  remaining: number;
  status: DayApplicationStatus;
};

/**
 * Spread `amount` across selected days in prefer-date order
 * (anchor → earlier arrears → later), matching backend allocation.
 */
export function allocateAmountToDates(
  rows: UnpaidSchedule[],
  selectedDates: string[],
  amount: number,
  mode: AllocationMode,
  preferDate?: string | null
): Record<string, DayApplication> {
  const wanted = new Set(selectedDates.map(normalizeScheduleDate));
  const selectedRows = rows.filter((r) =>
    wanted.has(normalizeScheduleDate(r.schedule_date))
  );

  const result: Record<string, DayApplication> = {};
  for (const row of selectedRows) {
    const date = normalizeScheduleDate(row.schedule_date);
    const pending = rowModeAmount(row, mode);
    result[date] = {
      date,
      pending,
      applied: 0,
      remaining: pending,
      status: "none",
    };
  }

  if (!(amount > 0) || selectedRows.length === 0) return result;

  const prefer = preferDate ? normalizeScheduleDate(preferDate) : "";
  const hasPrefer = Boolean(prefer && result[prefer]);
  let ordered: UnpaidSchedule[];
  if (hasPrefer) {
    const before = selectedRows
      .filter((r) => normalizeScheduleDate(r.schedule_date) < prefer)
      .sort((a, b) =>
        normalizeScheduleDate(a.schedule_date).localeCompare(
          normalizeScheduleDate(b.schedule_date)
        )
      );
    const anchor = selectedRows.filter(
      (r) => normalizeScheduleDate(r.schedule_date) === prefer
    );
    const after = selectedRows
      .filter((r) => normalizeScheduleDate(r.schedule_date) > prefer)
      .sort((a, b) =>
        normalizeScheduleDate(a.schedule_date).localeCompare(
          normalizeScheduleDate(b.schedule_date)
        )
      );
    ordered = [...anchor, ...before, ...after];
  } else {
    ordered = [...selectedRows].sort((a, b) =>
      normalizeScheduleDate(a.schedule_date).localeCompare(
        normalizeScheduleDate(b.schedule_date)
      )
    );
  }

  let remainingCash = amount;
  for (const row of ordered) {
    if (remainingCash <= 0.001) break;
    const date = normalizeScheduleDate(row.schedule_date);
    const pending = result[date].pending;
    if (pending <= 0.009) continue;
    const applied = Math.min(remainingCash, pending);
    const left = Math.max(pending - applied, 0);
    result[date] = {
      date,
      pending,
      applied,
      remaining: left,
      status: left <= 0.009 ? "covered" : applied > 0.009 ? "partial" : "none",
    };
    remainingCash -= applied;
  }

  return result;
}
