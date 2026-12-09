from __future__ import annotations

import re
from pathlib import Path

_COLUMN_RE = re.compile(r"^[A-Z]+$")
_CELL_RE = re.compile(r"^([A-Z]+)([1-9][0-9]*)$")
_ROW_RE = re.compile(r"^[1-9][0-9]*$")


def col_to_index(col_str: str) -> int:
    """Convert an Excel column label, e.g. A or AA, to a zero based index."""
    value = (col_str or "").strip().upper()
    if not _COLUMN_RE.fullmatch(value):
        raise ValueError(f"Colonna Excel non valida: {col_str!r}. Usa solo lettere, es. A, B, AA.")

    index = 0
    for char in value:
        index = index * 26 + (ord(char) - ord("A") + 1)
    return index - 1


def index_to_col(index_0_based: int) -> str:
    """Convert a zero based index to an Excel column label."""
    if index_0_based < 0:
        raise ValueError("Indice colonna negativo.")

    index = index_0_based
    result = ""
    while True:
        index, remainder = divmod(index, 26)
        result = chr(65 + remainder) + result
        if index == 0:
            break
        index -= 1
    return result


def cell_to_indices(cell_str: str) -> tuple[int, int]:
    """Convert an Excel start reference to indexes.

    Accepts the historical cell format (B14) and also a plain row number
    (14). If only the row is provided, the returned column index is -1.
    """
    value = (cell_str or "").strip().upper()
    if _ROW_RE.fullmatch(value):
        return int(value) - 1, -1

    match = _CELL_RE.fullmatch(value)
    if not match:
        raise ValueError(f"Cella/riga di partenza non valida: {cell_str!r}. Usa un formato tipo B14 oppure una riga tipo 14.")

    col_s, row_s = match.groups()
    row_idx = int(row_s) - 1
    col_idx = col_to_index(col_s)
    return row_idx, col_idx


_KNOWN_EXTENSIONS = {".xlsx", ".xlsm", ".xls", ".csv", ".txt", ".docx", ".json", ".pdf"}
_ILLEGAL_XML_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_FORMULA_PREFIXES = ("=", "+", "-", "@")


class IntentionalFormula(str):
    """Marcatore per formule generate intenzionalmente dall'applicazione (non dati importati)."""


def force_extension(path: str, extension: str) -> str:
    """Return path with the requested extension. Extension must include the dot."""
    if not extension.startswith("."):
        raise ValueError("L'estensione deve iniziare con un punto.")
    p = Path(path)
    suffix = p.suffix.lower()
    if suffix == extension.lower():
        return str(p)
    if suffix in _KNOWN_EXTENSIONS:
        return str(p.with_suffix(extension))
    return f"{path}{extension}"


def sanitize_spreadsheet_value(value: object, *, allow_formula: bool = False) -> object:
    """Neutralizza stringhe potenzialmente interpretabili come formule in Excel/CSV.

    Preserva i valori numerici legittimi (`int`, `float`, `bool`) e le formule
    generate intenzionalmente (`IntentionalFormula` o `allow_formula=True`).
    """
    if isinstance(value, IntentionalFormula):
        return _ILLEGAL_XML_CHARS_RE.sub("", str(value))
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if not isinstance(value, str):
        return value

    cleaned = _ILLEGAL_XML_CHARS_RE.sub("", value)
    if not cleaned:
        return cleaned

    stripped = cleaned.lstrip(" \t\r\n")
    if allow_formula and stripped.startswith("="):
        return cleaned

    if cleaned[0] in ("\t", "\r", "\n") or stripped.startswith(_FORMULA_PREFIXES):
        return f"'{cleaned}"
    return cleaned


def sanitize_spreadsheet_rows(rows: list[dict[str, object]]) -> list[dict[str, object]]:
    """Applica la sanitizzazione XML e anti formula-injection a una lista di righe dizionario."""
    return [{k: sanitize_spreadsheet_value(v) for k, v in row.items()} for row in rows]

