"""Load demo organisations, members, destinations, merchant registry and policies into Control."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from .service import ControlService

def load_seed(path: Path | None = None) -> dict[str, Any]:
    from common.config import get_settings
    return yaml.safe_load((path or get_settings().seed_path).read_text(encoding="utf-8"))


def seed(svc: ControlService, data: dict[str, Any], registry: list[dict[str, Any]]) -> dict[str, Any]:
    """registry: [{merchant_id, name, name_ka, public_key, mcp_url}] from the merchant gateway."""
    st = svc.store
    for m in registry:
        st.put("registry", m["merchant_id"], {**m, "verified": True})
    summary = {"orgs": [], "policies": []}
    for o in data["orgs"]:
        org = {k: o.get(k) for k in ("org_id", "name", "name_en", "kind", "merchants", "pool_budget")}
        org["timezone"] = "Asia/Tbilisi"
        st.put("orgs", o["org_id"], org)
        for m in o["members"]:
            st.put("members", m["member_id"], {"member_id": m["member_id"], "org_id": o["org_id"], "display_name": m["display_name"],
                                               "roles": m["roles"], "profile": m.get("profile", {})})
        for d in o.get("destinations", []):
            st.put("destinations", d["destination_id"], {**d, "org_id": o["org_id"], "locked": True})
        owner = next(m["member_id"] for m in o["members"] if "owner" in m["roles"])
        for p in o.get("policies", []):
            doc = {k: v for k, v in p.items() if k != "description_ka"}
            saved = svc.save_policy(o["org_id"], doc, created_by=owner)
            svc.activate_policy(saved["id"], owner, p.get("description_ka", ""))
            summary["policies"].append(saved["id"])
        summary["orgs"].append(o["org_id"])
    svc.audit.append("control", "demo.seeded", summary)
    return summary


def org_rails(data: dict[str, Any]) -> dict[str, str]:
    """Payment rail per org (seed `payment_rail`); orgs without one use the payments service default."""
    return {o["org_id"]: o["payment_rail"] for o in data["orgs"] if o.get("payment_rail")}


def saved_cards(data: dict[str, Any]) -> list[dict[str, str]]:
    return [{"org_id": o["org_id"], "merchant_id": shop, "rec_id": rec}
            for o in data["orgs"] for shop, rec in (o.get("saved_cards") or {}).items()]
