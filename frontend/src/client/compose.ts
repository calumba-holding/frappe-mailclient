import type { ComposePrefill, MessageItem } from "@/client/types";

const FORWARD_PREFIXES = ["fwd:", "fw:", "wg:"];

export function forwardSubject(subject: string): string {
  const trimmed = subject.trim();
  const lower = trimmed.toLowerCase();
  return FORWARD_PREFIXES.some((p) => lower.startsWith(p)) ? trimmed : `Fwd: ${trimmed}`;
}

export function replyTarget(messages: readonly MessageItem[]) {
  const inbound = messages.findLast((message) => message.sent_or_received === "Received");
  if (inbound) return { to: inbound.sender, quoted: inbound };
  // A sent-only conversation has no sender to reply to. Leave group replies to the user.
  const quoted = messages.at(-1);
  const recipients = splitRecipients(quoted?.recipients ?? "");
  return { to: recipients.length === 1 ? recipients[0] ?? "" : "", quoted };
}

export function splitRecipients(value: string): string[] {
  // Keep the full mailbox for the server's address parser, including quoted names and comments.
  const addresses: string[] = [];
  let start = 0;
  let quoted = false;
  let comments = 0;
  for (let i = 0; i < value.length; i++) {
    const char = value[i];
    if (char === "\\" && (quoted || comments)) i++;
    else if (char === '"' && !comments) quoted = !quoted;
    else if (!quoted && char === "(") comments++;
    else if (comments && char === ")") comments--;
    else if (!quoted && !comments && (char === "," || char === ";")) {
      addresses.push(value.slice(start, i).trim());
      start = i + 1;
    }
  }
  addresses.push(value.slice(start).trim());
  return addresses.filter(Boolean);
}

function escapeHtml(text: string): string {
  return text.replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;");
}

function keepsWhitespace(line: string): boolean {
  let rest = line;
  while (rest.startsWith(">")) rest = rest.slice(rest.startsWith("> ") ? 2 : 1);
  return rest.startsWith(" ") || rest.includes("\t");
}

// A space after a space becomes &nbsp;, so runs survive HTML whitespace collapsing and the line still wraps.
function keepSpaceRuns(line: string): string {
  return line.split("").map((char, i) => (char === " " && line[i - 1] === " " ? "&nbsp;" : char)).join("");
}

/** Composer textarea text -> one escaped <p> per non-empty line; indented runs become one <pre>. */
export function textToHtml(text: string): string {
  const blocks: { pre: boolean; lines: string[] }[] = [];
  for (const raw of text.split("\n")) {
    const line = raw.trimEnd();
    if (!line.trim()) continue;
    const pre = keepsWhitespace(line);
    const last = blocks.at(-1);
    if (pre && last?.pre) last.lines.push(line);
    else blocks.push({ pre, lines: [line] });
  }
  return blocks
    .map(({ pre, lines }) =>
      pre ? `<pre>${escapeHtml(lines.join("\n"))}</pre>` : `<p>${keepSpaceRuns(escapeHtml(lines[0] ?? ""))}</p>`,
    )
    .join("");
}

const BLOCK_TAGS = new Set([
  "P", "DIV", "LI", "UL", "OL", "TABLE", "PRE", "BLOCKQUOTE", "H1", "H2", "H3", "H4", "H5", "H6",
]);
const LINK_PROTOCOLS = new Set(["http:", "https:", "mailto:"]);

function safeHref(href: string | null): string | null {
  if (!href) return null;
  try {
    return LINK_PROTOCOLS.has(new URL(href).protocol) ? href : null;
  } catch {
    return null;
  }
}

const SOFT_BREAK = "\u0000";
// Stands in for spaces inside <pre> so whitespace collapsing leaves the indentation alone.
const PRE_SPACE = "\u0001";

function compactParts(text: string): string {
  return text
    .split(SOFT_BREAK)
    .map((part) => part.trim())
    .filter(Boolean)
    .join(SOFT_BREAK);
}

function renderNode(node: Node, pre: boolean): string {
  if (node.nodeType === Node.TEXT_NODE) {
    const text = (node.textContent ?? "").replaceAll(SOFT_BREAK, "").replaceAll(PRE_SPACE, "");
    return pre
      ? text.replaceAll(" ", PRE_SPACE)
      : text.replaceAll("\n", " ").replaceAll("\t", " ").replaceAll("\r", " ");
  }
  if (!(node instanceof Element) || node.tagName === "STYLE" || node.tagName === "SCRIPT") return "";
  const tag = node.tagName;
  if (tag === "BR") return "\n";
  if (tag === "TR") {
    const cells = [...node.children]
      .filter((cell) => cell.tagName === "TD" || cell.tagName === "TH")
      .map((cell) => renderChildren(cell, pre).replaceAll(SOFT_BREAK, " ").replaceAll("\n", " ").trim());
    return cells.some(Boolean) ? `${SOFT_BREAK}${cells.join(" | ")}${SOFT_BREAK}` : "";
  }
  const inner = renderChildren(node, pre || tag === "PRE");
  if (tag === "A") {
    const href = safeHref(node.getAttribute("href"));
    const label = inner.trim();
    return href && href !== label && href !== `mailto:${label}` ? `${inner} <${href}>` : inner;
  }
  if (!BLOCK_TAGS.has(tag)) return inner;
  return compactParts(inner) ? `${SOFT_BREAK}${inner}${SOFT_BREAK}` : "\n\n";
}

function renderChildren(node: Node, pre: boolean): string {
  return [...node.childNodes].map((child) => renderNode(child, pre)).join("");
}

/** Sanitized message HTML -> plain text with block, row and cell boundaries kept, link targets inline. */
export function htmlToText(html: string): string {
  const doc = new DOMParser().parseFromString(html, "text/html");
  const lines = renderChildren(doc.body, false)
    .split("\n")
    .flatMap((hardLine) => {
      const parts = hardLine
        .split(SOFT_BREAK)
        .map((part) => part.split(" ").filter(Boolean).join(" "))
        .filter(Boolean);
      return parts.length > 0 ? parts : [""];
    });
  const kept = lines.filter((line, i) => line || lines[i - 1]);
  if (kept.at(-1) === "") kept.pop();
  return kept.join("\n").replaceAll(PRE_SPACE, " ").replaceAll("\u00a0", " ");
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
