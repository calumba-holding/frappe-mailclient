"""Pure domain state machine and reducer for triage, drafts, seals, and agent policy.

Framework-free so differential tests prove byte-for-byte parity with frontend/src/policy/triage.ts.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, replace
from typing import Literal

from mailclient.mail._core.errors import (
    CollisionBlockedError,
    HumanSealRequiredError,
    PolicyDeniedError,
    SealMismatchError,
    StaleRevisionError,
    UndoConflictError,
    ValidationError,
)

FolderState = Literal["inbox", "archived", "snoozed", "trashed"]
SplitCategory = Literal["primary", "updates", "forums", "promotions"]
PolicyMode = Literal["deny", "propose", "apply"]
ActorVia = Literal["human_ui", "mcp", "webmcp", "system"]
DraftState = Literal["editing", "proposed", "queued_undo", "sending", "sent", "stale", "discarded"]

TriageActionKind = Literal[
    "archive",
    "move_to_inbox",
    "snooze",
    "trash",
    "set_reply_reminder",
    "clear_reply_reminder",
    "set_split",
]

FlagActionKind = Literal["mark_read", "mark_unread", "star", "unstar", "pin", "unpin"]

DEFAULT_AGENT_POLICY_RULES: dict[str, PolicyMode] = {
    "archive": "apply",
    "move_to_inbox": "apply",
    "snooze": "apply",
    "set_split": "apply",
    "link_doctype": "apply",
    "assign_todo": "propose",
    "comment": "propose",
    "draft_patch": "propose",
    "draft_reply": "propose",
    "workflow_action": "propose",
    "trash": "propose",
    "send": "deny",
}


@dataclass(frozen=True)
class ThreadStateModel:
    thread_id: str
    email_account: str
    folder_state: FolderState
    split_category: SplitCategory
    snooze_until: str | None
    reply_reminder_at: str | None
    reply_reminder_active: bool
    thread_rev: int
    inbound_rev: int
    last_triage_op_id: str | None
    seen: bool
    starred: bool
    pinned: bool


@dataclass(frozen=True)
class TriageUndoToken:
    op_id: str
    previous_folder_state: FolderState
    previous_snooze_until: str | None
    previous_reply_reminder_at: str | None
    previous_reply_reminder_active: bool
    previous_split_category: SplitCategory
    expected_inbound_rev: int


@dataclass(frozen=True)
class DraftBlock:
    block_id: str
    html: str
    sha256: str


@dataclass(frozen=True)
class DraftPatchOutcome:
    status: Literal["applied", "conflict"]
    blocks: tuple[DraftBlock, ...]
    draft_revision: int
    conflict_reason: str | None = None


def parse_folder_state(raw: str | None) -> FolderState:
    if raw == "archived":
        return "archived"
    if raw == "snoozed":
        return "snoozed"
    if raw == "trashed":
        return "trashed"
    return "inbox"


def parse_split_category(raw: str | None) -> SplitCategory:
    if raw == "updates":
        return "updates"
    if raw == "forums":
        return "forums"
    if raw == "promotions":
        return "promotions"
    return "primary"


def hash_block_html(html: str) -> str:
    return hashlib.sha256(html.strip().encode("utf-8")).hexdigest()


def make_draft_block(block_id: str, html: str) -> DraftBlock:
    clean_id = block_id.strip()
    if not clean_id:
        raise ValidationError("Draft block_id must be non-empty.")
    return DraftBlock(block_id=clean_id, html=html, sha256=hash_block_html(html))


def compute_draft_payload_sha256(
    *,
    draft_id: str,
    email_account: str,
    recipients: list[str],
    cc: list[str],
    bcc: list[str],
    subject: str,
    body_html: str,
    attachment_hashes: list[str],
    base_inbound_rev: int,
) -> str:
    canonical = {
        "draft_id": draft_id,
        "email_account": email_account,
        "recipients": sorted(recipients),
        "cc": sorted(cc),
        "bcc": sorted(bcc),
        "subject": subject.strip(),
        "body_html": body_html.strip(),
        "attachment_hashes": sorted(attachment_hashes),
        "base_inbound_rev": base_inbound_rev,
    }
    encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def resolve_effective_policy(
    *,
    via: ActorVia,
    op_kind: str,
    is_agent_user: bool,
    custom_rules: dict[str, PolicyMode] | None,
) -> PolicyMode:
    if custom_rules and custom_rules.get("send") == "apply":
        raise PolicyDeniedError("Agent policy may never allow auto-apply for outbound send.")
    if op_kind == "send" and (is_agent_user or via != "human_ui"):
        return "deny"
    if via == "human_ui" and not is_agent_user:
        return "apply"
    merged: dict[str, PolicyMode] = dict(DEFAULT_AGENT_POLICY_RULES)
    if custom_rules:
        for key, value in custom_rules.items():
            merged[key] = value
    mode = merged.get(op_kind, "propose")
    if op_kind == "send" and mode == "apply":
        return "deny"
    return mode


def apply_triage_op(
    state: ThreadStateModel,
    *,
    op_id: str,
    action: TriageActionKind,
    snooze_until: str | None = None,
    reply_reminder_at: str | None = None,
    split_category: SplitCategory | None = None,
    expected_thread_rev: int | None = None,
) -> tuple[ThreadStateModel, TriageUndoToken]:
    if expected_thread_rev is not None and expected_thread_rev != state.thread_rev:
        raise StaleRevisionError(
            f"Expected thread_rev {expected_thread_rev}, actual {state.thread_rev}.",
            details={"expected": expected_thread_rev, "actual": state.thread_rev},
        )

    undo = TriageUndoToken(
        op_id=op_id,
        previous_folder_state=state.folder_state,
        previous_snooze_until=state.snooze_until,
        previous_reply_reminder_at=state.reply_reminder_at,
        previous_reply_reminder_active=state.reply_reminder_active,
        previous_split_category=state.split_category,
        expected_inbound_rev=state.inbound_rev,
    )

    next_rev = state.thread_rev + 1
    if action == "archive":
        next_state = replace(
            state,
            folder_state="archived",
            snooze_until=None,
            thread_rev=next_rev,
            last_triage_op_id=op_id,
        )
    elif action == "move_to_inbox":
        next_state = replace(
            state,
            folder_state="inbox",
            snooze_until=None,
            thread_rev=next_rev,
            last_triage_op_id=op_id,
        )
    elif action == "snooze":
        if not snooze_until:
            raise ValidationError("Snooze requires a non-empty snooze_until timestamp.")
        next_state = replace(
            state,
            folder_state="snoozed",
            snooze_until=snooze_until,
            thread_rev=next_rev,
            last_triage_op_id=op_id,
        )
    elif action == "trash":
        next_state = replace(
            state,
            folder_state="trashed",
            snooze_until=None,
            reply_reminder_active=False,
            reply_reminder_at=None,
            thread_rev=next_rev,
            last_triage_op_id=op_id,
        )
    elif action == "set_reply_reminder":
        if not reply_reminder_at:
            raise ValidationError("Reply reminder requires a non-empty reply_reminder_at timestamp.")
        next_state = replace(
            state,
            reply_reminder_at=reply_reminder_at,
            reply_reminder_active=True,
            thread_rev=next_rev,
            last_triage_op_id=op_id,
        )
    elif action == "clear_reply_reminder":
        next_state = replace(
            state,
            reply_reminder_at=None,
            reply_reminder_active=False,
            thread_rev=next_rev,
            last_triage_op_id=op_id,
        )
    elif action == "set_split":
        if split_category is None:
            raise ValidationError("set_split requires split_category.")
        next_state = replace(
            state,
            split_category=split_category,
            thread_rev=next_rev,
            last_triage_op_id=op_id,
        )
    else:
        raise ValidationError(f"Unsupported triage action '{action}'.")

    return next_state, undo


def apply_flag_op(state: ThreadStateModel, *, action: FlagActionKind) -> ThreadStateModel:
    if action == "mark_read":
        return replace(state, seen=True)
    if action == "mark_unread":
        return replace(state, seen=False)
    if action == "star":
        return replace(state, starred=True)
    if action == "unstar":
        return replace(state, starred=False)
    if action == "pin":
        return replace(state, pinned=True)
    if action == "unpin":
        return replace(state, pinned=False)
    raise ValidationError(f"Unsupported flag action '{action}'.")


def apply_inbound_arrival(state: ThreadStateModel, *, op_id: str) -> ThreadStateModel:
    next_folder: FolderState = state.folder_state
    if state.folder_state in ("archived", "snoozed"):
        next_folder = "inbox"
    return replace(
        state,
        folder_state=next_folder,
        snooze_until=None if next_folder == "inbox" else state.snooze_until,
        reply_reminder_active=False,
        reply_reminder_at=None,
        seen=False,
        thread_rev=state.thread_rev + 1,
        inbound_rev=state.inbound_rev + 1,
        last_triage_op_id=op_id,
    )


def apply_due_timer(
    state: ThreadStateModel,
    *,
    now_iso: str,
    op_id: str,
) -> tuple[ThreadStateModel, bool]:
    changed = False
    current = state
    if current.folder_state == "snoozed" and current.snooze_until and current.snooze_until <= now_iso:
        current = replace(
            current,
            folder_state="inbox",
            snooze_until=None,
            seen=False,
            thread_rev=current.thread_rev + 1,
            last_triage_op_id=op_id,
        )
        changed = True
    if (
        current.reply_reminder_active
        and current.reply_reminder_at
        and current.reply_reminder_at <= now_iso
    ):
        current = replace(
            current,
            folder_state="inbox" if current.folder_state != "trashed" else current.folder_state,
            reply_reminder_active=False,
            reply_reminder_at=None,
            seen=False,
            thread_rev=current.thread_rev + 1,
            last_triage_op_id=op_id,
        )
        changed = True
    return current, changed


def apply_revision_aware_undo(
    state: ThreadStateModel,
    *,
    undo: TriageUndoToken,
    undo_op_id: str,
) -> ThreadStateModel:
    if state.inbound_rev != undo.expected_inbound_rev:
        raise UndoConflictError(
            "Cannot undo: a new inbound reply arrived and reopened this conversation.",
            details={"expected_inbound_rev": undo.expected_inbound_rev, "actual_inbound_rev": state.inbound_rev},
        )
    if state.last_triage_op_id != undo.op_id:
        raise UndoConflictError(
            "Cannot undo: another team action modified this conversation after your action.",
            details={"expected_op_id": undo.op_id, "actual_op_id": state.last_triage_op_id},
        )
    return replace(
        state,
        folder_state=undo.previous_folder_state,
        snooze_until=undo.previous_snooze_until,
        reply_reminder_at=undo.previous_reply_reminder_at,
        reply_reminder_active=undo.previous_reply_reminder_active,
        split_category=undo.previous_split_category,
        thread_rev=state.thread_rev + 1,
        last_triage_op_id=undo_op_id,
    )


def apply_block_patch(
    blocks: tuple[DraftBlock, ...],
    *,
    draft_revision: int,
    target_block_id: str,
    expected_block_sha256: str | None,
    new_html: str,
) -> DraftPatchOutcome:
    updated: list[DraftBlock] = []
    matched = False
    for block in blocks:
        if block.block_id == target_block_id:
            matched = True
            if expected_block_sha256 is not None and block.sha256 != expected_block_sha256:
                return DraftPatchOutcome(
                    status="conflict",
                    blocks=blocks,
                    draft_revision=draft_revision,
                    conflict_reason="Target block changed since proposal was created.",
                )
            updated.append(make_draft_block(target_block_id, new_html))
        else:
            updated.append(block)
    if not matched:
        updated.append(make_draft_block(target_block_id, new_html))
    return DraftPatchOutcome(
        status="applied",
        blocks=tuple(updated),
        draft_revision=draft_revision + 1,
    )


def validate_send_seal(
    *,
    payload_sha256: str,
    sealed_sha256: str | None,
    sealed_by: str | None,
    sealer_is_agent: bool,
    base_inbound_rev: int,
    current_inbound_rev: int,
    active_draft_claim_holder: str | None,
    sender_user: str,
) -> None:
    if not sealed_by or not sealed_sha256 or sealer_is_agent:
        raise HumanSealRequiredError("Outbound send requires a verified human Send Seal.")
    if sealed_sha256 != payload_sha256:
        raise SealMismatchError(
            "Draft content changed after sealing; re-seal before sending.",
            details={"sealed_sha256": sealed_sha256, "payload_sha256": payload_sha256},
        )
    if current_inbound_rev != base_inbound_rev:
        raise CollisionBlockedError(
            "A new reply arrived in this conversation; review and rebase before sending.",
            details={"base_inbound_rev": base_inbound_rev, "current_inbound_rev": current_inbound_rev},
        )
    if active_draft_claim_holder and active_draft_claim_holder != sender_user:
        raise CollisionBlockedError(
            f"{active_draft_claim_holder} is currently drafting a reply in this conversation.",
            details={"claim_holder": active_draft_claim_holder},
        )
