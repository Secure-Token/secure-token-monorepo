"""Symbol and reference index over the repository index (spec 03 retrieval, used by intake, planning and agents).

``context_service.index_repository`` stores files and chunks incrementally; for every newly indexed file it
calls :func:`record_file` to store definitions (``code_symbol``) and uses (``code_reference``). Python is parsed
with the standard ``ast`` module; other languages use line patterns. Queries are project-scoped and read-only.
"""
from __future__ import annotations

import ast
import re
from collections import defaultdict
from dataclasses import dataclass
from itertools import pairwise

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .context_models import CodeReference, CodeSymbol, ContextChunk, RepositoryIndexFile

MAX_SYMBOLS_PER_FILE = 400
MAX_REFERENCES_PER_FILE = 2000
DEFINITION_PATTERNS: dict[str, list[tuple[re.Pattern[str], str]]] = {
    "typescript": [
        (re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:abstract\s+)?class\s+([A-Za-z_$][\w$]*)"), "CLASS"),
        (re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s*\*?\s*([A-Za-z_$][\w$]*)"), "FUNCTION"),
        (re.compile(r"^\s*(?:export\s+)?(?:interface|type|enum)\s+([A-Za-z_$][\w$]*)"), "TYPE"),
        (re.compile(r"^\s*(?:export\s+)?const\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?(?:\(|function)"), "FUNCTION"),
    ],
    "go": [
        (re.compile(r"^func\s+(?:\([^)]*\)\s*)?([A-Za-z_]\w*)"), "FUNCTION"),
        (re.compile(r"^type\s+([A-Za-z_]\w*)\s+(?:struct|interface)"), "TYPE"),
    ],
    "rust": [
        (re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?fn\s+([A-Za-z_]\w*)"), "FUNCTION"),
        (re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:struct|enum|trait)\s+([A-Za-z_]\w*)"), "TYPE"),
    ],
    "java": [
        (re.compile(r"^\s*(?:public|private|protected)?\s*(?:abstract\s+|final\s+)?(?:class|interface|enum|record)\s+"
                    r"([A-Za-z_]\w*)"), "CLASS"),
        (re.compile(r"^\s*(?:public|private|protected)\s+(?:static\s+)?(?:final\s+)?[\w<>\[\], ]+\s+([a-z_]\w*)\s*\("),
         "METHOD"),
    ],
    "markdown": [(re.compile(r"^#{1,6}\s+(.+)"), "HEADING")],
}
DEFINITION_PATTERNS["javascript"] = DEFINITION_PATTERNS["typescript"]
CALL_PATTERN = re.compile(r"\b([A-Za-z_$][\w$]{2,})\s*\(")
KEYWORDS = {"if", "for", "while", "switch", "return", "catch", "function", "typeof", "await", "new", "super",
            "print", "len", "str", "int", "dict", "list", "set", "isinstance", "range", "sorted"}


@dataclass
class Extracted:
    symbols: list[dict]
    references: list[dict]


def extract_python(source: str) -> Extracted:
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return Extracted([], [])
    symbols: list[dict] = []

    def visit(node: ast.AST, prefix: str, in_class: bool) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef):
                qual = f"{prefix}{child.name}"
                symbols.append({"name": child.name, "qualname": qual, "kind": "CLASS",
                                "start": child.lineno, "end": child.end_lineno or child.lineno})
                visit(child, qual + ".", True)
            elif isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
                qual = f"{prefix}{child.name}"
                symbols.append({"name": child.name, "qualname": qual, "kind": "METHOD" if in_class else "FUNCTION",
                                "start": child.lineno, "end": child.end_lineno or child.lineno})
                visit(child, qual + ".", False)
            elif isinstance(child, ast.Assign) and not prefix:
                for target in child.targets:
                    if isinstance(target, ast.Name) and target.id.isupper():
                        symbols.append({"name": target.id, "qualname": target.id, "kind": "VARIABLE",
                                        "start": child.lineno, "end": child.end_lineno or child.lineno})

    visit(tree, "", False)
    references: list[dict] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            target = node.func
            name = target.attr if isinstance(target, ast.Attribute) else getattr(target, "id", None)
            if name and name not in KEYWORDS:
                references.append({"name": name, "kind": "CALL", "line": node.lineno})
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                references.append({"name": alias.name, "kind": "IMPORT", "line": node.lineno})
        elif isinstance(node, ast.Import):
            for alias in node.names:
                references.append({"name": alias.name.rsplit(".", 1)[-1], "kind": "IMPORT", "line": node.lineno})
    return Extracted(symbols, references)


def extract_by_pattern(source: str, language: str) -> Extracted:
    patterns = DEFINITION_PATTERNS.get(language, [])
    symbols: list[dict] = []
    references: list[dict] = []
    lines = source.splitlines()
    for number, line in enumerate(lines, 1):
        for pattern, kind in patterns:
            match = pattern.match(line)
            if match:
                name = match.group(1).strip()[:255]
                symbols.append({"name": name, "qualname": name, "kind": kind, "start": number, "end": number})
                break
        if language != "markdown":
            for call in CALL_PATTERN.findall(line):
                if call not in KEYWORDS:
                    references.append({"name": call, "kind": "CALL", "line": number})
    # a definition ends where the next one starts (good enough for locating edits)
    for current, following in pairwise(symbols):
        current["end"] = max(current["start"], following["start"] - 1)
    if symbols:
        symbols[-1]["end"] = len(lines)
    return Extracted(symbols, references)


def extract(source: str, language: str | None) -> Extracted:
    if language == "python":
        return extract_python(source)
    return extract_by_pattern(source, language or "")


def record_file(db: Session, record: RepositoryIndexFile, source: str) -> None:
    found = extract(source, record.language)
    db.add_all(CodeSymbol(project_id=record.project_id, index_file_id=record.index_file_id,
                          path=record.normalized_path, name=s["name"][:255], qualname=s["qualname"][:512],
                          kind=s["kind"], start_line=s["start"], end_line=s["end"])
               for s in found.symbols[:MAX_SYMBOLS_PER_FILE])
    seen: set[tuple[str, str, int]] = set()
    refs = []
    for ref in found.references:
        key = (ref["name"], ref["kind"], ref["line"])
        if key not in seen:
            seen.add(key)
            refs.append(ref)
    db.add_all(CodeReference(project_id=record.project_id, index_file_id=record.index_file_id,
                             path=record.normalized_path, name=r["name"][:255], kind=r["kind"], line=r["line"])
               for r in refs[:MAX_REFERENCES_PER_FILE])


# ----------------------------------------------------------------------------------------------- queries
def _live_files():
    return select(RepositoryIndexFile.index_file_id).where(RepositoryIndexFile.superseded_at.is_(None))


def find_symbol(db: Session, project_id: str, name: str, limit: int = 20) -> list[dict]:
    rows = db.scalars(select(CodeSymbol).where(
        CodeSymbol.project_id == project_id, CodeSymbol.index_file_id.in_(_live_files()),
        (CodeSymbol.name == name) | (CodeSymbol.qualname == name)).limit(limit)).all()
    return [{"path": r.path, "qualname": r.qualname, "kind": r.kind, "start_line": r.start_line,
             "end_line": r.end_line} for r in rows]


def find_references(db: Session, project_id: str, name: str, limit: int = 50) -> list[dict]:
    rows = db.scalars(select(CodeReference).where(
        CodeReference.project_id == project_id, CodeReference.index_file_id.in_(_live_files()),
        CodeReference.name == name.rsplit(".", 1)[-1]).order_by(CodeReference.path, CodeReference.line)
        .limit(limit)).all()
    return [{"path": r.path, "line": r.line, "kind": r.kind} for r in rows]


def search_chunks(db: Session, project_id: str, query: str, limit: int = 10) -> list[dict]:
    terms = [t for t in re.findall(r"[A-Za-z_][A-Za-z0-9_]{2,}", query)][:12]
    if not terms:
        return []
    ts_query = func.to_tsquery("simple", " | ".join(terms))
    rank = func.ts_rank(ContextChunk.search_vector, ts_query)
    rows = db.execute(select(ContextChunk, RepositoryIndexFile.normalized_path, rank.label("rank"))
                      .join(RepositoryIndexFile, RepositoryIndexFile.index_file_id == ContextChunk.index_file_id)
                      .where(ContextChunk.project_id == project_id, RepositoryIndexFile.superseded_at.is_(None),
                             ContextChunk.search_vector.op("@@")(ts_query))
                      .order_by(rank.desc()).limit(limit)).all()
    return [{"path": path, "symbol": chunk.symbol_path, "start_line": chunk.start_line, "end_line": chunk.end_line,
             "score": round(float(score), 4), "excerpt": chunk.search_text[:600]} for chunk, path, score in rows]


IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]{2,}")
TRACE_FILE = re.compile(r"""(?:File\s+["']|\bat\s+|\()?([\w./\\-]+\.(?:py|tsx?|jsx?|go|rs|java))["']?(?:,\s*line\s+|:)(\d+)""")


def locate(db: Session, project_id: str, text: str, limit: int = 6) -> list[dict]:
    """Rank files for a request: stack-trace paths and named symbols first, then full-text chunk matches.

    Each hit says why it was chosen (``evidence``), so specs can show it to the user."""
    scores: dict[str, float] = defaultdict(float)
    evidence: dict[str, list[str]] = defaultdict(list)
    symbols_by_path: dict[str, list[str]] = defaultdict(list)
    live_paths = set(db.scalars(select(RepositoryIndexFile.normalized_path).where(
        RepositoryIndexFile.project_id == project_id, RepositoryIndexFile.superseded_at.is_(None),
        RepositoryIndexFile.status == "INDEXED")).all())
    for raw_path, line in TRACE_FILE.findall(text):
        candidate = raw_path.replace("\\", "/").lstrip("./")
        match = next((p for p in live_paths if p == candidate or p.endswith("/" + candidate)
                      or candidate.endswith("/" + p)), None)
        if match:
            scores[match] += 10
            evidence[match].append(f"named in the request (line {line})")
    names = {w for w in IDENTIFIER.findall(text) if "_" in w or re.search(r"[a-z][A-Z]", w) or w[0].isupper()}
    for name in sorted(names)[:30]:
        for hit in find_symbol(db, project_id, name, limit=5):
            scores[hit["path"]] += 6
            evidence[hit["path"]].append(f"defines {hit['qualname']}")
            symbols_by_path[hit["path"]].append(f"{hit['qualname']} (lines {hit['start_line']}-{hit['end_line']})")
    for hit in search_chunks(db, project_id, text, limit=12):
        scores[hit["path"]] += 1 + hit["score"] * 10
        if hit["symbol"] and len(symbols_by_path[hit["path"]]) < 5:
            symbols_by_path[hit["path"]].append(f"{hit['symbol']} (lines {hit['start_line']}-{hit['end_line']})")
        if len(evidence[hit["path"]]) < 3:
            evidence[hit["path"]].append("matches the request text")
    ranked = sorted(scores.items(), key=lambda item: (-item[1], item[0]))[:limit]
    return [{"path": path, "score": round(score, 2), "evidence": list(dict.fromkeys(evidence[path]))[:4],
             "symbols": list(dict.fromkeys(symbols_by_path[path]))[:5]} for path, score in ranked]


def impact(db: Session, project_id: str, paths: list[str], limit: int = 20) -> list[dict]:
    """Files that use symbols defined in ``paths`` (callers/importers): the blast radius of a change."""
    names = db.scalars(select(CodeSymbol.name).where(
        CodeSymbol.project_id == project_id, CodeSymbol.path.in_(paths), CodeSymbol.kind != "HEADING",
        CodeSymbol.index_file_id.in_(_live_files())).distinct()).all()
    if not names:
        return []
    rows = db.execute(select(CodeReference.path, func.count(), func.array_agg(func.distinct(CodeReference.name)))
                      .where(CodeReference.project_id == project_id, CodeReference.name.in_(names),
                             CodeReference.path.not_in(paths), CodeReference.index_file_id.in_(_live_files()))
                      .group_by(CodeReference.path).order_by(func.count().desc()).limit(limit)).all()
    return [{"path": path, "uses": int(count), "names": sorted(used)[:8]} for path, count, used in rows]


def summary(db: Session, project_id: str) -> dict:
    files = db.scalar(select(func.count()).select_from(RepositoryIndexFile).where(
        RepositoryIndexFile.project_id == project_id, RepositoryIndexFile.superseded_at.is_(None),
        RepositoryIndexFile.status == "INDEXED")) or 0
    symbols = db.scalar(select(func.count()).select_from(CodeSymbol).where(
        CodeSymbol.project_id == project_id, CodeSymbol.index_file_id.in_(_live_files()))) or 0
    return {"files": int(files), "symbols": int(symbols)}
