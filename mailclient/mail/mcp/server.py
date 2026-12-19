"""Streamable HTTP JSON-RPC 2.0 MCP server calling only mailclient.mail facades (ADR-0001)."""

from __future__ import annotations

import json
from typing import Any

import frappe

from mailclient import mail
from mailclient.mail.http.shapes import CONTRACT_SCHEMA, parse_expected_draft_revision

MCP_PROTOCOL_VERSION = "2025-11-25"


def _tool_definitions() -> list[dict[str, Any]]:
    tools: list[dict[str, Any]] = []
    for op in CONTRACT_SCHEMA["operations"]:
        tools.append(
            {
                "name": f"mail.{op['name']}",
                "description": op["description"],
                "inputSchema": op["input_schema"],
                "annotations": {"tier": op["tier"]},
            }
        )
    return tools


def _dispatch_tool(tool_name: str, args: dict[str, Any]) -> Any:
    op = tool_name.removeprefix("mail.")
    if op == "get_boot_context":
        return mail.get_boot_context(include_csrf=False)
    if op == "list_accounts":
        return mail.list_user_accounts()
    if op == "set_account_enabled":
        return mail.set_account_enabled_for_mailclient(
            email_account=str(args["email_account"]),
            enabled=bool(args.get("enabled", True)),
            via="mcp",
        )
    if op == "save_user_settings":
        raw_settings = args.get("settings")
        return mail.save_user_settings(
            settings=dict(raw_settings) if isinstance(raw_settings, dict) else {},
            via="mcp",
        )
    if op == "list_imap_sync_configs":
        return mail.list_imap_sync_configs()
    if op == "save_imap_sync_config":
        raw_cfg = args.get("config")
        return mail.save_imap_sync_config(
            email_account=str(args["email_account"]),
            config=dict(raw_cfg) if isinstance(raw_cfg, dict) else {},
            via="mcp",
        )
    if op == "restore_sent":
        return mail.restore_sent(email_account=str(args["email_account"]), via="mcp")
    if op == "read_imap_folder":
        return mail.read_imap_folder(email_account=str(args["email_account"]), folder=str(args["folder"]), via="mcp")
    if op == "discover_imap_folders":
        return mail.discover_imap_folders(
            email_account=str(args["email_account"]),
            via="mcp",
        )
    if op == "list_conversations":
        return mail.list_conversations(
            email_account=args.get("email_account"),
            folder=args.get("folder", "inbox"),
            split_category=args.get("split_category"),
            query=args.get("query"),
            limit=int(args.get("limit", 50)),
            offset=int(args.get("offset", 0)),
        )
    if op == "get_conversation":
        return mail.get_conversation_detail(
            thread_id=str(args["thread_id"]),
            include_linked_context=bool(args.get("include_linked_context", True)),
        )
    if op == "get_deltas":
        raw_seen = args.get("seen_op_ids")
        seen_ids = [str(item) for item in raw_seen] if isinstance(raw_seen, list) else None
        return mail.get_deltas_since(
            since_seq=args.get("since_seq"),
            seen_op_ids=seen_ids,
            limit=args.get("limit"),
        )
    if op == "list_sync_threads":
        return mail.list_sync_threads(
            after_thread_id=str(args.get("after_thread_id") or ""),
            limit=args.get("limit"),
        )
    if op == "get_conversations_batch":
        return mail.get_conversations_batch(
            thread_ids=args.get("thread_ids"),
            include_linked_context=bool(args.get("include_linked_context", False)),
        )
    if op == "triage":
        return mail.apply_triage(
            thread_id=str(args["thread_id"]),
            action=args["action"],
            via="mcp",
            op_id=args.get("op_id"),
            snooze_until=args.get("snooze_until"),
            reply_reminder_at=args.get("reply_reminder_at"),
            split_category=args.get("split_category"),
            expected_thread_rev=args.get("expected_thread_rev"),
            rationale=str(args.get("rationale", "")),
        )
    if op == "undo_triage":
        return mail.undo_triage(
            thread_id=str(args["thread_id"]),
            target_op_id=str(args["target_op_id"]),
            via="mcp",
            op_id=args.get("op_id"),
        )
    if op == "toggle_flag":
        return mail.apply_user_flag(
            thread_id=str(args["thread_id"]),
            action=args["action"],
            via="mcp",
            op_id=args.get("op_id"),
        )
    if op == "acquire_claim":
        return mail.acquire_claim(
            thread_id=str(args["thread_id"]),
            kind=args["kind"],
            ttl_seconds=int(args.get("ttl_seconds", 90)),
            via="mcp",
        )
    if op == "release_claim":
        return mail.release_claim(
            thread_id=str(args["thread_id"]),
            claim_epoch=args.get("claim_epoch"),
            via="mcp",
        )
    if op == "upsert_draft":
        return mail.create_or_update_draft(
            email_account=str(args["email_account"]),
            recipients=list(args["recipients"]),
            subject=str(args["subject"]),
            body_html=str(args["body_html"]),
            thread_id=args.get("thread_id"),
            draft_id=args.get("draft_id"),
            cc=args.get("cc"),
            bcc=args.get("bcc"),
            rationale=str(args.get("rationale", "")),
            attachment_files=args.get("attachment_files"),
            via="mcp",
        )
    if op == "patch_draft_block":
        return mail.patch_draft_block(
            draft_id=str(args["draft_id"]),
            target_block_id=str(args["target_block_id"]),
            expected_block_sha256=args.get("expected_block_sha256"),
            new_html=str(args["new_html"]),
            via="mcp",
        )
    if op == "seal_and_send":
        return mail.seal_and_queue_draft(
            draft_id=str(args["draft_id"]),
            undo_window_seconds=int(args.get("undo_window_seconds", 5)),
            expected_payload_sha256=args.get("expected_payload_sha256"),
            expected_draft_revision=parse_expected_draft_revision(
                args.get("expected_draft_revision"), form_encoded=False
            ),
            via="mcp",
        )
    if op == "cancel_send":
        return mail.cancel_queued_send(
            draft_id=str(args["draft_id"]),
            expected_draft_revision=parse_expected_draft_revision(
                args.get("expected_draft_revision"), form_encoded=False
            ),
            via="mcp",
        )
    if op == "release_send":
        return mail.release_sealed_draft(
            draft_id=str(args["draft_id"]),
            force_immediate=bool(args.get("force_immediate", False)),
            expected_draft_revision=parse_expected_draft_revision(
                args.get("expected_draft_revision"), form_encoded=False
            ),
            via="mcp",
        )
    if op == "list_proposals":
        return mail.list_proposals(
            status=args.get("status", "proposed"),
            thread_id=args.get("thread_id"),
        )
    if op == "create_proposal":
        return mail.create_proposal(
            thread_id=str(args["thread_id"]),
            op_kind=args["op_kind"],
            args=dict(args["args"]),
            rationale=str(args.get("rationale", "")),
            target_draft=args.get("target_draft"),
            target_block_id=args.get("target_block_id"),
            target_block_sha256=args.get("target_block_sha256"),
            via="mcp",
        )
    if op == "decide_proposal":
        return mail.decide_proposal(
            proposal_id=str(args["proposal_id"]),
            decision=args["decision"],
            note=str(args.get("note", "")),
            via="mcp",
        )
    if op == "link_doctype":
        return mail.link_doctype_to_thread(
            thread_id=str(args["thread_id"]),
            link_doctype=str(args["link_doctype"]),
            link_name=str(args["link_name"]),
            via="mcp",
        )
    if op == "unlink_doctype":
        return mail.unlink_doctype_from_thread(
            thread_id=str(args["thread_id"]),
            link_doctype=str(args["link_doctype"]),
            link_name=str(args["link_name"]),
            via="mcp",
        )
    if op == "search_doctypes":
        return mail.search_linkable_records(
            query=str(args.get("query", "")),
            doctype=args.get("doctype"),
            limit=int(args.get("limit", 12)),
        )
    if op == "list_doctype_verbs":
        return mail.list_doctype_verbs(
            doctype=str(args["doctype"]),
            docname=str(args["docname"]),
        )
    if op == "execute_doctype_verb":
        return mail.execute_doctype_verb(
            thread_id=str(args["thread_id"]),
            doctype=str(args["doctype"]),
            docname=str(args["docname"]),
            verb=str(args["verb"]),
            expected_modified=args.get("expected_modified"),
            params=args.get("params"),
            via="mcp",
        )
    if op == "create_todo":
        return mail.create_thread_todo(
            thread_id=str(args["thread_id"]),
            allocated_to=str(args["allocated_to"]),
            description=str(args["description"]),
            priority=args.get("priority", "Medium"),
            due_date=args.get("due_date"),
            via="mcp",
        )
    if op == "list_todos":
        return mail.list_todos(
            scope=args.get("scope", "assigned_to_me"),
            thread_id=args.get("thread_id"),
            include_closed=bool(args.get("include_closed", False)),
        )
    if op == "update_todo":
        return mail.update_todo_status(
            todo_name=str(args["todo_name"]),
            status=args.get("status"),
            allocated_to=args.get("allocated_to"),
            priority=args.get("priority"),
            via="mcp",
        )
    if op == "claim_handoff":
        return mail.claim_handoff(
            todo_name=str(args["todo_name"]),
            ttl_seconds=int(args.get("ttl_seconds", 300)),
            via="mcp",
        )
    if op == "hand_back_handoff":
        return mail.hand_back_handoff(
            todo_name=str(args["todo_name"]),
            lease_generation=int(args["lease_generation"]),
            hand_back_to=args.get("hand_back_to"),
            summary_note=str(args.get("summary_note", "")),
            via="mcp",
        )
    if op == "add_comment":
        return mail.add_internal_comment(
            thread_id=str(args["thread_id"]),
            content=str(args["content"]),
            mentions=args.get("mentions"),
            via="mcp",
        )
    raise mail.ValidationError(f"Unknown MCP tool '{tool_name}'.")


def process_jsonrpc_message(body: dict[str, Any]) -> dict[str, Any]:
    req_id = body.get("id")
    method = str(body.get("method") or "")
    params = body.get("params") or {}

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "serverInfo": {"name": "frappe-mailclient", "version": "0.1.0"},
                "capabilities": {"tools": {"listChanged": False}, "resources": {"listChanged": False}},
            },
        }
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": _tool_definitions()}}
    if method == "resources/list":
        accounts = mail.list_user_accounts()
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "resources": [
                    {
                        "uri": f"mailclient://account/{acct['name']}/inbox",
                        "name": f"Inbox ({acct['label']})",
                        "mimeType": "application/json",
                    }
                    for acct in accounts
                ]
            },
        }
    if method == "tools/call":
        tool_name = str(params.get("name") or "")
        arguments = dict(params.get("arguments") or {})
        try:
            outcome = _dispatch_tool(tool_name, arguments)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "isError": False,
                    "structuredContent": outcome,
                    "content": [{"type": "text", "text": json.dumps(outcome, sort_keys=True)}],
                },
            }
        except mail.MailClientError as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "isError": True,
                    "structuredContent": {"code": exc.code, "message": exc.message, "details": exc.details},
                    "content": [{"type": "text", "text": f"[{exc.code}] {exc.message}"}],
                },
            }

    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method '{method}' not found."},
    }


@frappe.whitelist()
def handle_rpc(payload: Any = None) -> dict[str, Any]:
    if payload is None:
        raw = frappe.request.get_data(as_text=True) if getattr(frappe, "request", None) else "{}"
        body = json.loads(raw or "{}")
    elif isinstance(payload, str):
        body = json.loads(payload)
    else:
        body = dict(payload)
    return process_jsonrpc_message(body)
