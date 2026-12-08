/**
 * Node smoke tests for Record Payment backfill helpers.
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

function orderDatesForBackfill(dates, preferDate, priorityDates) {
  const all = [...new Set(dates.map(normalizeScheduleDate).filter(Boolean))].sort();
  if (all.length === 0) return [];
  const prefer = preferDate ? normalizeScheduleDate(preferDate) : "";
  const priority = new Set(
    (priorityDates ?? []).map(normalizeScheduleDate).filter((d) => all.includes(d))
  );
  const ordered = [];
  if (prefer && all.includes(prefer)) ordered.push(prefer);
  for (const d of all) {
    if (d === prefer) continue;
    if (priority.has(d)) ordered.push(d);
  }
  for (const d of all) {
    if (!ordered.includes(d)) ordered.push(d);
  }
  return ordered;
}

function pickDatesForAmount(rows, target, mode, preferDate, seedDates) {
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
    if (running + 0.001 >= target) return [...picked].sort();
    const extras = eligible
      .map((r) => normalizeScheduleDate(r.schedule_date))
      .filter((d) => !picked.has(d))
      .sort();
    for (const d of extras) {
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
    ? orderDatesForBackfill(
        eligible.map((r) => normalizeScheduleDate(r.schedule_date)),
        prefer,
        [prefer]
      ).map((d) => eligible.find((r) => normalizeScheduleDate(r.schedule_date) === d))
    : eligible;

  let running = 0;
  const picked = [];
  for (const row of ordered) {
    if (!row) continue;
    picked.push(normalizeScheduleDate(row.schedule_date));
    running += rowModeAmount(row, mode);
    if (running >= target - 0.001) break;
  }
  return picked.sort();
}

function allocateAmountToDates(
  rows,
  selectedDates,
  amount,
  mode,
  preferDate,
  priorityDates
) {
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

  const orderedDates = orderDatesForBackfill(
    selectedDates,
    preferDate,
    priorityDates ?? (preferDate ? [preferDate] : null)
  );

  let remainingCash = amount;
  for (const date of orderedDates) {
    if (remainingCash <= 0.001) break;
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

function assert(cond, msg) {
  if (!cond) throw new Error(msg);
}

function day(d, amount) {
  return {
    schedule_date: d,
    total_payable: String(amount),
    pending_amount: String(amount),
    installment_outstanding: String(amount),
    penalty_outstanding: "0",
  };
}

const dues = [
  day("2025-09-03", 120),
  day("2025-09-04", 120),
  day("2025-09-05", 120),
  day("2025-09-06", 120),
];

assert(
  pickDatesForAmount(dues, 200, "BOTH").join(",") === "2025-09-03,2025-09-04",
  "FIFO without prefer"
);

// Click day 5 + ₹200 → 5 first, surplus to earliest (3)
assert(
  pickDatesForAmount(dues, 200, "BOTH", "2025-09-05", ["2025-09-05"]).join(
    ","
  ) === "2025-09-03,2025-09-05",
  "prefer 5 + 200 → 5 then earliest 3"
);

const split5 = allocateAmountToDates(
  dues,
  ["2025-09-03", "2025-09-05"],
  200,
  "BOTH",
  "2025-09-05",
  ["2025-09-05"]
);
assert(Math.abs(split5["2025-09-05"].applied - 120) < 0.01, "5 gets 120");
assert(Math.abs(split5["2025-09-03"].applied - 80) < 0.01, "3 gets 80");

// User story: click 7 Sept + ₹280 with sparse dues
const sparse = [
  day("2025-09-01", 40),
  day("2025-09-02", 90),
  day("2025-09-04", 120),
  day("2025-09-05", 120),
  day("2025-09-06", 120),
  day("2025-09-07", 120),
];

const pick7 = pickDatesForAmount(
  sparse,
  280,
  "BOTH",
  "2025-09-07",
  ["2025-09-07"]
);
assert(
  pick7.join(",") === "2025-09-01,2025-09-02,2025-09-04,2025-09-07",
  `click 7 + 280 selects 7 + oldest dues, got ${pick7.join(",")}`
);

const split7 = allocateAmountToDates(
  sparse,
  pick7,
  280,
  "BOTH",
  "2025-09-07",
  ["2025-09-07"]
);
assert(split7["2025-09-07"].status === "covered", "7 filled first");
assert(Math.abs(split7["2025-09-07"].applied - 120) < 0.01, "7 = 120");
assert(Math.abs(split7["2025-09-01"].applied - 40) < 0.01, "1 = 40");
assert(Math.abs(split7["2025-09-02"].applied - 90) < 0.01, "2 = 90");
assert(Math.abs(split7["2025-09-04"].applied - 30) < 0.01, "4 = 30 partial");
assert(Math.abs(split7["2025-09-04"].remaining - 90) < 0.01, "4 left 90");

// Multi-select 5+6 + ₹300 → keep chosen, add earliest 3; pay 6 then 5 then 3
const multiPick = pickDatesForAmount(
  dues,
  300,
  "BOTH",
  "2025-09-06",
  ["2025-09-05", "2025-09-06"]
);
assert(
  multiPick.join(",") === "2025-09-03,2025-09-05,2025-09-06",
  `multi pick got ${multiPick.join(",")}`
);

const multiSplit = allocateAmountToDates(
  dues,
  multiPick,
  300,
  "BOTH",
  "2025-09-06",
  ["2025-09-05", "2025-09-06"]
);
assert(Math.abs(multiSplit["2025-09-06"].applied - 120) < 0.01, "6 first");
assert(Math.abs(multiSplit["2025-09-05"].applied - 120) < 0.01, "5 next");
assert(Math.abs(multiSplit["2025-09-03"].applied - 60) < 0.01, "3 surplus");

assert(
  orderDatesForBackfill(
    ["2025-09-01", "2025-09-02", "2025-09-07"],
    "2025-09-07",
    ["2025-09-07"]
  ).join(",") === "2025-09-07,2025-09-01,2025-09-02",
  "order prefer then oldest"
);

console.log("payment_selection_tests_ok");
