"""Persistence controller for Mail Agent Policy."""

from __future__ import annotations

import json

import frappe
from frappe.model.document import Document


class MailAgentPolicy(Document):
    def validate(self) -> None:
        raw = getattr(self, "rules_json", None)
        if not raw:
            return
        parsed = json.loads(raw)
        if not isinstance(parsed, dict):
            frappe.throw("Mail Agent Policy rules_json must be a JSON object.")
        if parsed.get("send") == "apply":
            frappe.throw("Outbound send cannot be set to apply for an agent policy.")
