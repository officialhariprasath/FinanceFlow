import { useEffect, useMemo, useRef, useState } from "react";
import { createPayment, previewPayment } from "../../services/paymentService";
import { getUnpaidSchedules } from "../../services/loanService";
import { useAuth } from "../../context/AuthContext";
import type { AllocationMode, PaymentCreate } from "../../types/payment";
import type { UnpaidSchedule } from "../../types/loan";
import { fmt } from "../../utils/fmt";
import { useToast } from "../../context/ToastContext";
import {
  allocateAmountToDates,
  normalizeScheduleDate,
  orderDatesForBackfill,
  pickDatesForAmount,
  rowDueOutstanding,
  rowModeAmount,
  rowPenaltyOutstanding,
  shouldAutoCoverAmount,
  sumPending,
  type DayApplication,
} from "../../utils/paymentSelection";

const PAYMENT_MODES = ["Cash", "UPI", "Bank Transfer", "Cheque"];

const ALLOCATION_OPTIONS: { value: AllocationMode; label: string; hint: string }[] = [
  { value: "DUE_ONLY", label: "Due only", hint: "Collect installment only; leave penalty" },
  { value: "PENALTY_ONLY", label: "Penalty only", hint: "Collect penalty only; leave due" },
  { value: "BOTH", label: "Due + Penalty", hint: "Apply to installment then penalty" },
];

interface Props {
  loanId: number;
  onClose: () => void;
  onSuccess: () => void;
  collectionModel?: string;
  defaultAmount?: string;
  defaultScheduleDate?: string;
}

type PreviewLine = {
  schedule_date: string;
  expected_pending: string;
  applied_amount: string;
  remaining_pending: string;
  status_after: string;
  due_applied?: string;
  penalty_applied?: string;
};

type Preview = {
  principal_amount: string;
  profit_amount: string;
  late_fee_amount?: string;
  total_amount: string;
  installment_count?: number;
  unapplied_amount?: string;
  allocation_mode?: string;
  lines?: PreviewLine[];
};

function formatShortDate(iso: string): string {
  return new Date(normalizeScheduleDate(iso) + "T00:00:00").toLocaleDateString("en-IN", {
    day: "numeric",
    month: "short",
  });
}

function formatWeekdayDate(iso: string): string {
  return new Date(normalizeScheduleDate(iso) + "T00:00:00").toLocaleDateString("en-IN", {
    weekday: "short",
    day: "numeric",
    month: "short",
  });
}

function statusTag(row: UnpaidSchedule): string {
  if (row.is_today) return "Today";
  if (row.is_future) return "Advance";
  if (row.within_grace) return "Grace";
  if (row.status === "OVERDUE") return "Overdue";
  if (row.status === "PARTIAL") return "Partial";
  return row.status;
}

function ScheduleRowContent({
  row,
  selected,
  mode,
  application,
}: {
  row: UnpaidSchedule;
  selected: boolean;
  mode: AllocationMode;
  application?: DayApplication | null;
}) {
  const due = rowDueOutstanding(row);
  const penalty = rowPenaltyOutstanding(row);
  const payable = Number(row.total_payable ?? row.pending_amount);
  const hasSplit = Boolean(selected && application && application.applied > 0.009);

  // Mode colors when selected but cash not yet split onto this day.
  // When cash is applied: green = covered portion, amber = still pending.
  const dueClass = !selected
    ? "text-slate-700 dark:text-slate-200"
    : hasSplit
      ? "text-slate-600 dark:text-slate-300"
      : mode === "PENALTY_ONLY"
        ? "text-amber-700 dark:text-amber-300"
        : "text-green-700 dark:text-green-300";

  const penaltyClass = !selected
    ? "text-slate-700 dark:text-slate-200"
    : hasSplit
      ? "text-slate-600 dark:text-slate-300"
      : mode === "DUE_ONLY"
        ? "text-amber-700 dark:text-amber-300"
        : "text-green-700 dark:text-green-300";

  return (
    <span className="min-w-0 flex-1">
      <span className="flex flex-wrap items-center gap-1.5">
        <span className="font-medium text-slate-800 dark:text-slate-100">
          {formatWeekdayDate(row.schedule_date)}
          <span className="ml-1 text-xs font-normal text-slate-500">
            · {statusTag(row)}
          </span>
        </span>
        {hasSplit && application?.status === "covered" && (
          <span className="inline-flex shrink-0 whitespace-nowrap rounded bg-emerald-100 px-1.5 py-0.5 text-[11px] font-semibold text-emerald-800 dark:bg-emerald-900/40 dark:text-emerald-200">
            Covered {fmt(application.applied)}
          </span>
        )}
        {hasSplit && application?.status === "partial" && (
          <span className="inline-flex max-w-full flex-wrap gap-1">
            <span className="inline-flex shrink-0 whitespace-nowrap rounded bg-emerald-100 px-1.5 py-0.5 text-[11px] font-semibold text-emerald-800 dark:bg-emerald-900/40 dark:text-emerald-200">
              Applied {fmt(application.applied)}
            </span>
            <span className="inline-flex shrink-0 whitespace-nowrap rounded bg-amber-100 px-1.5 py-0.5 text-[11px] font-semibold text-amber-900 dark:bg-amber-900/40 dark:text-amber-200">
              Left {fmt(application.remaining)}
            </span>
          </span>
        )}
      </span>
      <p className="mt-0.5 text-xs">
        <span className={dueClass}>Due {fmt(due)}</span>
        <span className="text-slate-400"> + </span>
        <span className={penaltyClass}>Penalty {fmt(penalty)}</span>
        <span className="text-slate-500">
          {" "}
          = {fmt(payable)} payable
        </span>
      </p>
      {hasSplit && application?.status === "partial" && (
        <p className="mt-0.5 text-[11px] text-amber-800 dark:text-amber-200">
          Partial on this day — {fmt(application.applied)} of {fmt(application.pending)}{" "}
          from this payment
        </p>
      )}
      {hasSplit && application?.status === "covered" && (
        <p className="mt-0.5 text-[11px] text-emerald-800 dark:text-emerald-200">
          This day is fully covered by the amount entered
        </p>
      )}
      {!hasSplit && mode === "DUE_ONLY" && due <= 0.009 && penalty > 0.009 && (
        <p className="mt-0.5 text-[11px] text-amber-700">Due cleared — only penalty left</p>
      )}
      {!hasSplit && mode === "PENALTY_ONLY" && penalty <= 0.009 && due > 0.009 && (
        <p className="mt-0.5 text-[11px] text-amber-700">No penalty — only due left</p>
      )}
    </span>
  );
}

export default function RecordPaymentModal({
  loanId,
  onClose,
  onSuccess,
  collectionModel = "STANDARD",
  defaultAmount = "",
  defaultScheduleDate = "",
}: Props) {
  const { session } = useAuth();
  const toast = useToast();
  const isAgent = session && !session.is_owner;
  const isInstallment = collectionModel === "DAILY_COLLECTION";

  const today = new Date().toISOString().split("T")[0];
  const [unpaidSchedules, setUnpaidSchedules] = useState<UnpaidSchedule[]>([]);
  const [schedulesLoading, setSchedulesLoading] = useState(isInstallment);
  const [selectedDates, setSelectedDates] = useState<string[]>([]);
  const [allocationMode, setAllocationMode] = useState<AllocationMode>("BOTH");
  /** When true, amount follows selection/mode totals. Manual amount edits turn this off. */
  const amountFollowsSelection = useRef(true);
  /** Clicked / collection day — paid first; surplus backfills from first due. */
  const anchorDate = useRef(
    defaultScheduleDate ? normalizeScheduleDate(defaultScheduleDate) : ""
  );
  /** Days the user explicitly chose (not auto-added backfill days). */
  const [priorityDates, setPriorityDates] = useState<string[]>(
    defaultScheduleDate ? [normalizeScheduleDate(defaultScheduleDate)] : []
  );

  const [form, setForm] = useState<PaymentCreate>({
    loan_id: loanId,
    payment_date: defaultScheduleDate || today,
    amount_paid: defaultAmount,
    payment_mode: "Cash",
    remarks: "",
    payment_reference: "",
    allocation_mode: "BOTH",
  });

  const [preview, setPreview] = useState<Preview | null>(null);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [saving, setSaving] = useState(false);
  const [apiError, setApiError] = useState("");

  const selectedTotal = useMemo(
    () => sumPending(unpaidSchedules, selectedDates, allocationMode),
    [unpaidSchedules, selectedDates, allocationMode]
  );

  const amountNum = Number(form.amount_paid) || 0;

  const preferForAllocation = useMemo(() => {
    if (anchorDate.current && selectedDates.includes(anchorDate.current)) {
      return anchorDate.current;
    }
    return selectedDates[0] || form.payment_date || null;
  }, [selectedDates, form.payment_date, amountNum, selectedTotal]);

  const dayApplications = useMemo(
    () =>
      allocateAmountToDates(
        unpaidSchedules,
        selectedDates,
        amountNum,
        allocationMode,
        preferForAllocation,
        priorityDates
      ),
    [
      unpaidSchedules,
      selectedDates,
      amountNum,
      allocationMode,
      preferForAllocation,
      priorityDates,
    ]
  );

  const orderedScheduleDates = useMemo(
    () =>
      orderDatesForBackfill(
        selectedDates,
        preferForAllocation,
        priorityDates
      ),
    [selectedDates, preferForAllocation, priorityDates]
  );
  const isPartial =
    isInstallment &&
    selectedDates.length > 0 &&
    amountNum > 0 &&
    amountNum + 0.001 < selectedTotal;
  const isOverSelected =
    isInstallment &&
    selectedDates.length > 0 &&
    amountNum > selectedTotal + 0.01;

  useEffect(() => {
    if (!isInstallment) return;
    setSchedulesLoading(true);
    getUnpaidSchedules(loanId)
      .then((rows) => {
        if (rows.length === 0) {
          setUnpaidSchedules([]);
          return;
        }

        // Prefer every open day so checkboxes match the calculated total.
        // If a cash amount / single collection day is provided, cover that amount.
        const normalizedRows = rows.map((r) => ({
          ...r,
          schedule_date: normalizeScheduleDate(r.schedule_date),
        }));
        setUnpaidSchedules(normalizedRows);

        const targetAmount = Number(defaultAmount);
        const defaultDay = defaultScheduleDate
          ? normalizeScheduleDate(defaultScheduleDate)
          : "";
        anchorDate.current = defaultDay;
        let initial: string[];
        let priority: string[] = defaultDay ? [defaultDay] : [];
        if (targetAmount > 0) {
          initial = pickDatesForAmount(
            normalizedRows,
            targetAmount,
            "BOTH",
            defaultDay || null,
            defaultDay ? [defaultDay] : null
          );
          if (initial.length === 0) {
            initial = defaultDay
              ? [defaultDay]
              : [normalizedRows[0].schedule_date];
          }
          priority = defaultDay ? [defaultDay] : initial.slice(0, 1);
          amountFollowsSelection.current = false;
        } else if (
          defaultDay &&
          normalizedRows.some((r) => r.schedule_date === defaultDay)
        ) {
          initial = [defaultDay];
          priority = [defaultDay];
          amountFollowsSelection.current = true;
        } else {
          initial = normalizedRows
            .filter((r) => rowModeAmount(r, "BOTH") > 0.009)
            .map((r) => r.schedule_date);
          if (initial.length === 0) {
            initial = [normalizedRows[0].schedule_date];
          }
          priority = initial;
          amountFollowsSelection.current = true;
        }

        setPriorityDates(priority);
        setSelectedDates(initial);
        const total = sumPending(normalizedRows, initial, "BOTH");
        const payDate =
          (defaultDay && initial.includes(defaultDay) && defaultDay) ||
          initial[0];
        setForm((prev) => ({
          ...prev,
          payment_date: payDate,
          amount_paid:
            targetAmount > 0
              ? Number(defaultAmount).toFixed(2)
              : total > 0
                ? total.toFixed(2)
                : "",
          allocation_mode: "BOTH",
        }));
      })
      .catch(() => setUnpaidSchedules([]))
      .finally(() => setSchedulesLoading(false));
  }, [loanId, isInstallment, defaultScheduleDate, defaultAmount]);

  // Keep amount in sync with selection when user hasn't manually overridden it.
  useEffect(() => {
    if (!isInstallment) return;
    const prefer =
      (anchorDate.current && selectedDates.includes(anchorDate.current)
        ? anchorDate.current
        : selectedDates[0]) || "";
    setForm((prev) => ({
      ...prev,
      payment_date: prefer || prev.payment_date,
      schedule_dates: orderedScheduleDates,
      allocation_mode: allocationMode,
      amount_paid: amountFollowsSelection.current
        ? selectedTotal > 0
          ? selectedTotal.toFixed(2)
          : ""
        : prev.amount_paid,
    }));
  }, [
    selectedDates,
    selectedTotal,
    isInstallment,
    allocationMode,
    orderedScheduleDates,
  ]);

  // Cover a locked (manual) amount only — never fight Clear / All / uncheck,
  // which set amountFollowsSelection=true so cash follows the checkboxes.
  useEffect(() => {
    if (!isInstallment || schedulesLoading || unpaidSchedules.length === 0) return;
    if (
      !shouldAutoCoverAmount({
        amountFollowsSelection: amountFollowsSelection.current,
        amountNum,
        selectedTotal,
      })
    ) {
      return;
    }
    const prefer =
      (anchorDate.current && selectedDates.includes(anchorDate.current)
        ? anchorDate.current
        : selectedDates[0]) ||
      anchorDate.current ||
      null;
    // Keep user-chosen days as priority; only add oldest dues for surplus.
    const seeds =
      priorityDates.length > 0
        ? priorityDates.filter((d) => selectedDates.includes(d))
        : selectedDates;
    const seedForPick = seeds.length > 0 ? seeds : selectedDates;
    if (seedForPick.length > 0 && priorityDates.length === 0) {
      setPriorityDates(seedForPick);
    }
    const picked = pickDatesForAmount(
      unpaidSchedules,
      amountNum,
      allocationMode,
      prefer,
      seedForPick
    );
    if (picked.length === 0) return;
    const same =
      picked.length === selectedDates.length &&
      picked.every((d, i) => d === selectedDates[i]);
    if (same) return;
    setSelectedDates(picked);
  }, [
    isInstallment,
    schedulesLoading,
    unpaidSchedules,
    amountNum,
    selectedTotal,
    allocationMode,
    selectedDates,
    priorityDates,
  ]);

  useEffect(() => {
    if (!isInstallment || !form.amount_paid || Number(form.amount_paid) <= 0) {
      setPreview(null);
      return;
    }
    if (selectedDates.length === 0) {
      setPreview(null);
      return;
    }
    let cancelled = false;
    const prefer =
      (anchorDate.current && selectedDates.includes(anchorDate.current)
        ? anchorDate.current
        : selectedDates[0]) || selectedDates[0];
    previewPayment(
      loanId,
      prefer,
      form.amount_paid,
      orderedScheduleDates,
      allocationMode
    )
      .then((data) => {
        if (!cancelled) setPreview(data);
      })
      .catch(() => {
        if (!cancelled) setPreview(null);
      });
    return () => {
      cancelled = true;
    };
  }, [
    form.amount_paid,
    selectedDates,
    orderedScheduleDates,
    loanId,
    isInstallment,
    allocationMode,
  ]);

  function toggleDate(scheduleDate: string) {
    const day = normalizeScheduleDate(scheduleDate);
    amountFollowsSelection.current = true;
    setSelectedDates((prev) => {
      let next: string[];
      if (prev.includes(day)) {
        next = prev.filter((d) => d !== day);
        if (anchorDate.current === day) {
          anchorDate.current = next[0] || "";
        }
      } else {
        anchorDate.current = day;
        next = [...prev, day].sort();
      }
      setPriorityDates(next);
      return next;
    });
  }

  function changeAllocationMode(mode: AllocationMode) {
    amountFollowsSelection.current = true;
    setAllocationMode(mode);
  }

  function selectAll() {
    amountFollowsSelection.current = true;
    const all = unpaidSchedules.map((r) => r.schedule_date);
    setPriorityDates(all);
    setSelectedDates(all);
  }

  function clearSelection() {
    amountFollowsSelection.current = true;
    anchorDate.current = "";
    setPriorityDates([]);
    setSelectedDates([]);
  }

  function selectFromAmount() {
    const target = Number(form.amount_paid);
    if (!target || target <= 0) return;
    const prefer =
      (anchorDate.current && selectedDates.includes(anchorDate.current)
        ? anchorDate.current
        : selectedDates[0]) ||
      anchorDate.current ||
      null;
    const seeds =
      priorityDates.length > 0
        ? priorityDates
        : selectedDates.length > 0
          ? selectedDates
          : null;
    if (seeds && seeds.length > 0) {
      setPriorityDates(seeds);
    }
    const picked = pickDatesForAmount(
      unpaidSchedules,
      target,
      allocationMode,
      prefer,
      seeds
    );
    if (picked.length > 0) {
      amountFollowsSelection.current = false; // keep typed amount
      setSelectedDates(picked);
    }
  }

  function validate(): boolean {
    const e: Record<string, string> = {};
    if (!form.amount_paid || Number(form.amount_paid) <= 0)
      e.amount_paid = "Enter a valid payment amount.";
    if (isInstallment) {
      if (unpaidSchedules.length === 0)
        e.payment_date = "No unpaid installments on this loan.";
      else if (selectedDates.length === 0)
        e.payment_date = "Select at least one installment date.";
      else if (selectedTotal <= 0.009) {
        e.payment_date =
          allocationMode === "PENALTY_ONLY"
            ? "Selected days have no outstanding penalty."
            : allocationMode === "DUE_ONLY"
              ? "Selected days have no outstanding due."
              : "Selected days have nothing outstanding.";
      } else if (amountNum > selectedTotal + 0.01) {
        e.amount_paid = `Amount exceeds selected ${
          allocationMode === "DUE_ONLY"
            ? "due"
            : allocationMode === "PENALTY_ONLY"
              ? "penalty"
              : "payable"
        } total (${fmt(selectedTotal)}). Lower the amount or select more days.`;
      }
    } else if (!form.payment_date) {
      e.payment_date = "Payment date is required.";
    }
    setErrors(e);
    return Object.keys(e).length === 0;
  }

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (!validate()) return;
    try {
      setSaving(true);
      setApiError("");
      const prefer =
        (anchorDate.current && selectedDates.includes(anchorDate.current)
          ? anchorDate.current
          : selectedDates[0]) || form.payment_date;
      const payload: PaymentCreate = {
        ...form,
        payment_reference: form.payment_reference?.trim() || undefined,
        remarks: form.remarks?.trim() || undefined,
        ...(isInstallment
          ? {
              allocation_mode: allocationMode,
              ...(selectedDates.length > 0
                ? {
                    schedule_dates: orderDatesForBackfill(
                      selectedDates,
                      prefer,
                      priorityDates
                    ),
                    payment_date: prefer,
                  }
                : {}),
            }
          : { allocation_mode: undefined }),
      };
      await createPayment(payload);
      toast.success(isAgent ? "Collection recorded." : "Payment recorded.");
      onSuccess();
    } catch (err: unknown) {
      const detail = (err as { response?: { data?: { detail?: string | unknown } } })
        ?.response?.data?.detail;
      setApiError(typeof detail === "string" ? detail : "Failed to record payment.");
    } finally {
      setSaving(false);
    }
  }

  const inputCls = (k: string) =>
    `w-full rounded-lg border px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500 ${
      errors[k] ? "border-red-400" : "border-slate-300"
    }`;

  const hasFutureSelected = selectedDates.some(
    (d) => unpaidSchedules.find((r) => r.schedule_date === d)?.is_future
  );

  return (
    <div className="modal-backdrop">
      <div className="modal-panel max-h-[90vh] max-w-lg overflow-y-auto">
        <h2 className="mb-2 text-xl font-semibold text-slate-800 dark:text-slate-100">
          {isAgent ? "Confirm Collection" : "Record Payment"}
        </h2>
        <p className="mb-4 text-sm text-slate-500">
          {isInstallment
            ? "Choose what to collect (due, penalty, or both), then enter cash received. Green = collecting now; orange = still pending."
            : "Interest is allocated first, then principal."}
        </p>

        {apiError && (
          <div className="mb-4 rounded-lg alert-error border p-3 text-sm text-red-700">
            {apiError}
          </div>
        )}

        {preview && isInstallment && (
          <div className="mb-4 rounded-lg border border-blue-100 bg-blue-50 p-3 text-sm dark:border-blue-900 dark:bg-blue-950/40">
            <p className="font-medium text-blue-800 dark:text-blue-200">
              Allocation preview — {preview.installment_count ?? selectedDates.length}{" "}
              day(s)
              {isPartial ? " (partial)" : ""}
              {" · "}
              {allocationMode === "DUE_ONLY"
                ? "Due only"
                : allocationMode === "PENALTY_ONLY"
                  ? "Penalty only"
                  : "Due + Penalty"}
            </p>
            <div className="mt-2 grid grid-cols-2 gap-2 md:grid-cols-4">
              <div>
                <p className="text-xs text-slate-500">Principal</p>
                <p className="font-semibold">{fmt(preview.principal_amount)}</p>
              </div>
              <div>
                <p className="text-xs text-slate-500">Profit</p>
                <p className="font-semibold text-green-700">{fmt(preview.profit_amount)}</p>
              </div>
              <div>
                <p className="text-xs text-slate-500">Penalty</p>
                <p className="font-semibold text-amber-700">
                  {fmt(preview.late_fee_amount ?? "0")}
                </p>
              </div>
              <div>
                <p className="text-xs text-slate-500">Applied</p>
                <p className="font-semibold">{fmt(preview.total_amount)}</p>
              </div>
            </div>
            {preview.lines &&
              preview.lines.some((line) => Number(line.remaining_pending) > 0.009) && (
                <ul className="mt-3 space-y-1 border-t border-blue-100 pt-2 dark:border-blue-900">
                  {preview.lines
                    .filter((line) => Number(line.remaining_pending) > 0.009)
                    .map((line) => (
                      <li
                        key={line.schedule_date}
                        className="flex flex-wrap items-baseline justify-between gap-2 text-xs text-blue-900 dark:text-blue-100"
                      >
                        <span className="font-medium">
                          {formatShortDate(line.schedule_date)}
                        </span>
                        <span>
                          {fmt(line.applied_amount)} of {fmt(line.expected_pending)}
                          <span className="text-amber-700 dark:text-amber-300">
                            {" "}
                            · {fmt(line.remaining_pending)} left in this mode
                          </span>
                        </span>
                      </li>
                    ))}
                </ul>
              )}
          </div>
        )}

        <form onSubmit={handleSubmit} className="space-y-4" noValidate>
          {isInstallment ? (
            <div>
              <div className="mb-3">
                <p className="mb-1.5 text-sm font-medium text-slate-700">Collect</p>
                <div className="grid grid-cols-3 gap-1 rounded-lg border border-slate-200 p-1 dark:border-slate-600">
                  {ALLOCATION_OPTIONS.map((opt) => (
                    <button
                      key={opt.value}
                      type="button"
                      title={opt.hint}
                      onClick={() => changeAllocationMode(opt.value)}
                      className={`cursor-pointer rounded-md px-2 py-2 text-xs font-medium transition ${
                        allocationMode === opt.value
                          ? "bg-blue-600 text-white"
                          : "text-slate-700 hover:bg-slate-50 dark:text-slate-200 dark:hover:bg-slate-700"
                      }`}
                    >
                      {opt.label}
                    </button>
                  ))}
                </div>
                <p className="mt-1 text-xs text-slate-500">
                  {ALLOCATION_OPTIONS.find((o) => o.value === allocationMode)?.hint}
                </p>
              </div>

              <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
                <label
                  className="text-sm font-medium text-slate-700"
                  data-ff-select-sync="v3"
                >
                  Installments to pay ({selectedDates.length} selected)
                </label>
                <div className="flex flex-wrap gap-1">
                  <button
                    type="button"
                    onClick={selectAll}
                    className="cursor-pointer rounded border px-2 py-0.5 text-xs hover:bg-slate-50 dark:hover:bg-slate-700/50"
                  >
                    All
                  </button>
                  <button
                    type="button"
                    onClick={clearSelection}
                    className="cursor-pointer rounded border px-2 py-0.5 text-xs hover:bg-slate-50 dark:hover:bg-slate-700/50"
                  >
                    Clear
                  </button>
                </div>
              </div>

              {schedulesLoading ? (
                <p className="text-sm text-slate-500">Loading schedule...</p>
              ) : unpaidSchedules.length === 0 ? (
                <p className="text-sm text-amber-700">All installments are paid.</p>
              ) : (
                <div className="max-h-56 space-y-1 overflow-y-auto rounded-lg border p-2">
                  {unpaidSchedules.map((row) => {
                    const day = normalizeScheduleDate(row.schedule_date);
                    const selected = selectedDates.includes(day);
                    const modeAmt = rowModeAmount(row, allocationMode);
                    const application = selected ? dayApplications[day] : null;
                    const rowTone =
                      selected && application?.status === "covered"
                        ? "bg-emerald-50 ring-1 ring-emerald-200 dark:bg-emerald-950/30 dark:ring-emerald-800"
                        : selected && application?.status === "partial"
                          ? "bg-amber-50 ring-1 ring-amber-200 dark:bg-amber-950/25 dark:ring-amber-800"
                          : selected
                            ? "bg-blue-50 dark:bg-blue-950/30"
                            : "hover:bg-slate-50 dark:hover:bg-slate-700/50";
                    return (
                      <label
                        key={row.schedule_date}
                        className={`flex cursor-pointer items-start gap-2 rounded px-2 py-1.5 text-sm transition-colors duration-150 ${rowTone} ${
                          modeAmt <= 0.009 ? "opacity-70" : ""
                        }`}
                      >
                        <input
                          type="checkbox"
                          className="mt-1"
                          checked={selected}
                          onChange={() => toggleDate(row.schedule_date)}
                        />
                        <ScheduleRowContent
                          row={row}
                          selected={selected}
                          mode={allocationMode}
                          application={application}
                        />
                      </label>
                    );
                  })}
                </div>
              )}

              {isInstallment && selectedDates.length > 0 && amountNum > 0 && (
                <p
                  className="mt-1.5 text-[11px] text-slate-500"
                  role="status"
                  aria-atomic="true"
                >
                  <span className="font-medium text-emerald-700 dark:text-emerald-300">
                    Green = covered
                  </span>
                  {" · "}
                  <span className="font-medium text-amber-800 dark:text-amber-200">
                    Amber = partial left
                  </span>
                  {" — clicked day first, then oldest dues."}
                </p>
              )}

              {hasFutureSelected && (
                <p className="mt-1 text-xs text-blue-700">
                  Advance payment — selected future dates will not show as due on those days.
                </p>
              )}
              {errors.payment_date && (
                <p className="mt-1 text-xs text-red-600">{errors.payment_date}</p>
              )}
            </div>
          ) : (
            <div>
              <label className="mb-1 block text-sm font-medium text-slate-700">
                Payment date
              </label>
              <input
                type="date"
                value={form.payment_date}
                onChange={(e) => setForm({ ...form, payment_date: e.target.value })}
                className={inputCls("payment_date")}
              />
            </div>
          )}

          <div>
            <div className="mb-1 flex items-center justify-between">
              <label className="text-sm font-medium text-slate-700">
                Amount Received (₹)
              </label>
              {isInstallment && unpaidSchedules.length > 0 && (
                <button
                  type="button"
                  onClick={selectFromAmount}
                  className="cursor-pointer text-xs text-blue-700 hover:underline"
                >
                  Match amount to installments
                </button>
              )}
            </div>
            <input
              type="number"
              min="0.01"
              step="0.01"
              value={form.amount_paid}
              onChange={(e) => {
                amountFollowsSelection.current = false;
                setForm({ ...form, amount_paid: e.target.value });
              }}
              className={inputCls("amount_paid")}
            />
            {isInstallment && selectedDates.length > 0 && (
              <p className="mt-1 text-xs text-slate-500">
                Selected{" "}
                {allocationMode === "DUE_ONLY"
                  ? "due"
                  : allocationMode === "PENALTY_ONLY"
                    ? "penalty"
                    : "payable"}{" "}
                total {fmt(selectedTotal.toFixed(2))}
                {isPartial
                  ? " — partial OK; remainder stays pending on those days."
                  : isOverSelected
                    ? " — amount is higher than selected total (fix more days or lower amount)."
                    : " — toggle days freely; amount follows selection unless you type a custom amount."}
              </p>
            )}
            {errors.amount_paid && (
              <p className="mt-1 text-xs text-red-600">{errors.amount_paid}</p>
            )}
          </div>

          <div>
            <label className="mb-1 block text-sm font-medium text-slate-700">
              Payment Method
            </label>
            <div className="flex flex-wrap gap-3">
              {PAYMENT_MODES.map((m) => (
                <label key={m} className="flex items-center gap-2 text-sm">
                  <input
                    type="radio"
                    name="payment_mode"
                    checked={form.payment_mode === m}
                    onChange={() => setForm({ ...form, payment_mode: m })}
                  />
                  {m}
                </label>
              ))}
            </div>
          </div>

          {(form.payment_mode === "UPI" || form.payment_mode === "Bank Transfer") && (
            <div>
              <label className="mb-1 block text-sm font-medium text-slate-700">
                Reference (optional)
              </label>
              <input
                type="text"
                value={form.payment_reference ?? ""}
                onChange={(e) => setForm({ ...form, payment_reference: e.target.value })}
                placeholder="UPI / bank txn no. (optional)"
                className={inputCls("payment_reference")}
              />
            </div>
          )}

          <div>
            <label className="mb-1 block text-sm font-medium text-slate-700">
              Notes (optional)
            </label>
            <input
              type="text"
              value={form.remarks}
              onChange={(e) => setForm({ ...form, remarks: e.target.value })}
              className={inputCls("remarks")}
            />
          </div>

          <div className="flex gap-3 pt-2">
            <button
              type="submit"
              disabled={
                saving ||
                schedulesLoading ||
                (isInstallment &&
                  (unpaidSchedules.length === 0 || selectedDates.length === 0))
              }
              className="cursor-pointer rounded-lg bg-green-600 px-6 py-2 font-medium text-white hover:bg-green-700 disabled:opacity-50"
            >
              {saving ? "Saving..." : isAgent ? "Confirm Collection" : "Record Payment"}
            </button>
            <button
              type="button"
              onClick={onClose}
              disabled={saving}
              className="cursor-pointer rounded-lg border border-slate-300 px-6 py-2 text-slate-700 hover:bg-slate-50 dark:hover:bg-slate-700/50"
            >
              Cancel
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
