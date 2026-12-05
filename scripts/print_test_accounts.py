"""Print the demo accounts (synthetic people from seed/orgs.yaml) and where each one signs in.

    uv run python -m scripts.print_test_accounts

Demo sign-in is a MOCK of TBC ID: pick the person on /enter/user or /enter/admin (DEMO_MODE only). No passwords.
Ported from Ojakhi (Pavle).
"""
from __future__ import annotations

import sys

from common.config import get_settings
from control.seeding import load_seed

FLITT_CARDS = [("4444555511116666", "approved"), ("4444111155556666", "declined")]


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    base = get_settings().gateway_url.rstrip("/")
    print(f"Mandati SANDBOX demo accounts (synthetic people). Open {base}")
    for org in load_seed()["orgs"]:
        print(f"\n  {org['name']}  [{org['org_id']}]  rail: {org.get('payment_rail', 'default')}")
        for m in org["members"]:
            roles = set(m["roles"])
            where = ("/app (User)" if "spender" in roles else "") + (" /admin (Admin)" if roles & {"owner", "approver"} else "")
            print(f"    {m['display_name']:<24} {', '.join(m['roles']):<18} {where.strip() or 'view only'}")
    print("\n  Flitt sandbox test cards (any future expiry, any CVV): "
          + ", ".join(f"{n} -> {r}" for n, r in FLITT_CARDS))
    print(f"  One-click sign-in, scenes and attack cards: {base}/lab (localhost, DEMO_MODE)")


if __name__ == "__main__":
    main()
