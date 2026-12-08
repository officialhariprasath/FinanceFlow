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
    rows.filter((r) => normalizeScheduleDate(r.schedule_date) < prefer)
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

    const earlier = extras.filter((d) => d < seedMin).sort();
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

function shouldAutoCoverAmount({ amountFollowsSelection, amountNum, selectedTotal }) {
  if (amountFollowsSelection) return false;
  return amountNum > selectedTotal + 0.01;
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

assert(normalizeScheduleDate("2025-09-02T00:00:00") === "2025-09-02", "normalize iso");

const picked160 = pickDatesForAmount(rows, 160, "BOTH");
assert(picked160.length === 2, `expected 2 days for 160, got ${picked160.length}`);
assert(picked160[0] === "2025-09-01" && picked160[1] === "2025-09-02", "order");

assert(
  Math.abs(sumPending(rows, ["2025-09-02"], "BOTH") - 120) < 0.01,
  "sum with normalized date"
);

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
    amountFollowsSelection: false,
    amountNum: 5800,
    selectedTotal: 40,
  }) === true,
  "auto-cover when amount is locked and higher than selection"
);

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

assert(
  pickDatesForAmount(dues, 200, "BOTH").join(",") === "2025-09-03,2025-09-04",
  "FIFO without prefer"
);

assert(
  pickDatesForAmount(dues, 200, "BOTH", "2025-09-05").join(",") ===
    "2025-09-03,2025-09-05",
  "single prefer day 5 + 200 → 3+5"
);

assert(
  pickDatesForAmount(dues, 120, "BOTH", "2025-09-05").join(",") === "2025-09-05",
  "single prefer exact"
);

const multi300 = pickDatesForAmount(
  dues,
  300,
  "BOTH",
  "2025-09-06",
  ["2025-09-05", "2025-09-06"]
);
assert(
  multi300.join(",") === "2025-09-03,2025-09-05,2025-09-06",
  `multi 5+6 + 300 keep selection + earliest, got ${multi300.join(",")}`
);
assert(!multi300.includes("2025-09-04"), "must not replace with FIFO 3+4");

assert(
  pickDatesForAmount(dues, 200, "BOTH", "2025-09-06", [
    "2025-09-05",
    "2025-09-06",
  ]).join(",") === "2025-09-05,2025-09-06",
  "under-selected-total keeps seeds"
);

const split200 = allocateAmountToDates(
  dues,
  ["2025-09-03", "2025-09-05"],
  200,
  "BOTH",
  "2025-09-05"
);
assert(split200["2025-09-05"].status === "covered", "day 5 covered");
assert(Math.abs(split200["2025-09-05"].applied - 120) < 0.01, "day 5 = 120");
assert(split200["2025-09-03"].status === "partial", "day 3 partial");
assert(Math.abs(split200["2025-09-03"].applied - 80) < 0.01, "day 3 = 80");

const splitMulti = allocateAmountToDates(
  dues,
  ["2025-09-03", "2025-09-05", "2025-09-06"],
  300,
  "BOTH",
  "2025-09-06"
);
assert(splitMulti["2025-09-06"].status === "covered", "day 6 covered");
assert(splitMulti["2025-09-05"].status === "covered", "day 5 covered");
assert(splitMulti["2025-09-03"].status === "partial", "day 3 surplus");
assert(Math.abs(splitMulti["2025-09-03"].applied - 60) < 0.01, "day 3 = 60");

console.log("payment_selection_tests_ok");
