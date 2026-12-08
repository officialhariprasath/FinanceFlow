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

function sortByDate(rows, descending = false) {
  return [...rows].sort((a, b) => {
    const cmp = normalizeScheduleDate(a.schedule_date).localeCompare(
      normalizeScheduleDate(b.schedule_date)
    );
    return descending ? -cmp : cmp;
  });
}

function orderRowsForPicking(rows, prefer) {
  const anchor = rows.filter(
    (r) => normalizeScheduleDate(r.schedule_date) === prefer
  );
  const earlier = sortByDate(
    rows.filter((r) => normalizeScheduleDate(r.schedule_date) < prefer),
    true
  );
  const later = sortByDate(
    rows.filter((r) => normalizeScheduleDate(r.schedule_date) > prefer)
  );
  return [...anchor, ...earlier, ...later];
}

function orderRowsForAllocating(rows, prefer) {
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
    if (running + 0.001 >= target) {
      return [...picked].sort();
    }

    const sortedSeeds = [...picked].sort();
    const seedMin = sortedSeeds[0];
    const seedMax = sortedSeeds[sortedSeeds.length - 1];
    const extras = eligible
      .map((r) => normalizeScheduleDate(r.schedule_date))
      .filter((d) => !picked.has(d));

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

  const ordered = hasPrefer ? orderRowsForPicking(eligible, prefer) : eligible;

  let running = 0;
  const picked = [];
  for (const row of ordered) {
    picked.push(normalizeScheduleDate(row.schedule_date));
    running += rowModeAmount(row, mode);
    if (running >= target - 0.001) break;
  }
  return picked.sort();
}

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

// Click day 5 + ₹200 → cover 5, then previous day 4 (contiguous back)
assert(
  pickDatesForAmount(dues, 200, "BOTH", "2025-09-05").join(",") ===
    "2025-09-04,2025-09-05",
  "prefer day 5 + 200 → 4+5 contiguous"
);

assert(
  pickDatesForAmount(dues, 120, "BOTH", "2025-09-05").join(",") === "2025-09-05",
  "prefer exact"
);

// Multi-select 5+6 + ₹300 → keep 5+6, add previous 4
assert(
  pickDatesForAmount(dues, 300, "BOTH", "2025-09-06", [
    "2025-09-05",
    "2025-09-06",
  ]).join(",") === "2025-09-04,2025-09-05,2025-09-06",
  "multi keep + previous day"
);

// Screenshot bug: click 7 Sept with older small dues — must NOT skip 6
const sparse = [
  day("2025-09-01", 40),
  day("2025-09-02", 90),
  day("2025-09-04", 120),
  day("2025-09-05", 120),
  day("2025-09-06", 120),
  day("2025-09-07", 120),
];

const click7 = pickDatesForAmount(
  sparse,
  260,
  "BOTH",
  "2025-09-07",
  ["2025-09-07"]
);
assert(
  click7.join(",") === "2025-09-05,2025-09-06,2025-09-07",
  `click 7 + 260 should be 5+6+7 contiguous, got ${click7.join(",")}`
);
assert(!click7.includes("2025-09-01"), "must not jump to oldest 1 Sept");
assert(!click7.includes("2025-09-02"), "must not leave 6 empty for 2 Sept");

const split = allocateAmountToDates(
  sparse,
  click7,
  260,
  "BOTH",
  "2025-09-07"
);
assert(split["2025-09-07"].status === "covered", "7 covered");
assert(split["2025-09-06"].status === "covered", "6 covered");
assert(split["2025-09-05"].status === "partial", "5 partial surplus");
assert(Math.abs(split["2025-09-05"].applied - 20) < 0.01, "5 gets 20");

console.log("payment_selection_tests_ok");
