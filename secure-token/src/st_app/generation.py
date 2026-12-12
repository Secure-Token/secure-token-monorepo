"""Design, image and template generation.

Designs (diagrams, icons, logos, illustrations, UI mockups) are written as SVG by a text model through the metered
gateway: cheap in tokens, editable, diffable, and possible on the local model. Raster images go to the OpenAI images
API only when a raster is explicitly requested and OPENAI_API_KEY is set; otherwise the request falls back to SVG and
says so. Every generated asset is sanitized, stored as a content-addressed artifact and audited.

Plan templates save a successful plan's task structure so later, similar work skips planning model calls entirely.
"""
from __future__ import annotations

import base64
import os
import re
import xml.etree.ElementTree as ET
from typing import Any

import httpx
from sqlalchemy.orm import Session

from .context_service import store_artifact
from .identity import audit

MAX_SVG_BYTES = 256 * 1024
MAX_PNG_BYTES = 8 * 1024 * 1024
DESIGN_KINDS = ("DIAGRAM", "ICON", "LOGO", "ILLUSTRATION", "MOCKUP", "CHART")
SVG_NS = "http://www.w3.org/2000/svg"
XLINK_NS = "http://www.w3.org/1999/xlink"

# Presentation elements only: no script, foreignObject (arbitrary HTML), iframe, animation of href, or external use.
ALLOWED_ELEMENTS = {
    "svg", "g", "defs", "title", "desc", "symbol", "use", "path", "rect", "circle", "ellipse", "line", "polyline",
    "polygon", "text", "tspan", "textPath", "linearGradient", "radialGradient", "stop", "pattern", "clipPath", "mask",
    "marker", "filter", "feGaussianBlur", "feOffset", "feBlend", "feColorMatrix", "feMerge", "feMergeNode",
    "feFlood", "feComposite", "feDropShadow", "image", "style",
}
ALLOWED_ATTRIBUTES = {
    "id", "class", "x", "y", "x1", "y1", "x2", "y2", "cx", "cy", "r", "rx", "ry", "width", "height", "d", "points",
    "viewBox", "preserveAspectRatio", "fill", "fill-opacity", "fill-rule", "stroke", "stroke-width", "stroke-opacity",
    "stroke-linecap", "stroke-linejoin", "stroke-dasharray", "stroke-dashoffset", "stroke-miterlimit", "opacity",
    "transform", "font-family", "font-size", "font-weight", "font-style", "text-anchor", "dominant-baseline",
    "letter-spacing", "offset", "stop-color", "stop-opacity", "gradientUnits", "gradientTransform", "patternUnits",
    "clip-path", "clip-rule", "mask", "marker-start", "marker-mid", "marker-end", "markerWidth", "markerHeight",
    "refX", "refY", "orient", "filter", "stdDeviation", "dx", "dy", "in", "in2", "result", "mode", "values",
    "flood-color", "flood-opacity", "operator", "href", "role", "aria-label", "aria-hidden", "version",
    "xml:space", "display", "visibility", "style", "rotate", "textLength", "lengthAdjust", "startOffset",
}
SAFE_HREF = re.compile(r"^(#[\w.-]+|data:image/(png|jpeg|gif|webp);base64,[A-Za-z0-9+/=\s]+)$")
UNSAFE_CSS = re.compile(r"(url\s*\(\s*['\"]?(?!#)|expression\s*\(|@import|javascript:|behavior\s*:)", re.IGNORECASE)


class GenerationError(Exception):
    def __init__(self, code: str, message: str, status: int = 422):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


# ===================================================================== SVG sanitizing
def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def extract_svg(text: str) -> str:
    """The first complete <svg>...</svg> in a model reply (fences and prose around it are ignored)."""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL)
    match = re.search(r"<svg\b.*?</svg>", text, flags=re.DOTALL | re.IGNORECASE)
    if not match:
        raise GenerationError("NO_SVG", "the model did not return an <svg> document")
    return match.group(0)


def sanitize_svg(svg: str) -> str:
    """Parse strictly and rebuild from an allowlist. Raises GenerationError on anything it cannot make safe."""
    raw = svg.encode("utf-8")
    if len(raw) > MAX_SVG_BYTES:
        raise GenerationError("SVG_TOO_LARGE", f"SVG exceeds {MAX_SVG_BYTES // 1024} KB")
    if re.search(r"<!(DOCTYPE|ENTITY)", svg, re.IGNORECASE):
        raise GenerationError("SVG_DTD_FORBIDDEN", "DOCTYPE/ENTITY declarations are not allowed")  # no entity expansion
    try:
        root = ET.fromstring(svg)
    except ET.ParseError as exc:
        raise GenerationError("SVG_INVALID", f"not well-formed SVG: {exc}") from exc
    if _local(root.tag) != "svg":
        raise GenerationError("SVG_INVALID", "the root element must be <svg>")

    def clean(element: ET.Element) -> None:
        for child in list(element):
            if not isinstance(child.tag, str) or _local(child.tag) not in ALLOWED_ELEMENTS:
                element.remove(child)
                continue
            clean(child)
        for name in list(element.attrib):
            local = _local(name)
            value = element.attrib[name]
            href = local == "href"
            if local.lower().startswith("on") or (local not in ALLOWED_ATTRIBUTES and not href) or href and not SAFE_HREF.match(value.strip()) or local == "style" and UNSAFE_CSS.search(value):
                del element.attrib[name]
        if _local(element.tag) == "style" and element.text and UNSAFE_CSS.search(element.text):
            element.text = ""
        if _local(element.tag) == "image" and not any(_local(a) == "href" for a in element.attrib):
            element.attrib.clear()  # an image without a safe inline source renders nothing

    clean(root)
    ET.register_namespace("", SVG_NS)
    ET.register_namespace("xlink", XLINK_NS)
    if "}" not in root.tag:
        root.set("xmlns", SVG_NS)
    if not root.get("viewBox") and root.get("width") and root.get("height"):
        root.set("viewBox", f"0 0 {re.sub(r'[^0-9.]', '', root.get('width', ''))} "
                            f"{re.sub(r'[^0-9.]', '', root.get('height', ''))}")
    out = ET.tostring(root, encoding="unicode")
    if not out.strip() or len(list(root.iter())) < 2:
        raise GenerationError("SVG_EMPTY", "nothing drawable was left after sanitizing")
    return out


# ===================================================================== prompts
_KIND_HINTS = {
    "DIAGRAM": "a clear technical diagram: labelled boxes, arrows with marker heads, left-to-right or top-down flow",
    "ICON": "a single simple icon on a 24x24 grid (viewBox 0 0 24 24), stroke-based, 2px strokes, no text",
    "LOGO": "a simple flat logo mark plus optional wordmark, at most three colours",
    "ILLUSTRATION": "a flat vector illustration with a limited palette",
    "MOCKUP": "a low-fidelity UI wireframe: grey boxes, placeholder text lines, real labels for key controls",
    "CHART": "a chart drawn with axes, ticks, labels and a legend; values exactly as given in the brief",
}


def design_prompt(kind: str, brief: str, width: int, height: int, palette: list[str] | None) -> str:
    colours = f"Use only these colours: {', '.join(palette)}." if palette else "Use a restrained, accessible palette."
    return (
        f"Create {_KIND_HINTS[kind]}.\n\nBrief:\n{brief.strip()}\n\n"
        f"Output rules:\n- Reply with ONE self-contained SVG document and nothing else.\n"
        f"- Root: <svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 {width} {height}\">.\n"
        f"- No <script>, no event handlers, no external images, fonts or links; inline styles only.\n"
        f"- {colours}\n- Text must be legible (font-size >= 11) and contrast with its background.\n"
        f"- Add a <title> describing the image for screen readers.\n")


# ===================================================================== generation
def _store(db: Session, *, data: bytes, mime: str, kind: str, project_id: str, task_id: str | None, user_id: str,
           meta: dict) -> Any:
    artifact = store_artifact(db, data=data, kind=f"DESIGN_{kind}"[:32], mime_type=mime,
                              classification="PROJECT_SHARED", actor_type="USER", actor_id=user_id,
                              project_id=project_id, task_id=task_id, source_ref=meta,
                              retention_class="PROJECT_LIFETIME")
    audit(db, "DESIGN_GENERATED", "artifact", artifact.artifact_id, actor_id=user_id, project_id=project_id,
          metadata={k: v for k, v in meta.items() if k != "brief"})
    return artifact


async def generate_design(db: Session, *, project_id: str, user_id: str, kind: str, brief: str,
                          task_id: str | None = None, width: int = 800, height: int = 600,
                          palette: list[str] | None = None, raster: bool = False, model_call=None) -> dict:
    """Generate one design asset. ``model_call(prompt) -> (text, model_key, model_call_id)`` may be injected."""
    if kind not in DESIGN_KINDS:
        raise GenerationError("UNKNOWN_KIND", f"kind must be one of {', '.join(DESIGN_KINDS)}")
    fallback_reason = None
    if raster:
        if os.getenv("OPENAI_API_KEY"):
            png, usage = raster_image(brief, width, height)
            artifact = _store(db, data=png, mime="image/png", kind=kind, project_id=project_id, task_id=task_id,
                              user_id=user_id, meta={"kind": kind, "format": "PNG", "brief": brief[:500],
                                                     "provider": "openai", "usage": usage})
            return _view(artifact, fmt="PNG", fallback_reason=None, model_key="openai-images", model_call_id=None)
        fallback_reason = "RASTER_UNAVAILABLE: OPENAI_API_KEY is not set, generated SVG instead"
    prompt = design_prompt(kind, brief, width, height, palette)
    if model_call is None:
        model_call = _gateway_call(project_id, task_id)
    text, model_key, call_id = await model_call(prompt)
    try:
        svg = sanitize_svg(extract_svg(text))
    except GenerationError:
        # One repair attempt with the reason, then give up (bounded; never loops on a model that cannot comply).
        text, model_key, call_id = await model_call(prompt + "\nYour previous reply was not a valid standalone SVG. "
                                                    "Reply with only the <svg> element.")
        svg = sanitize_svg(extract_svg(text))
    artifact = _store(db, data=svg.encode("utf-8"), mime="image/svg+xml", kind=kind, project_id=project_id,
                      task_id=task_id, user_id=user_id,
                      meta={"kind": kind, "format": "SVG", "brief": brief[:500], "model_key": model_key,
                            "model_call_id": call_id, "fallback_reason": fallback_reason})
    return _view(artifact, fmt="SVG", fallback_reason=fallback_reason, model_key=model_key, model_call_id=call_id)


def _gateway_call(project_id: str, task_id: str | None):
    from .core_llm import ModelContext, generate

    async def call(prompt: str) -> tuple[str, str, str]:
        result = await generate(ModelContext(project_id=project_id, task_id=task_id), stage="DESIGN",
                                task_class="DESIGN", prompt=prompt, call_role="DESIGNER", temperature=0.2,
                                max_output_tokens=6000, template_version="design-svg-v1",
                                validator=lambda t: "<svg" in t.lower())
        return result.text, result.model_key, result.model_call_id
    return call


def raster_image(brief: str, width: int, height: int) -> tuple[bytes, dict]:
    size = "1024x1024" if abs(width - height) < 64 else ("1536x1024" if width > height else "1024x1536")
    base = os.getenv("OPENAI_API_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    response = httpx.post(f"{base}/images/generations", timeout=180.0,
                          headers={"Authorization": f"Bearer {os.environ['OPENAI_API_KEY']}"},
                          json={"model": os.getenv("OPENAI_IMAGE_MODEL", "gpt-image-1"), "prompt": brief[:4000],
                                "size": size, "n": 1})
    response.raise_for_status()
    payload = response.json()
    data = base64.b64decode(payload["data"][0]["b64_json"])
    if not data.startswith(b"\x89PNG\r\n\x1a\n") or len(data) > MAX_PNG_BYTES:
        raise GenerationError("RASTER_INVALID", "the image provider did not return a PNG within size limits")
    return data, payload.get("usage") or {}


def _view(artifact, *, fmt: str, fallback_reason: str | None, model_key: str | None, model_call_id: str | None) -> dict:
    return {"artifact_id": artifact.artifact_id, "format": fmt, "mime_type": artifact.mime_type,
            "sha256": artifact.sha256, "byte_size": artifact.byte_size, "fallback_reason": fallback_reason,
            "model_key": model_key, "model_call_id": model_call_id}
