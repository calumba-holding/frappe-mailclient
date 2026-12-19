"""Authenticated boot context for Frappe SSR web, desktop, and mobile clients."""

from __future__ import annotations

from typing import Any

import frappe
from frappe.apps import get_apps

from mailclient.mail._core.errors import AccountAccessDeniedError
from mailclient.mail._core.preferences import get_user_settings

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


def _load_teammates() -> list[dict[str, str]]:
    """Return active Frappe System Users for @mention tagging and ToDo assignment."""
    try:
        rows = frappe.get_all(
            "User",
            filters={
                "enabled": 1,
                "user_type": "System User",
                "name": ["not in", ["Guest"]],
            },
            fields=["name", "full_name", "user_image"],
            order_by="full_name asc, name asc",
            limit_page_length=200,
        )
    except Exception:
        return []

    teammates: list[dict[str, str]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        name = str(row.get("name") or "").strip()
        if not name or name == "Guest":
            continue
        teammates.append(
            {
                "name": name,
                "full_name": str(row.get("full_name") or name).strip(),
                "user_image": str(row.get("user_image") or "").strip(),
            }
        )
    return teammates


def get_boot_context(
    user: str | None = None,
    *,
    include_csrf: bool = True,
) -> dict[str, Any]:
    """Build the authenticated Mailclient boot payload for web, desktop, and mobile."""
    resolved = str(user or getattr(frappe.session, "user", "") or "").strip()
    if not resolved or resolved == "Guest":
        raise AccountAccessDeniedError("Authenticated Frappe user required.")

    csrf_token = ""
    if include_csrf:
        csrf_token = str(frappe.sessions.get_csrf_token() or "")
        frappe.db.commit()

    user_full_name = str(frappe.db.get_value("User", resolved, "full_name") or resolved)
    user_image = str(frappe.db.get_value("User", resolved, "user_image") or "")

    raw_app_name = str(frappe.db.get_single_value("Website Settings", "app_name") or "").strip()
    brand_name = raw_app_name if raw_app_name and raw_app_name != "Frappe" else "Mail"
    brand_logo = str(
        frappe.db.get_single_value("Navbar Settings", "app_logo")
        or frappe.db.get_single_value("Website Settings", "app_logo")
        or ""
    ).strip()

    return {
        "user": resolved,
        "user_full_name": user_full_name,
        "user_image": user_image,
        "brand_name": brand_name,
        "brand_logo": brand_logo,
        "apps": _load_installed_apps(),
        "teammates": _load_teammates(),
        "user_settings": get_user_settings(resolved),
        "csrf_token": csrf_token,
        "sitename": str(getattr(frappe.local, "site", "") or ""),
    }


def ensure_desktop_icon() -> None:
    if not frappe.db.exists("DocType", "Desktop Icon"):
        return
    if frappe.db.exists("Desktop Icon", {"app": "mailclient", "icon_type": "App"}):
        return
    if frappe.db.exists("Desktop Icon", "Frappe Mail"):
        return
    doc = frappe.get_doc(
        {
            "doctype": "Desktop Icon",
            "label": "Frappe Mail",
            "app": "mailclient",
            "icon_type": "App",
            "link_type": "External",
            "link": "/mailclient",
            "logo_url": "/assets/mailclient/frontend/favicon.svg",
            "standard": 1,
            "hidden": 0,
            "restrict_removal": 0,
        }
    )
    doc.insert(ignore_permissions=True)
