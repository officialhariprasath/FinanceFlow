"""API smoke: settlement allocations + available-to-lend behaviour.

Uses FINNECT_API_BASE_URL (default localhost). For live verify after migrate:
  set FINNECT_API_BASE_URL=https://...
  set SMOKE_OWNER_USER=...
  set SMOKE_OWNER_PASSWORD=...

Read-only mode (baseline compare only):
  set SMOKE_ATL_READONLY=1
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.api_config import api_base  # noqa: E402

BASE = api_base()
OWNER_USER = os.environ.get("SMOKE_OWNER_USER", "owner@financeflow.demo")
OWNER_PASSWORD = os.environ.get("SMOKE_OWNER_PASSWORD", "Owner@12345")
READONLY = os.environ.get("SMOKE_ATL_READONLY", "").strip() in {"1", "true", "yes"}
FAILURES: list[str] = []


def D(x) -> Decimal:
    return Decimal(str(x or 0))


def request(method, path, data=None, token=None, form=False):
    url = f"{BASE}{path}"
    headers = {}
    body = None
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if data is not None:
        if form:
            body = data.encode("utf-8")
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        else:
            body = json.dumps(data).encode("utf-8")
            headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=180) as resp:
            raw = resp.read().decode()
            return resp.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        raw = e.read().decode()
        try:
            return e.code, json.loads(raw)
        except json.JSONDecodeError:
            return e.code, {"detail": raw}


def check(name, condition, detail=""):
    if condition:
        print(f"  PASS: {name}")
        return True
    FAILURES.append(name)
    print(f"  FAIL: {name} — {detail}")
    return False


def login():
    status, resp = request(
        "POST",
        "/finance-owners/login",
        urllib.parse.urlencode(
            {"username": OWNER_USER, "password": OWNER_PASSWORD}
        ),
        form=True,
    )
    if status != 200:
        raise RuntimeError(f"Login failed: {status} {resp}")
    return resp["access_token"]


def main():
    print(f"=== Settlement allocation ATL smoke @ {BASE} ===\n")
    token = login()

    s, cap = request("GET", "/capital/summary", token=token)
    check("capital summary", s == 200, cap)
    if s == 200:
        print(
            f"  ledger={cap.get('ledger_capital')} cwa={cap.get('capital_with_agents')} "
            f"atl={cap.get('available_to_lend')} unsettled={cap.get('unsettled_with_agents')}"
        )
        ledger = D(cap.get("ledger_capital"))
        cwa = D(cap.get("capital_with_agents"))
        owner_p = D(cap.get("owner_account_principal"))
        atl = D(cap.get("available_to_lend"))
        check(
            "ATL identity",
            atl == (ledger - cwa - owner_p).quantize(Decimal("0.01")),
            f"atl={atl} expected={ledger - cwa - owner_p}",
        )

    s, preview = request("GET", "/capital/repair/settlement-allocations", token=token)
    if s == 404:
        print(
            "  SKIP: repair preview endpoint not deployed yet "
            "(expected until alembic o1e2f3a4b5c6 + API roll out)"
        )
        preview = {}
    else:
        check("repair preview endpoint", s == 200, preview)
        if s == 200:
            print(
                f"  repair_needed={preview.get('repair_needed')} "
                f"count={preview.get('settlement_count')}"
            )

    s, wallets = request("GET", "/agent-wallet/agents", token=token)
    check("agent wallets", s == 200, wallets)

    s, recon = request("GET", "/ledger/reconciliation", token=token)
    check("reconciliation", s == 200, recon)

    s, own = request("GET", "/owner-account/summary", token=token)
    check("owner account summary", s == 200, own)

    if READONLY:
        print("\nREADONLY mode — skipping mutating settlement flows.")
        baseline = ROOT / "backups" / "pre-settlement-allocation-20261207" / "BASELINE.md"
        if baseline.exists():
            print(f"  baseline file present: {baseline}")
        if FAILURES:
            print(f"\nFAILED ({len(FAILURES)}): {FAILURES}")
            sys.exit(1)
        print("\nAll read-only checks passed.")
        return

    # Optional: apply backfill if needed (safe/idempotent)
    if isinstance(preview, dict) and preview.get("repair_needed"):
        s, applied = request(
            "POST", "/capital/repair/settlement-allocations", token=token
        )
        check("apply settlement allocation backfill", s == 200, applied)
        s, cap2 = request("GET", "/capital/summary", token=token)
        check("capital summary after backfill", s == 200, cap2)
        if s == 200:
            print(
                f"  after backfill atl={cap2.get('available_to_lend')} "
                f"cwa={cap2.get('capital_with_agents')}"
            )

    s, pending = request("GET", "/agent-settlements/pending", token=token)
    check("pending settlements", s == 200, pending)

    if FAILURES:
        print(f"\nFAILED ({len(FAILURES)}): {FAILURES}")
        sys.exit(1)
    print("\nAll smoke checks passed.")


if __name__ == "__main__":
    main()
