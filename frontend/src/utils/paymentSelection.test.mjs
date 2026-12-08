/**
 * Node smoke tests for Record Payment selection helpers.
 * Run: node frontend/src/utils/paymentSelection.test.mjs
 */

function normalizeScheduleDate(value) {
  return String(value ?? "").slice(0, 10);
}

function rowDueOutstanding(row) {
  if (row.installment_outstanding != null && row.installment_outstanding !== "") {
    return Number(row.installment_outstanding);
  }
  const total = Number(row.total_payable ?? row.pending_amount);
  const penalty = Number(row.penalty_outstanding ?? 0);
  return Math.max(total - penalty, 0);
}

function rowPenaltyOutstanding(row) {
  return Number(row.penalty_outstanding ?? 0);
}

function rowModeAmount(row, mode) {
  if (mode === "DUE_ONLY") return rowDueOutstanding(row);
  if (mode === "PENALTY_ONLY") return rowPenaltyOutstanding(row);
  return Number(row.total_payable ?? row.pending_amount);
}

function sumPending(rows, dates, mode) {
  const wanted = new Set(dates.map(normalizeScheduleDate));
  return rows
    .filter((r) => wanted.has(normalizeScheduleDate(r.schedule_date)))
    .reduce((sum, r) => sum + rowModeAmount(r, mode), 0);
}

function pickDatesForAmount(rows, target, mode, preferDate) {
  if (!(target > 0)) return [];

  const eligible = rows.filter((r) => rowModeAmount(r, mode) > 0.009);
  if (eligible.length === 0) return [];

  const prefer = preferDate ? normalizeScheduleDate(preferDate) : "";
  const hasPrefer = Boolean(
    prefer &&
      eligible.some((r) => normalizeScheduleDate(r.schedule_date) === prefer)
  );

  let ordered;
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
  const picked = [];
  for (const row of ordered) {
    picked.push(normalizeScheduleDate(row.schedule_date));
    running += rowModeAmount(row, mode);
    if (running >= target - 0.001) break;
  }
  return picked.sort();
}

function shouldAutoCoverAmount({ amountFollowsSelection, amountNum, selectedTotal }) {
  if (amountFollowsSelection) return false;
  return amountNum > selectedTotal + 0.01;
}

function assert(cond, msg) {
  if (!cond) throw new Error(msg);
}

const rows = [
  {
    schedule_date: "2025-09-01",
    total_payable: "40",
    pending_amount: "40",
    installment_outstanding: "40",
    penalty_outstanding: "0",
  },
  {
    schedule_date: "2025-09-02T00:00:00",
    total_payable: "120",
    pending_amount: "120",
    installment_outstanding: "120",
    penalty_outstanding: "0",
  },
  {
    schedule_date: "2025-09-03",
    total_payable: "120",
    pending_amount: "120",
    installment_outstanding: "120",
    penalty_outstanding: "0",
  },
];

// normalize
assert(normalizeScheduleDate("2025-09-02T00:00:00") === "2025-09-02", "normalize iso");

// pick covers amount across days
const picked160 = pickDatesForAmount(rows, 160, "BOTH");
assert(picked160.length === 2, `expected 2 days for 160, got ${picked160.length}`);
assert(picked160[0] === "2025-09-01" && picked160[1] === "2025-09-02", "order");

// sum uses normalized dates
assert(
  Math.abs(sumPending(rows, ["2025-09-02"], "BOTH") - 120) < 0.01,
  "sum with normalized date"
);

// CRITICAL: after Clear / uncheck, amount follows selection → never auto-reselect
assert(
  shouldAutoCoverAmount({
    amountFollowsSelection: true,
    amountNum: 5800,
    selectedTotal: 0,
  }) === false,
  "must NOT auto-cover when amount follows selection (Clear/uncheck)"
);

assert(
  shouldAutoCoverAmount({
    amountFollowsSelection: true,
    amountNum: 5800,
    selectedTotal: 40,
  }) === false,
  "must NOT auto-cover after unchecking while following selection"
);

// Manual amount higher than selection → may auto-cover
assert(
  shouldAutoCoverAmount({
    amountFollowsSelection: false,
    amountNum: 5800,
    selectedTotal: 40,
  }) === true,
  "auto-cover when amount is locked and higher than selection"
);

assert(
  shouldAutoCoverAmount({
    amountFollowsSelection: false,
    amountNum: 40,
    selectedTotal: 40,
  }) === false,
  "no auto-cover when amount matches selection"
);

// Simulate Clear then guard
let selected = pickDatesForAmount(rows, 280, "BOTH");
assert(selected.length === 3, "initial cover all");
const amountFollowsSelection = true; // Clear/toggle sets this
selected = []; // Clear
assert(
  shouldAutoCoverAmount({
    amountFollowsSelection,
    amountNum: 280,
    selectedTotal: sumPending(rows, selected, "BOTH"),
  }) === false,
  "Clear must not be undone by auto-cover"
);

// Click day 3 (Sep 3) and type 160 → keep day 3, surplus to earliest (Sep 1)
const dues = [
  {
    schedule_date: "2025-09-03",
    total_payable: "120",
    pending_amount: "120",
    installment_outstanding: "120",
    penalty_outstanding: "0",
  },
  {
    schedule_date: "2025-09-04",
    total_payable: "120",
    pending_amount: "120",
    installment_outstanding: "120",
    penalty_outstanding: "0",
  },
  {
    schedule_date: "2025-09-05",
    total_payable: "120",
    pending_amount: "120",
    installment_outstanding: "120",
    penalty_outstanding: "0",
  },
  {
    schedule_date: "2025-09-06",
    total_payable: "120",
    pending_amount: "120",
    installment_outstanding: "120",
    penalty_outstanding: "0",
  },
];

const fifo200 = pickDatesForAmount(dues, 200, "BOTH");
assert(
  fifo200.join(",") === "2025-09-03,2025-09-04",
  `FIFO without prefer should be 3+4, got ${fifo200.join(",")}`
);

const prefer5 = pickDatesForAmount(dues, 200, "BOTH", "2025-09-05");
assert(
  prefer5.join(",") === "2025-09-03,2025-09-05",
  `prefer day 5 + ₹200 should select 3+5, got ${prefer5.join(",")}`
);
assert(
  !prefer5.includes("2025-09-04"),
  "prefer day 5 must NOT auto-select day 4 for ₹200"
);

const prefer5exact = pickDatesForAmount(dues, 120, "BOTH", "2025-09-05");
assert(
  prefer5exact.join(",") === "2025-09-05",
  `prefer day 5 + ₹120 should be day 5 only, got ${prefer5exact.join(",")}`
);

const prefer5big = pickDatesForAmount(dues, 360, "BOTH", "2025-09-05");
assert(
  prefer5big.join(",") === "2025-09-03,2025-09-04,2025-09-05",
  `prefer day 5 + ₹360 should be 3+4+5, got ${prefer5big.join(",")}`
);

function allocateAmountToDates(rows, selectedDates, amount, mode, preferDate) {
  const wanted = new Set(selectedDates.map(normalizeScheduleDate));
  const selectedRows = rows.filter((r) =>
    wanted.has(normalizeScheduleDate(r.schedule_date))
  );
  const result = {};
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
  let ordered;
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

const split200 = allocateAmountToDates(
  dues,
  ["2025-09-03", "2025-09-05"],
  200,
  "BOTH",
  "2025-09-05"
);
assert(split200["2025-09-05"].status === "covered", "day 5 covered");
assert(Math.abs(split200["2025-09-05"].applied - 120) < 0.01, "day 5 gets 120");
assert(split200["2025-09-03"].status === "partial", "day 3 partial");
assert(Math.abs(split200["2025-09-03"].applied - 80) < 0.01, "day 3 gets 80");
assert(Math.abs(split200["2025-09-03"].remaining - 40) < 0.01, "day 3 left 40");

console.log("payment_selection_tests_ok");
