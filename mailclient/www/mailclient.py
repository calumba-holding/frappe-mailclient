"""Frappe v16 SPA boot entry for /mailclient."""

from __future__ import annotations

import json
from typing import Any

import frappe
from frappe.apps import get_apps

from mailclient import mail

no_cache = 1

DEFAULT_FRAPPE_LOGO = "/assets/frappe/images/frappe-framework-logo.svg"


def _load_installed_apps() -> list[dict[str, str]]:
    apps: list[dict[str, str]] = []
    seen_routes: set[str] = set()
    try:
        raw_apps = get_apps() or []
    except Exception:
        raw_apps = []

    for item in raw_apps:
        if not isinstance(item, dict):
            continue
        route = str(item.get("route") or "").strip()
        title = str(item.get("title") or item.get("name") or "").strip()
        if not route or not title:
            continue
        if not (route.startswith("/") or route.startswith("https://") or route.startswith("http://")):
            continue
        if route in seen_routes:
            continue
        seen_routes.add(route)
        apps.append(
            {
                "name": str(item.get("name") or title.lower()),
                "title": title,
                "logo": str(item.get("logo") or DEFAULT_FRAPPE_LOGO),
                "route": route,
            }
        )

    if "/app" not in seen_routes:
        apps.append(
            {
                "name": "frappe",
                "title": "Frappe Desk",
                "logo": DEFAULT_FRAPPE_LOGO,
                "route": "/app",
            }
        )
    return apps


def get_context(context: Any) -> Any:
    if frappe.session.user == "Guest":
        frappe.local.flags.redirect_location = "/login?redirect-to=/mailclient"
        raise frappe.Redirect
    csrf_token = frappe.sessions.get_csrf_token()
    frappe.db.commit()

    user = str(frappe.session.user)
    user_full_name = str(frappe.db.get_value("User", user, "full_name") or user)
    user_image = str(frappe.db.get_value("User", user, "user_image") or "")

    raw_app_name = str(frappe.db.get_single_value("Website Settings", "app_name") or "").strip()
    brand_name = raw_app_name if raw_app_name and raw_app_name != "Frappe" else "Mail"
    brand_logo = str(
        frappe.db.get_single_value("Navbar Settings", "app_logo")
        or frappe.db.get_single_value("Website Settings", "app_logo")
        or ""
    ).strip()

    boot: dict[str, Any] = {
        "user": user,
        "user_full_name": user_full_name,
        "user_image": user_image,
        "brand_name": brand_name,
        "brand_logo": brand_logo,
        "apps": _load_installed_apps(),
        "user_settings": mail.get_user_settings(user),
        "csrf_token": csrf_token,
        "sitename": getattr(frappe.local, "site", ""),
    }
    context.boot = json.dumps(boot)
    context.csrf_token = csrf_token
    return context
