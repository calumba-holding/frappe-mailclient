"""Frappe v16 SPA boot entry for /mailclient."""

from __future__ import annotations

import json
from typing import Any

import frappe

no_cache = 1


def get_context(context: Any) -> Any:
    if frappe.session.user == "Guest":
        frappe.local.flags.redirect_location = "/login?redirect-to=/mailclient"
        raise frappe.Redirect
    csrf_token = frappe.sessions.get_csrf_token()
    frappe.db.commit()
    boot: dict[str, Any] = {
        "user": frappe.session.user,
        "csrf_token": csrf_token,
        "sitename": getattr(frappe.local, "site", ""),
    }
    context.boot = json.dumps(boot)
    context.csrf_token = csrf_token
    return context
