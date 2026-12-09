"""Frappe v16 SPA boot entry for /mailclient."""

from __future__ import annotations

import json
from typing import Any

import frappe

from mailclient import mail

no_cache = 1


def get_context(context: Any) -> Any:
    if frappe.session.user == "Guest":
        frappe.local.flags.redirect_location = "/login?redirect-to=/mailclient"
        raise frappe.Redirect

    boot = mail.get_boot_context(include_csrf=True)
    context.boot = json.dumps(boot)
    context.csrf_token = str(boot.get("csrf_token") or "")
    return context
