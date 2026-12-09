"""Per-user Frappe Mail UI preferences stored in native Frappe DefaultValue."""

from __future__ import annotations

import json
from typing import Any

import frappe

from mailclient.mail._core.accounts import is_agent_user
from mailclient.mail._core.errors import AccountAccessDeniedError, PolicyDeniedError, ValidationError
from mailclient.mail._core.imap_sync import sync_custom_splits_to_account_configs
from mailclient.mail._core.triage_policy import ActorVia

USER_SETTINGS_DEFAULT_KEY = "mailclient_user_settings"
MAX_SETTINGS_BYTES = 32_768
ALLOWED_SETTINGS_KEYS = frozenset(
    {
        "readerLayout",
        "compactListRows",
        "showContextLens",
        "showKeyboardHints",
        "splitListPercent",
        "sidebarCollapsed",
        "enableSplitInbox",
        "customSplits",
    }
)


def _resolve_user(user: str | None) -> str:
    target = user or frappe.session.user
    if not target or target == "Guest":
        raise AccountAccessDeniedError("Authenticated Frappe user required.")
    return str(target)


def get_user_settings(user: str | None = None) -> dict[str, Any]:
    resolved = _resolve_user(user)
    raw = frappe.db.get_value(
        "DefaultValue",
        {"parent": resolved, "defkey": USER_SETTINGS_DEFAULT_KEY},
        "defvalue",
    )
    if not raw:
        return {}
    try:
        parsed = json.loads(str(raw))
    except (TypeError, ValueError):
        return {}
    if not isinstance(parsed, dict):
        return {}
    return {str(k): v for k, v in parsed.items() if str(k) in ALLOWED_SETTINGS_KEYS}


def save_user_settings(
    *,
    settings: dict[str, Any],
    user: str | None = None,
    via: ActorVia = "human_ui",
) -> dict[str, Any]:
    resolved = _resolve_user(user)
    if via != "human_ui" or is_agent_user(resolved):
        raise PolicyDeniedError(
            "Only human UI sessions can modify Frappe Mail user settings.",
            details={"user": resolved, "via": via},
        )
    if not isinstance(settings, dict):
        raise ValidationError("settings must be a JSON object.")

    sanitized = {str(k): v for k, v in settings.items() if str(k) in ALLOWED_SETTINGS_KEYS}
    encoded = json.dumps(sanitized, sort_keys=True)
    if len(encoded.encode("utf-8")) > MAX_SETTINGS_BYTES:
        raise ValidationError("User settings payload exceeds 32 KB limit.")

    frappe.defaults.set_user_default(USER_SETTINGS_DEFAULT_KEY, encoded, user=resolved)
    raw_splits = sanitized.get("customSplits")
    if isinstance(raw_splits, list):
        sync_custom_splits_to_account_configs(
            custom_splits=[item for item in raw_splits if isinstance(item, dict)],
            user=resolved,
        )
    return sanitized
