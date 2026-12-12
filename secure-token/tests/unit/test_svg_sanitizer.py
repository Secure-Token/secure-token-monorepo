"""Generated SVG is rebuilt from an allowlist: nothing in it can run, fetch or expand."""
import pytest

from src.st_app.generation import GenerationError, extract_svg, sanitize_svg

GOOD = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 50"><title>Flow</title>'
        '<rect x="5" y="5" width="40" height="20" fill="#1f6feb"/><text x="10" y="20" font-size="12">API</text></svg>')


def test_clean_svg_survives_intact():
    out = sanitize_svg(GOOD)
    assert "<rect" in out and "API" in out and 'viewBox="0 0 100 50"' in out


def test_extract_ignores_prose_fences_and_reasoning():
    reply = f"<think>plan the boxes</think>Here you go:\n```svg\n{GOOD}\n```\nHope it helps"
    assert extract_svg(reply).startswith("<svg") and extract_svg(reply).endswith("</svg>")
    with pytest.raises(GenerationError, match="did not return"):
        extract_svg("I cannot draw that.")


@pytest.mark.parametrize("payload, forbidden", [
    ('<script>alert(1)</script>', "<script"),
    ('<rect width="1" height="1" onclick="alert(1)"/>', "onclick"),
    ('<rect width="1" height="1" onload="x()"/>', "onload"),
    ('<foreignObject><div xmlns="http://www.w3.org/1999/xhtml">x</div></foreignObject>', "foreignObject"),
    ('<a href="javascript:alert(1)"><rect width="1" height="1"/></a>', "javascript"),
    ('<image href="https://evil.example/track.png" width="1" height="1"/>', "evil.example"),
    ('<use href="https://evil.example/s.svg#x"/>', "evil.example"),
    ('<rect width="1" height="1" style="fill:url(https://evil.example/x)"/>', "evil.example"),
    ('<style>@import url(https://evil.example/x.css);</style>', "@import"),
    ('<iframe src="https://evil.example"/>', "iframe"),
])
def test_active_or_external_content_is_removed(payload, forbidden):
    svg = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><circle r="2"/>{payload}</svg>'
    assert forbidden not in sanitize_svg(svg)


def test_internal_references_and_inline_images_are_kept():
    svg = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><defs><linearGradient id="g">'
           '<stop offset="0" stop-color="#fff"/></linearGradient></defs><rect width="5" height="5" fill="url(#g)"/>'
           '<use href="#g"/><image href="data:image/png;base64,iVBORw0KGgo=" width="1" height="1"/></svg>')
    out = sanitize_svg(svg)
    assert 'href="#g"' in out and "data:image/png;base64" in out and 'fill="url(#g)"' in out


@pytest.mark.parametrize("svg, code", [
    ('<?xml version="1.0"?><!DOCTYPE svg [<!ENTITY a "aaaa">]><svg xmlns="http://www.w3.org/2000/svg">&a;</svg>',
     "SVG_DTD_FORBIDDEN"),
    ("<svg><rect></svg>", "SVG_INVALID"),
    ('<html xmlns="http://www.w3.org/1999/xhtml"/>', "SVG_INVALID"),
    ('<svg xmlns="http://www.w3.org/2000/svg">' + "<rect/>" * 40000 + "</svg>", "SVG_TOO_LARGE"),
    ('<svg xmlns="http://www.w3.org/2000/svg"><script>x</script></svg>', "SVG_EMPTY"),
])
def test_unsafe_or_broken_documents_are_refused(svg, code):
    with pytest.raises(GenerationError) as error:
        sanitize_svg(svg)
    assert error.value.code == code
