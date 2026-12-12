"""Text helpers for product pages."""
from __future__ import annotations

import html
import re
import unicodedata


def slugify(text: str) -> str:
    """'Café Crème 2L!' -> 'cafe-creme-2l'."""
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", ascii_text.lower()).strip("-")


def truncate(text: str, limit: int, suffix: str = "…") -> str:
    """At most `limit` characters including the suffix, cut at a word boundary when possible."""
    if len(text) <= limit:
        return text
    cut = text[: limit - len(suffix)]
    if " " in cut:
        cut = cut[: cut.rindex(" ")]
    return cut.rstrip() + suffix


def render_product_card(name: str, price: str, tags: list[str]) -> str:
    """HTML for a product card. Every user-supplied value is escaped."""
    tag_html = "".join(f'<li class="tag">{html.escape(t)}</li>' for t in tags)
    return (f'<article class="card"><h2>{html.escape(name)}</h2>'
            f'<p class="price">{html.escape(price)}</p><ul>{tag_html}</ul></article>')
