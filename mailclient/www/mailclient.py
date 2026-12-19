"""Frappe v16 SPA boot entry for /mailclient."""

from __future__ import annotations

import json
import os
from typing import Any

import frappe

from mailclient import mail

no_cache = 1


def get_context(context: Any) -> Any:
    if frappe.session.user == "Guest":
        frappe.local.flags.redirect_location = "/login?redirect-to=/mailclient"
        raise frappe.Redirect

    boot = mail.get_boot_context(include_csrf=True)
    if socketio_url := os.environ.get("MAILCLIENT_SOCKETIO_URL"):
        boot["socketio_url"] = socketio_url
    context.boot = json.dumps(boot)
    context.csrf_token = str(boot.get("csrf_token") or "")
    return context
