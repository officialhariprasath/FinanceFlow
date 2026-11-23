"""
E2E: borrower-form settings apply to agents + optional guarantor/reference create.

Covers:
  1) Owner saves guarantor/reference as not required
  2) Agent can GET /settings/ and sees those rules (was 403 → silent FE defaults)
  3) Agent can create full-KYC borrower without guarantor/reference
  4) Restore prior rules

Env:
  FINNECT_API_BASE_URL
  SMOKE_OWNER_EMAIL / SMOKE_OWNER_PASSWORD
  SMOKE_AGENT_EMAIL / SMOKE_AGENT_PASSWORD
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from copy import deepcopy
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.api_config import api_base  # noqa: E402

BASE = api_base()
OWNER_EMAIL = os.environ.get("SMOKE_OWNER_EMAIL", "owner@financeflow.demo")
OWNER_PASSWORD = os.environ.get("SMOKE_OWNER_PASSWORD", "Owner@12345")
AGENT_EMAIL = os.environ.get("SMOKE_AGENT_EMAIL", "kumar@financeflow.demo")
AGENT_PASSWORD = os.environ.get("SMOKE_AGENT_PASSWORD", "Agent@12345")

PASSES: list[str] = []
FAILURES: list[str] = []
SUFFIX = str(int(time.time()) % 10_000_000)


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
            body = json.dumps(data, default=str).encode("utf-8")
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
    except Exception as e:
        return 0, {"detail": str(e)}


def check(name: str, ok: bool, detail="") -> bool:
    if ok:
        PASSES.append(name)
        print(f"  PASS: {name}")
        return True
    FAILURES.append(name)
    print(f"  FAIL: {name} — {detail}")
    return False


def login(email: str, password: str, agent: bool = False) -> str:
    path = "/agents/login" if agent else "/finance-owners/login"
    payload = urllib.parse.urlencode(
        {"username": email, "password": password}
    )
    last = None
    for attempt in range(1, 5):
        status, resp = request("POST", path, payload, form=True)
        if status == 200 and resp.get("access_token"):
            return resp["access_token"]
        last = (status, resp)
        time.sleep(3 * attempt)
    raise RuntimeError(f"Login failed ({'agent' if agent else 'owner'}): {last}")


def phone(n: int) -> str:
    body = f"{int(SUFFIX) % 100_000_000:08d}"
    return f"8{body}{n % 10}"


def main() -> int:
    print(f"=== Borrower form settings E2E @ {BASE} ===\n")

    try:
        owner_token = login(OWNER_EMAIL, OWNER_PASSWORD, agent=False)
        agent_token = login(AGENT_EMAIL, AGENT_PASSWORD, agent=True)
    except Exception as e:
        print(f"SETUP FAIL: {e}")
        return 1

    st, before = request("GET", "/settings/", token=owner_token)
    if not check("Owner can GET settings", st == 200, str(before)[:200]):
        return 1

    original_rules = deepcopy(before.get("kyc_field_rules") or {})

    # Make guarantor + references optional but still enabled (visible on step 3)
    patched = deepcopy(original_rules) if original_rules else {}
    for key in ("guarantor_name", "guarantor_phone", "reference1", "reference2"):
        patched[key] = {"enabled": True, "required": False}

    st, updated = request(
        "PUT",
        "/settings/",
        {"kyc_field_rules": patched},
        token=owner_token,
    )
    check("Owner can PUT kyc_field_rules", st == 200, str(updated)[:200])
    rules_after = (updated or {}).get("kyc_field_rules") or {}
    check(
        "Guarantor name not required after save",
        rules_after.get("guarantor_name", {}).get("required") is False,
        rules_after.get("guarantor_name"),
    )
    check(
        "Reference1 not required after save",
        rules_after.get("reference1", {}).get("required") is False,
        rules_after.get("reference1"),
    )

    # Agent must be able to read the same rules (core bug fix)
    st, agent_settings = request("GET", "/settings/", token=agent_token)
    check(
        "Agent can GET settings (was owner-only 403)",
        st == 200,
        str(agent_settings)[:300],
    )
    agent_rules = (agent_settings or {}).get("kyc_field_rules") or {}
    check(
        "Agent sees guarantor optional",
        agent_rules.get("guarantor_name", {}).get("required") is False
        and agent_rules.get("guarantor_name", {}).get("enabled") is True,
        agent_rules.get("guarantor_name"),
    )
    check(
        "Agent sees reference1 optional",
        agent_rules.get("reference1", {}).get("required") is False,
        agent_rules.get("reference1"),
    )

    # Agent PUT settings must still be forbidden
    st, deny = request(
        "PUT",
        "/settings/",
        {"kyc_field_rules": patched},
        token=agent_token,
    )
    check("Agent cannot PUT settings", st in (401, 403), f"{st} {deny}")

    # Create borrower without guarantor/reference (require_full_kyc=true)
    payload = {
        "full_name": f"Smoke Optional KYC {SUFFIX}",
        "phone": phone(1),
        "require_full_kyc": True,
        "date_of_birth": "1990-01-15",
        "gender": "MALE",
        "alternate_phone": phone(2),
        "id_type": "AADHAAR",
        "id_number": "123456789012",
        "addr_line1": "12 Test Street",
        "city": "Chennai",
        "state": "TN",
        "postal_code": "600001",
        "temp_addr_line1": "12 Test Street",
        "temp_city": "Chennai",
        "temp_state": "TN",
        "temp_postal_code": "600001",
        "area_landmark": "Near park",
        "house_ownership": "RENT",
        "occupation": "SALARY",
        "monthly_income": 15000,
        "has_other_loans": False,
        # intentionally omit guarantor_* and reference*
    }
    st, created = request("POST", "/customers/", payload, token=agent_token)
    check(
        "Agent creates borrower without guarantor/reference",
        st in (200, 201),
        f"{st} {created}",
    )
    if st in (200, 201):
        check(
            "Created customer has empty guarantor",
            not (created.get("guarantor_name") or ""),
            created.get("guarantor_name"),
        )
        # Cleanup: delete if agent has permission; else owner deletes
        cid = created.get("id")
        if cid:
            st_del, _ = request("DELETE", f"/customers/{cid}", token=owner_token)
            check("Cleanup delete customer", st_del in (200, 204), str(st_del))

    # Restore original rules
    st, restored = request(
        "PUT",
        "/settings/",
        {"kyc_field_rules": original_rules},
        token=owner_token,
    )
    check("Restore original kyc_field_rules", st == 200, str(restored)[:120])

    print(f"\n=== Results: {len(PASSES)} passed, {len(FAILURES)} failed ===")
    if FAILURES:
        for f in FAILURES:
            print(f"  - {f}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
