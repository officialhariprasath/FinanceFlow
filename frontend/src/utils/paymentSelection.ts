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

function sortByDate(
  rows: UnpaidSchedule[],
  descending = false
): UnpaidSchedule[] {
  return [...rows].sort((a, b) => {
    const cmp = normalizeScheduleDate(a.schedule_date).localeCompare(
      normalizeScheduleDate(b.schedule_date)
    );
    return descending ? -cmp : cmp;
  });
}

/** Discover which days to select: clicked day, then previous days, then later. */
function orderRowsForPicking(
  rows: UnpaidSchedule[],
  prefer: string
): UnpaidSchedule[] {
  const anchor = rows.filter(
    (r) => normalizeScheduleDate(r.schedule_date) === prefer
  );
  // Walk backward from the clicked day (6 before 5 before 1), never oldest-first.
  const earlier = sortByDate(
    rows.filter((r) => normalizeScheduleDate(r.schedule_date) < prefer),
    true
  );
  const later = sortByDate(
    rows.filter((r) => normalizeScheduleDate(r.schedule_date) > prefer)
  );
  return [...anchor, ...earlier, ...later];
}

/**
 * Apply cash on an already-chosen set: clicked day, then later chosen days,
 * then earlier days newest-first so multi-select stays covered before arrears.
 */
function orderRowsForAllocating(
  rows: UnpaidSchedule[],
  prefer: string
): UnpaidSchedule[] {
  const anchor = rows.filter(
    (r) => normalizeScheduleDate(r.schedule_date) === prefer
  );
  const later = sortByDate(
    rows.filter((r) => normalizeScheduleDate(r.schedule_date) > prefer)
  );
  const earlier = sortByDate(
    rows.filter((r) => normalizeScheduleDate(r.schedule_date) < prefer),
    true
  );
  return [...anchor, ...later, ...earlier];
}

/**
 * Pick unpaid days whose mode totals cover `target`.
 *
 * Without `preferDate`: earliest unpaid first (classic FIFO).
 * With `preferDate`: that day first, then previous unpaid days, then later.
 * With `seedDates`: never drop the user's multi-selection — only add days
 * until the amount is covered (previous day before the selection first).
 * Returned dates are sorted ascending for stable checkbox UI.
 */
export function pickDatesForAmount(
  rows: UnpaidSchedule[],
  target: number,
  mode: AllocationMode,
  preferDate?: string | null,
  seedDates?: string[] | null
): string[] {
  if (!(target > 0)) return [];

  const eligible = rows.filter((r) => rowModeAmount(r, mode) > 0.009);
  if (eligible.length === 0) return [];

  const seeds = [
    ...new Set((seedDates ?? []).map(normalizeScheduleDate).filter(Boolean)),
  ].filter((d) =>
    eligible.some((r) => normalizeScheduleDate(r.schedule_date) === d)
  );

  if (seeds.length > 0) {
    const picked = new Set(seeds);
    let running = sumPending(rows, seeds, mode);
    if (running + 0.001 >= target) {
      return [...picked].sort();
    }

    const sortedSeeds = [...picked].sort();
    const seedMin = sortedSeeds[0];
    const seedMax = sortedSeeds[sortedSeeds.length - 1];
    const extras = eligible
      .map((r) => normalizeScheduleDate(r.schedule_date))
      .filter((d) => !picked.has(d));

    // Surplus walks backward from the selection (day before first), fills gaps,
    // then later days — never jumps to the oldest unpaid while skipping neighbors.
    const earlier = extras
      .filter((d) => d < seedMin)
      .sort()
      .reverse();
    const between = extras.filter((d) => d > seedMin && d < seedMax).sort();
    const later = extras.filter((d) => d > seedMax).sort();
    const expandOrder = [...earlier, ...between, ...later];

    for (const d of expandOrder) {
      if (running + 0.001 >= target) break;
      picked.add(d);
      running += sumPending(rows, [d], mode);
    }
    return [...picked].sort();
  }

  const prefer = preferDate ? normalizeScheduleDate(preferDate) : "";
  const hasPrefer = Boolean(
    prefer &&
      eligible.some((r) => normalizeScheduleDate(r.schedule_date) === prefer)
  );

  const ordered = hasPrefer
    ? orderRowsForPicking(eligible, prefer)
    : eligible;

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
  const ordered = hasPrefer
    ? orderRowsForAllocating(selectedRows, prefer)
    : sortByDate(selectedRows);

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
