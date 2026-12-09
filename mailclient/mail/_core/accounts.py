"""Native Frappe Email Account discovery, authorization, and agent policy resolution."""

from __future__ import annotations

import json
from typing import Any

import frappe

from mailclient.mail._core.errors import AccountAccessDeniedError, PolicyDeniedError
from mailclient.mail._core.triage_policy import (
    ActorVia,
    PolicyMode,
    resolve_effective_policy,
)
from mailclient.mail._core.write_trace import record_db_write

DISABLED_ACCOUNTS_DEFAULT_KEY = "mailclient_disabled_accounts"


def _resolve_user(user: str | None) -> str:
    target = user or frappe.session.user
    if not target or target == "Guest":
        raise AccountAccessDeniedError("Authenticated Frappe user required.")
    return str(target)


def get_disabled_account_names(user: str | None = None) -> set[str]:
    resolved = _resolve_user(user)
    raw = frappe.db.get_value(
        "DefaultValue",
        {"parent": resolved, "defkey": DISABLED_ACCOUNTS_DEFAULT_KEY},
        "defvalue",
    )
    if not raw:
        return set()
    try:
        parsed = json.loads(str(raw))
    except (TypeError, ValueError):
        return set()
    if not isinstance(parsed, list):
        return set()
    return {str(item) for item in parsed if isinstance(item, str) and item.strip()}


def list_user_accounts(user: str | None = None) -> list[dict[str, Any]]:
    resolved = _resolve_user(user)
    explicit_rows = frappe.get_all(
        "User Email",
        filters={"parent": resolved, "parenttype": "User"},
        fields=["email_account", "email_id", "enable_outgoing", "awaiting_password", "used_oauth"],
        ignore_permissions=True,
    )
    explicit_by_account: dict[str, dict[str, Any]] = {
        str(row["email_account"]): dict(row)
        for row in explicit_rows
        if row.get("email_account")
    }

    user_perm_accounts = {
        str(row["for_value"])
        for row in frappe.get_all(
            "User Permission",
            filters={"user": resolved, "allow": "Email Account"},
            fields=["for_value"],
            ignore_permissions=True,
        )
        if row.get("for_value")
    }

    candidate_names: set[str] = set(explicit_by_account.keys()) | user_perm_accounts

    if resolved == "Administrator":
        all_enabled = frappe.get_all(
            "Email Account",
            filters={"enable_incoming": 1},
            pluck="name",
            ignore_permissions=True,
        )
        candidate_names.update(str(name) for name in all_enabled)
        all_outgoing = frappe.get_all(
            "Email Account",
            filters={"enable_outgoing": 1},
            pluck="name",
            ignore_permissions=True,
        )
        candidate_names.update(str(name) for name in all_outgoing)

    if not candidate_names:
        return []

    accounts = frappe.get_all(
        "Email Account",
        filters={"name": ["in", sorted(candidate_names)]},
        fields=[
            "name",
            "email_account_name",
            "email_id",
            "enable_incoming",
            "enable_outgoing",
            "default_incoming",
            "default_outgoing",
            "signature",
            "add_signature",
        ],
        order_by="default_incoming desc, email_account_name asc",
        ignore_permissions=True,
    )

    disabled_accounts = get_disabled_account_names(resolved)
    result: list[dict[str, Any]] = []
    for acct in accounts:
        acct_name = str(acct["name"])
        if user_perm_accounts and acct_name not in user_perm_accounts and resolved != "Administrator":
            continue
        user_email = explicit_by_account.get(acct_name, {})
        can_send = bool(acct.get("enable_outgoing")) and (
            resolved == "Administrator"
            or bool(user_email.get("enable_outgoing", True))
        )
        result.append(
            {
                "name": acct_name,
                "label": str(acct.get("email_account_name") or acct.get("email_id") or acct_name),
                "email_id": str(acct.get("email_id") or ""),
                "enable_incoming": bool(acct.get("enable_incoming")),
                "enable_outgoing": can_send,
                "default_incoming": bool(acct.get("default_incoming")),
                "default_outgoing": bool(acct.get("default_outgoing")),
                "signature": str(acct.get("signature") or "") if acct.get("add_signature") else "",
                "enabled_in_mailclient": acct_name not in disabled_accounts,
            }
        )
    return result


def get_allowed_account_names(user: str | None = None) -> list[str]:
    return [acct["name"] for acct in list_user_accounts(user)]


def get_active_account_names(user: str | None = None) -> list[str]:
    return [acct["name"] for acct in list_user_accounts(user) if acct["enabled_in_mailclient"]]


def set_account_enabled_for_mailclient(
    *,
    email_account: str,
    enabled: bool,
    user: str | None = None,
    via: ActorVia = "human_ui",
) -> list[dict[str, Any]]:
    resolved = _resolve_user(user)
    if via != "human_ui" or is_agent_user(resolved):
        raise PolicyDeniedError(
            "Only human UI sessions can enable or disable Email Accounts in Frappe Mail settings.",
            details={"user": resolved, "via": via, "email_account": email_account},
        )
    assert_account_access(email_account, user=resolved)
    disabled = get_disabled_account_names(resolved)
    if enabled:
        disabled.discard(email_account)
    else:
        disabled.add(email_account)
    frappe.defaults.set_user_default(
        DISABLED_ACCOUNTS_DEFAULT_KEY,
        json.dumps(sorted(disabled)),
        user=resolved,
    )
    return list_user_accounts(resolved)


def assert_account_access(
    email_account: str,
    *,
    user: str | None = None,
    require_outgoing: bool = False,
) -> dict[str, Any]:
    resolved = _resolve_user(user)
    accounts = list_user_accounts(resolved)
    for acct in accounts:
        if acct["name"] == email_account:
            if require_outgoing and not acct["enable_outgoing"]:
                raise AccountAccessDeniedError(
                    f"User '{resolved}' does not have outgoing send permission on '{email_account}'.",
                    details={"user": resolved, "email_account": email_account},
                )
            record_db_write(
                golden_path="GP-01",
                action="AuthorizeAccount",
                doctype="Email Account",
                docname=email_account,
                state_snapshot={"user": resolved, "granted": True, "require_outgoing": require_outgoing},
            )
            return acct
    record_db_write(
        golden_path="GP-01",
        action="DenyAccount",
        doctype="Email Account",
        docname=email_account,
        state_snapshot={"user": resolved, "granted": False, "require_outgoing": require_outgoing},
    )
    raise AccountAccessDeniedError(
        f"User '{resolved}' does not have access to Email Account '{email_account}'.",
        details={"user": resolved, "email_account": email_account},
    )


def get_agent_policy(principal: str, email_account: str) -> tuple[bool, dict[str, PolicyMode]]:
    policy_key = f"{principal}::{email_account}"
    if not frappe.db.exists("Mail Agent Policy", policy_key):
        roles = set(frappe.get_roles(principal))
        is_agent = "Mail Agent" in roles
        return is_agent, {}
    doc = frappe.get_doc("Mail Agent Policy", policy_key)
    raw = str(getattr(doc, "rules_json", "") or "{}")
    parsed = json.loads(raw)
    rules: dict[str, PolicyMode] = {}
    if isinstance(parsed, dict):
        for key, value in parsed.items():
            if value in ("deny", "propose", "apply"):
                rules[str(key)] = value
    return is_agent_user(principal), rules


def is_agent_user(user: str) -> bool:
    if user == "Administrator":
        return False
    roles = set(frappe.get_roles(user))
    if "Mail Agent" in roles:
        return True
    return bool(
        frappe.db.exists("Mail Agent Policy", {"principal": user, "is_agent_user": 1})
    )


def check_op_policy(
    *,
    user: str,
    email_account: str,
    via: ActorVia,
    op_kind: str,
) -> PolicyMode:
    assert_account_access(email_account, user=user, require_outgoing=(op_kind == "send"))
    agent_flag, custom_rules = get_agent_policy(user, email_account)
    mode = resolve_effective_policy(
        via=via,
        op_kind=op_kind,
        is_agent_user=agent_flag,
        custom_rules=custom_rules,
    )
    if mode == "deny":
        raise PolicyDeniedError(
            f"Operation '{op_kind}' via '{via}' is denied by Mail Agent Policy for '{user}'.",
            details={"user": user, "via": via, "op_kind": op_kind, "email_account": email_account},
        )
    return mode
