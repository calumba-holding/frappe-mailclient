"""Public cross-module interface for Frappe Mailclient (ADR-0001, ADR-0002)."""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

from mailclient.mail._core.errors import (
    AccountAccessDeniedError,
    CollisionBlockedError,
    DocTypePermissionError,
    HandoffLeaseError,
    HumanSealRequiredError,
    MailClientError,
    NotFoundError,
    PolicyDeniedError,
    SealMismatchError,
    StaleRevisionError,
    TransactionLostError,
    UndoConflictError,
    ValidationError,
)

if TYPE_CHECKING:
    from mailclient.mail._core.accounts import (
        assert_account_access,
        get_active_account_names,
        get_allowed_account_names,
        is_agent_user,
        list_user_accounts,
        set_account_enabled_for_mailclient,
    )
    from mailclient.mail._core.boot import ensure_desktop_icon, get_boot_context
    from mailclient.mail._core.comments import add_internal_comment
    from mailclient.mail._core.compose import (
        cancel_queued_send,
        create_or_update_draft,
        patch_draft_block,
        process_due_sealed_drafts,
        release_sealed_draft,
        seal_and_queue_draft,
    )
    from mailclient.mail._core.conversations import (
        backfill_recent_communications,
        get_conversation_detail,
        list_conversations,
        sync_communication_to_thread,
    )
    from mailclient.mail._core.events import ensure_event_sequence, get_deltas_since, record_event
    from mailclient.mail._core.imap_sync import (
        append_sent_copy,
        discover_imap_folders,
        list_imap_sync_configs,
        read_imap_folder,
        restore_sent,
        save_imap_sync_config,
    )
    from mailclient.mail._core.links import (
        execute_doctype_verb,
        link_doctype_to_thread,
        list_doctype_verbs,
        search_linkable_records,
        unlink_doctype_from_thread,
    )
    from mailclient.mail._core.preferences import (
        get_user_settings,
        save_user_settings,
    )
    from mailclient.mail._core.proposals import (
        create_proposal,
        decide_proposal,
        list_proposals,
    )
    from mailclient.mail._core.sync_history import get_conversations_batch, list_sync_threads
    from mailclient.mail._core.todos import (
        claim_handoff,
        create_thread_todo,
        hand_back_handoff,
        list_todos,
        sync_handoff_from_todo,
        update_todo_status,
    )
    from mailclient.mail._core.triage import (
        acquire_claim,
        apply_triage,
        apply_user_flag,
        process_due_timers,
        release_claim,
        undo_triage,
    )

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "list_user_accounts": ("mailclient.mail._core.accounts", "list_user_accounts"),
    "get_active_account_names": ("mailclient.mail._core.accounts", "get_active_account_names"),
    "get_allowed_account_names": ("mailclient.mail._core.accounts", "get_allowed_account_names"),
    "set_account_enabled_for_mailclient": (
        "mailclient.mail._core.accounts",
        "set_account_enabled_for_mailclient",
    ),
    "assert_account_access": ("mailclient.mail._core.accounts", "assert_account_access"),
    "is_agent_user": ("mailclient.mail._core.accounts", "is_agent_user"),
    "ensure_desktop_icon": ("mailclient.mail._core.boot", "ensure_desktop_icon"),
    "get_boot_context": ("mailclient.mail._core.boot", "get_boot_context"),
    "add_internal_comment": ("mailclient.mail._core.comments", "add_internal_comment"),
    "create_or_update_draft": ("mailclient.mail._core.compose", "create_or_update_draft"),
    "patch_draft_block": ("mailclient.mail._core.compose", "patch_draft_block"),
    "process_due_sealed_drafts": ("mailclient.mail._core.compose", "process_due_sealed_drafts"),
    "seal_and_queue_draft": ("mailclient.mail._core.compose", "seal_and_queue_draft"),
    "cancel_queued_send": ("mailclient.mail._core.compose", "cancel_queued_send"),
    "release_sealed_draft": ("mailclient.mail._core.compose", "release_sealed_draft"),
    "backfill_recent_communications": ("mailclient.mail._core.conversations", "backfill_recent_communications"),
    "list_conversations": ("mailclient.mail._core.conversations", "list_conversations"),
    "get_conversation_detail": ("mailclient.mail._core.conversations", "get_conversation_detail"),
    "sync_communication_to_thread": ("mailclient.mail._core.conversations", "sync_communication_to_thread"),
    "ensure_event_sequence": ("mailclient.mail._core.events", "ensure_event_sequence"),
    "record_event": ("mailclient.mail._core.events", "record_event"),
    "get_deltas_since": ("mailclient.mail._core.events", "get_deltas_since"),
    "list_imap_sync_configs": ("mailclient.mail._core.imap_sync", "list_imap_sync_configs"),
    "save_imap_sync_config": ("mailclient.mail._core.imap_sync", "save_imap_sync_config"),
    "restore_sent": ("mailclient.mail._core.imap_sync", "restore_sent"),
    "read_imap_folder": ("mailclient.mail._core.imap_sync", "read_imap_folder"),
    "append_sent_copy": ("mailclient.mail._core.imap_sync", "append_sent_copy"),
    "discover_imap_folders": ("mailclient.mail._core.imap_sync", "discover_imap_folders"),
    "link_doctype_to_thread": ("mailclient.mail._core.links", "link_doctype_to_thread"),
    "unlink_doctype_from_thread": ("mailclient.mail._core.links", "unlink_doctype_from_thread"),
    "search_linkable_records": ("mailclient.mail._core.links", "search_linkable_records"),
    "list_doctype_verbs": ("mailclient.mail._core.links", "list_doctype_verbs"),
    "execute_doctype_verb": ("mailclient.mail._core.links", "execute_doctype_verb"),
    "get_user_settings": ("mailclient.mail._core.preferences", "get_user_settings"),
    "save_user_settings": ("mailclient.mail._core.preferences", "save_user_settings"),
    "create_proposal": ("mailclient.mail._core.proposals", "create_proposal"),
    "list_proposals": ("mailclient.mail._core.proposals", "list_proposals"),
    "decide_proposal": ("mailclient.mail._core.proposals", "decide_proposal"),
    "list_sync_threads": ("mailclient.mail._core.sync_history", "list_sync_threads"),
    "get_conversations_batch": ("mailclient.mail._core.sync_history", "get_conversations_batch"),
    "create_thread_todo": ("mailclient.mail._core.todos", "create_thread_todo"),
    "list_todos": ("mailclient.mail._core.todos", "list_todos"),
    "sync_handoff_from_todo": ("mailclient.mail._core.todos", "sync_handoff_from_todo"),
    "update_todo_status": ("mailclient.mail._core.todos", "update_todo_status"),
    "claim_handoff": ("mailclient.mail._core.todos", "claim_handoff"),
    "hand_back_handoff": ("mailclient.mail._core.todos", "hand_back_handoff"),
    "apply_triage": ("mailclient.mail._core.triage", "apply_triage"),
    "apply_user_flag": ("mailclient.mail._core.triage", "apply_user_flag"),
    "undo_triage": ("mailclient.mail._core.triage", "undo_triage"),
    "acquire_claim": ("mailclient.mail._core.triage", "acquire_claim"),
    "release_claim": ("mailclient.mail._core.triage", "release_claim"),
    "process_due_timers": ("mailclient.mail._core.triage", "process_due_timers"),
}


def __getattr__(name: str) -> Any:
    target = _LAZY_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module 'mailclient.mail' has no attribute {name!r}")
    mod_name, attr_name = target
    module = importlib.import_module(mod_name)
    value = getattr(module, attr_name)
    globals()[name] = value
    return value


__all__ = [
    "AccountAccessDeniedError",
    "CollisionBlockedError",
    "DocTypePermissionError",
    "HandoffLeaseError",
    "HumanSealRequiredError",
    "MailClientError",
    "NotFoundError",
    "PolicyDeniedError",
    "SealMismatchError",
    "StaleRevisionError",
    "TransactionLostError",
    "UndoConflictError",
    "ValidationError",
    "acquire_claim",
    "add_internal_comment",
    "append_sent_copy",
    "apply_triage",
    "apply_user_flag",
    "assert_account_access",
    "backfill_recent_communications",
    "cancel_queued_send",
    "claim_handoff",
    "create_or_update_draft",
    "create_proposal",
    "create_thread_todo",
    "decide_proposal",
    "discover_imap_folders",
    "ensure_desktop_icon",
    "ensure_event_sequence",
    "execute_doctype_verb",
    "get_active_account_names",
    "get_allowed_account_names",
    "get_boot_context",
    "get_conversation_detail",
    "get_conversations_batch",
    "get_deltas_since",
    "get_user_settings",
    "hand_back_handoff",
    "is_agent_user",
    "link_doctype_to_thread",
    "list_conversations",
    "list_doctype_verbs",
    "list_imap_sync_configs",
    "list_proposals",
    "list_sync_threads",
    "list_todos",
    "list_user_accounts",
    "patch_draft_block",
    "process_due_sealed_drafts",
    "process_due_timers",
    "read_imap_folder",
    "record_event",
    "release_claim",
    "release_sealed_draft",
    "restore_sent",
    "save_imap_sync_config",
    "save_user_settings",
    "seal_and_queue_draft",
    "search_linkable_records",
    "set_account_enabled_for_mailclient",
    "sync_communication_to_thread",
    "sync_handoff_from_todo",
    "undo_triage",
    "unlink_doctype_from_thread",
    "update_todo_status",
]
