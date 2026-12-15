"""Complete-history pagination for local-first clients: keyset thread listing and batched detail fetch."""

from __future__ import annotations

from typing import Any

import frappe

from mailclient.mail._core.accounts import get_allowed_account_names
from mailclient.mail._core.conversations import (
    CONVERSATION_ROW_FIELDS,
    HeaderRow,
    build_conversation_rows,
    get_conversation_detail,
    read_latest_seq,
)
from mailclient.mail._core.errors import (
    AccountAccessDeniedError,
    NotFoundError,
    ValidationError,
    parse_int_arg,
)

SYNC_THREADS_MAX_LIMIT = 500
BATCH_MAX_THREADS = 20


def list_sync_threads(
    *,
    user: str | None = None,
    after_thread_id: str = "",
    limit: Any = SYNC_THREADS_MAX_LIMIT,
) -> dict[str, Any]:
    """Page every thread of every allowed account (enabled or not) by unique name ascending.

    Every page reports as_of_seq, but a client must keep the first page's value (the walk-start
    watermark) and replay get_deltas from it after the walk. A thread created mid-walk with a key
    below the cursor is absent from later pages; only its delta above the first watermark brings it in.
    A walk resumed from next_after after an interruption keeps that first watermark. A write that
    commits more than DELTA_OVERLAP_WINDOW sequence numbers below a consumed cursor is skipped by
    get_deltas; the next full walk returns its current row, so clients must re-walk periodically.
    """
    resolved_user = user or frappe.session.user
    page_size = min(max(parse_int_arg(limit, name="limit", default=SYNC_THREADS_MAX_LIMIT), 1), SYNC_THREADS_MAX_LIMIT)
    # Read the cursor before the rows so a write racing the page is replayed by get_deltas.
    as_of_seq = read_latest_seq()
    allowed = get_allowed_account_names(resolved_user)
    if not allowed:
        return {"threads": [], "next_after": None, "as_of_seq": as_of_seq}

    filters: dict[str, Any] = {"email_account": ["in", allowed]}
    if after_thread_id:
        filters["name"] = [">", after_thread_id]
    rows = frappe.get_all(
        "Mail Thread State",
        filters=filters,
        fields=["name", *CONVERSATION_ROW_FIELDS],
        order_by="name asc",
        limit_page_length=page_size + 1,
        ignore_permissions=True,
    )
    page = rows[:page_size]
    next_after = str(page[-1]["name"]) if len(rows) > page_size else None
    return {
        "threads": build_conversation_rows(page, resolved_user),
        "next_after": next_after,
        "as_of_seq": as_of_seq,
    }


def get_conversations_batch(
    *,
    thread_ids: Any,
    user: str | None = None,
    include_linked_context: bool = False,
) -> dict[str, Any]:
    """Fetch up to BATCH_MAX_THREADS details; unknown and forbidden threads both land in `missing`."""
    if not isinstance(thread_ids, list) or not 1 <= len(thread_ids) <= BATCH_MAX_THREADS:
        raise ValidationError(f"thread_ids must be a list of 1 to {BATCH_MAX_THREADS} thread IDs.")
    if not all(isinstance(tid, str) and tid for tid in thread_ids):
        raise ValidationError("thread_ids must contain only non-empty strings.")
    if len(set(thread_ids)) != len(thread_ids):
        raise ValidationError("thread_ids must be unique.")

    resolved_user = user or frappe.session.user
    details: list[dict[str, Any]] = []
    missing: list[str] = []
    # Filled only after each thread's account passes the access check; lives for this call alone.
    headers_by_account: dict[str, list[HeaderRow]] = {}
    for tid in thread_ids:
        try:
            details.append(
                get_conversation_detail(
                    thread_id=tid,
                    user=resolved_user,
                    include_linked_context=include_linked_context,
                    headers_by_account=headers_by_account,
                )
            )
        except (NotFoundError, AccountAccessDeniedError):
            missing.append(tid)
    return {"details": details, "missing": missing}
