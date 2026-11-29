"""Автореестр документации из каталога docs/**.

Новые HTML/PDF-файлы появляются в каталоге без правки кода: заголовок берётся
из <title> и первого <h1>, категория — из имени подпапки.
"""

from __future__ import annotations

import html
import re
from pathlib import Path
from typing import Optional

from .config import PROJECT_ROOT

DOCS_DIR = PROJECT_ROOT / "docs"

CATEGORY_LABELS = {
    "ofz": "ОФЗ",
    "about_crypto": "Крипта",
    "crypto": "Крипта",
    "plans": "Планы",
    "other": "Разное",
}

_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_H1_RE = re.compile(r"<h1[^>]*>(.*?)</h1>", re.IGNORECASE | re.DOTALL)
_TAG_RE = re.compile(r"<[^>]+>")


def _clean(raw: str) -> str:
    """Убирает HTML-теги и схлопывает пробелы."""
    text = html.unescape(_TAG_RE.sub(" ", raw))
    return " ".join(text.split())


def _meta(path: Path) -> dict:
    source = path.read_text(encoding="utf-8", errors="replace")
    m_title = _TITLE_RE.search(source)
    m_h1 = _H1_RE.search(source)
    title = _clean(m_title.group(1)) if m_title else path.stem
    h1 = _clean(m_h1.group(1)) if m_h1 else ""
    category_id = path.relative_to(DOCS_DIR).parts[0]
    if category_id == path.name:  # файл лежит в корне docs/
        category_id = "other"
    pdf = path.with_suffix(".pdf")
    return {
        "path": path.relative_to(DOCS_DIR).as_posix(),
        "title": h1 or title,
        "subtitle": title if h1 and h1 != title else "",
        "category_id": category_id,
        "category": CATEGORY_LABELS.get(category_id, category_id.replace("_", " ").title()),
        "has_pdf": pdf.is_file(),
        "pdf_path": pdf.relative_to(DOCS_DIR).as_posix() if pdf.is_file() else "",
    }


def list_docs() -> list[dict]:
    """Возвращает отсортированный список документов."""
    if not DOCS_DIR.is_dir():
        return []
    items = [_meta(p) for p in DOCS_DIR.rglob("*.html") if not p.name.startswith(".")]
    return sorted(items, key=lambda d: (d["category"], d["title"].lower()))


def doc_info(path: Path) -> dict:
    """Метаданные одного уже проверенного resolve_path() файла."""
    return _meta(path)


def categories(docs: list[dict]) -> list[dict]:
    """Категории с количеством документов, в порядке появления."""
    out: dict[str, dict] = {}
    for d in docs:
        cat = out.setdefault(d["category_id"], {
            "id": d["category_id"], "name": d["category"], "count": 0,
        })
        cat["count"] += 1
    return sorted(out.values(), key=lambda c: c["name"])


def resolve_path(rel: Optional[str], suffix: str = ".html") -> Optional[Path]:
    """Безопасный путь к файлу внутри docs/ (защита от path traversal)."""
    if not rel:
        return None
    path = (DOCS_DIR / rel).resolve()
    if DOCS_DIR.resolve() not in path.parents and path != DOCS_DIR.resolve():
        return None
    if not path.is_file() or path.suffix.lower() != suffix:
        return None
    return path
