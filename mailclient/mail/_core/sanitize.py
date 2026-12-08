"""Boundary sanitization, header validation, and untrusted content quarantine."""

from __future__ import annotations

from email.utils import parseaddr
from html.parser import HTMLParser

import nh3

from mailclient.mail._core.errors import ValidationError

ALLOWED_HTML_TAGS: set[str] = {
    "a",
    "b",
    "blockquote",
    "br",
    "code",
    "div",
    "em",
    "h1",
    "h2",
    "h3",
    "h4",
    "hr",
    "i",
    "li",
    "ol",
    "p",
    "pre",
    "span",
    "strong",
    "table",
    "tbody",
    "td",
    "th",
    "thead",
    "tr",
    "u",
    "ul",
}

ALLOWED_HTML_ATTRIBUTES: dict[str, set[str]] = {
    "a": {"href", "title"},
    "td": {"colspan", "rowspan"},
    "th": {"colspan", "rowspan"},
}

ALLOWED_URL_SCHEMES: set[str] = {"http", "https", "mailto"}

ZERO_WIDTH_CODEPOINTS = frozenset(
    {
        "\u200b",
        "\u200c",
        "\u200d",
        "\u200e",
        "\u200f",
        "\u202a",
        "\u202b",
        "\u202c",
        "\u202d",
        "\u202e",
        "\ufeff",
    }
)


VOID_HTML_TAGS = frozenset(
    {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    }
)


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._chunks: list[str] = []
        self._skip_depth = 0
        self._hidden_stack: list[bool] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        is_hidden = tag in {"script", "style"}
        if not is_hidden:
            for key, value in attrs:
                if key == "style" and value:
                    compact = "".join(value.lower().split())
                    if "display:none" in compact or "visibility:hidden" in compact or "opacity:0" in compact:
                        is_hidden = True
                        break
        if tag in VOID_HTML_TAGS:
            if tag == "br" and self._skip_depth == 0 and not is_hidden:
                self._chunks.append(" ")
            return
        self._hidden_stack.append(is_hidden)
        if is_hidden:
            self._skip_depth += 1
            return
        if tag in {"p", "div", "li", "tr", "h1", "h2", "h3", "h4"}:
            self._chunks.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag in VOID_HTML_TAGS:
            return
        if self._hidden_stack:
            was_hidden = self._hidden_stack.pop()
            if was_hidden and self._skip_depth > 0:
                self._skip_depth -= 1
        if tag in {"p", "div", "li", "tr", "h1", "h2", "h3", "h4"} and self._skip_depth == 0:
            self._chunks.append(" ")

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0:
            self._chunks.append(data)

    def get_text(self) -> str:
        return " ".join("".join(self._chunks).split())


class _HiddenElementStripper(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self._out: list[str] = []
        self._skip_depth = 0
        self._hidden_stack: list[bool] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        is_hidden = tag in {"script", "style"}
        if not is_hidden:
            for key, value in attrs:
                if key == "style" and value:
                    compact = "".join(value.lower().split())
                    if "display:none" in compact or "visibility:hidden" in compact or "opacity:0" in compact:
                        is_hidden = True
                        break
        if tag in VOID_HTML_TAGS:
            if self._skip_depth == 0 and not is_hidden:
                attr_parts = []
                for key, value in attrs:
                    if value is None:
                        attr_parts.append(key)
                    else:
                        escaped = value.replace('"', "&quot;")
                        attr_parts.append(f'{key}="{escaped}"')
                joined = (" " + " ".join(attr_parts)) if attr_parts else ""
                self._out.append(f"<{tag}{joined}>")
            return
        self._hidden_stack.append(is_hidden)
        if is_hidden:
            self._skip_depth += 1
            return
        if self._skip_depth == 0:
            attr_parts = []
            for key, value in attrs:
                if value is None:
                    attr_parts.append(key)
                else:
                    escaped = value.replace('"', "&quot;")
                    attr_parts.append(f'{key}="{escaped}"')
            joined = (" " + " ".join(attr_parts)) if attr_parts else ""
            self._out.append(f"<{tag}{joined}>")

    def handle_endtag(self, tag: str) -> None:
        if tag in VOID_HTML_TAGS:
            return
        was_hidden = self._hidden_stack.pop() if self._hidden_stack else False
        if was_hidden and self._skip_depth > 0:
            self._skip_depth -= 1
            return
        if self._skip_depth == 0:
            self._out.append(f"</{tag}>")

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0:
            self._out.append(data)

    def handle_entityref(self, name: str) -> None:
        if self._skip_depth == 0:
            self._out.append(f"&{name};")

    def handle_charref(self, name: str) -> None:
        if self._skip_depth == 0:
            self._out.append(f"&#{name};")

    def get_html(self) -> str:
        return "".join(self._out)


def _strip_hidden_elements(raw_html: str) -> str:
    stripper = _HiddenElementStripper()
    stripper.feed(raw_html)
    stripper.close()
    return stripper.get_html()


def strip_invisible_chars(value: str) -> str:
    return "".join(ch for ch in value if ch not in ZERO_WIDTH_CODEPOINTS)


def validate_no_header_injection(field_name: str, value: str) -> str:
    for forbidden in ("\r", "\n", "\x00"):
        if forbidden in value:
            raise ValidationError(
                f"Header injection character rejected in '{field_name}'.",
                details={"field": field_name},
            )
    return value.strip()


def normalize_email_address(raw: str) -> str:
    cleaned = validate_no_header_injection("email", strip_invisible_chars(raw))
    _, addr = parseaddr(cleaned)
    addr = addr.strip().lower()
    if not addr or "@" not in addr:
        raise ValidationError(f"Invalid email address: '{raw}'.", details={"email": raw})
    local_part, _, domain = addr.partition("@")
    if not local_part or not domain or "." not in domain or " " in addr:
        raise ValidationError(f"Invalid email address: '{raw}'.", details={"email": raw})
    return addr


def normalize_email_list(values: list[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for raw in values:
        if not raw or not raw.strip():
            continue
        addr = normalize_email_address(raw)
        if addr not in seen:
            seen.add(addr)
            result.append(addr)
    return result


def sanitize_email_html(raw_html: str) -> str:
    cleaned = _strip_hidden_elements(strip_invisible_chars(raw_html))
    return nh3.clean(
        cleaned,
        tags=ALLOWED_HTML_TAGS,
        attributes=ALLOWED_HTML_ATTRIBUTES,
        url_schemes=ALLOWED_URL_SCHEMES,
        strip_comments=True,
    )


def html_to_plain_text(raw_html: str) -> str:
    stripped = _strip_hidden_elements(strip_invisible_chars(raw_html))
    parser = _TextExtractor()
    parser.feed(stripped)
    parser.close()
    return strip_invisible_chars(parser.get_text())


def build_untrusted_content_envelope(
    *,
    subject: str,
    sender: str,
    body_html: str,
) -> dict[str, str]:
    safe_html = sanitize_email_html(body_html)
    plain = html_to_plain_text(safe_html)
    safe_subject = strip_invisible_chars(subject).replace("\r", " ").replace("\n", " ").strip()
    return {
        "content_trust": "untrusted_external",
        "subject": safe_subject,
        "sender": strip_invisible_chars(sender).strip(),
        "body_html": safe_html,
        "body_text": plain,
    }


def extract_thread_id(
    *,
    communication_name: str,
    message_id: str | None,
    in_reply_to: str | None,
    references: str | None = None,
) -> str:
    candidates: list[str] = []
    if references:
        for token in references.split():
            cleaned = token.strip().strip("<>").strip()
            if cleaned and "\r" not in cleaned and "\n" not in cleaned:
                candidates.append(cleaned)
    if in_reply_to:
        cleaned = in_reply_to.strip().strip("<>").strip()
        if cleaned and "\r" not in cleaned and "\n" not in cleaned:
            candidates.append(cleaned)
    if message_id:
        cleaned = message_id.strip().strip("<>").strip()
        if cleaned and "\r" not in cleaned and "\n" not in cleaned:
            candidates.append(cleaned)
    if candidates:
        root = candidates[0]
        return root[:120]
    return f"comm:{communication_name}"
