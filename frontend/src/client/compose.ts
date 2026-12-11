import type { ComposePrefill, MessageItem } from "@/client/types";

const FORWARD_PREFIXES = ["fwd:", "fw:", "wg:"];

export function forwardSubject(subject: string): string {
  const trimmed = subject.trim();
  const lower = trimmed.toLowerCase();
  return FORWARD_PREFIXES.some((p) => lower.startsWith(p)) ? trimmed : `Fwd: ${trimmed}`;
}

export function splitRecipients(value: string): string[] {
  return value
    .split(/[,;]/)
    .map((s) => s.trim())
    .filter(Boolean);
}

function escapeHtml(text: string): string {
  return text.replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;");
}

/** Composer textarea text -> one escaped <p> per non-empty line. */
export function textToHtml(text: string): string {
  return text
    .split("\n")
    .map((line) => line.trim())
    .filter(Boolean)
    .map((line) => `<p>${escapeHtml(line)}</p>`)
    .join("");
}

/** Sanitized message HTML -> plain text with block boundaries kept as line breaks. */
export function htmlToText(html: string): string {
  const withBreaks = html
    .replace(/<br\s*\/?>/gi, "\n")
    .replace(/<\/(p|div|li|tr|h[1-6]|blockquote)>/gi, "$&\n");
  const doc = new DOMParser().parseFromString(withBreaks, "text/html");
  return (doc.body.textContent ?? "").replace(/\n{3,}/g, "\n\n").trim();
}

function senderLabel(msg: MessageItem): string {
  return msg.sender_full_name && msg.sender_full_name !== msg.sender
    ? `${msg.sender_full_name} <${msg.sender}>`
    : msg.sender;
}

function messageDate(msg: MessageItem): string {
  return msg.communication_date.split(".")[0] ?? msg.communication_date;
}

export function buildForwardBody(msg: MessageItem): string {
  const from = senderLabel(msg);
  const header = [
    "---------- Forwarded message ---------",
    `From: ${from}`,
    `Date: ${messageDate(msg)}`,
    `Subject: ${msg.subject}`,
    `To: ${msg.recipients}`,
    ...(msg.cc ? [`Cc: ${msg.cc}`] : []),
  ];
  return ["", "", ...header, "", htmlToText(msg.body_html)].join("\n");
}

/** Blank lines for the new text, then the original quoted with "> " prefixes. */
export function buildReplyBody(msg: MessageItem): string {
  const quoted = htmlToText(msg.body_html)
    .split("\n")
    .map((line) => (line.trim() ? `> ${line}` : ">"));
  return ["", "", `On ${messageDate(msg)}, ${senderLabel(msg)} wrote:`, ...quoted].join("\n");
}

export function composerTitle(prefill: ComposePrefill | null, agentDraft: boolean): string {
  if (agentDraft) return "Review agent draft";
  if (prefill?.forward) return "Forward";
  return prefill ? "New message" : "Reply";
}
