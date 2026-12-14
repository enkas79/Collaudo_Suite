from __future__ import annotations

import hashlib
import math
import os
import re
from collections import Counter
from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd

from .excel_utils import index_to_col
from .models import AnalysisParams, RowRecord
from .text_utils import TextNormalizer

LogFn = Callable[[str], None]
ProgressFn = Callable[[int], None]
StatusFn = Callable[[str], None]
StopFn = Callable[[], bool]


_COPY_MARKER_RE = re.compile(
    r"(?:^copia\s+di\s+|\s*[-_]\s*copia(?:\s*\(\d+\))?|\s*\(\d+\)$|\bcopy\b)",
    re.IGNORECASE,
)
_REV_MARKER_RE = re.compile(r"(?:^|[\s._-])(?:rev(?:isione)?|r|v)[._\s-]*(\d{1,3})\b", re.IGNORECASE)
_ISO_DATE_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:\d{4}[-_]\d{2}[-_]\d{2}|\d{2}[-_]\d{2}[-_]\d{4}|\d{8})(?![A-Za-z0-9])"
)
_ORDER_LABEL_RE = re.compile(
    r"^\s*(?:n[°.\s]*\s*)?(?:commessa|odv|ordine(?:\s+di\s+vendita)?|matricola|job|comm\.?)\s*[:#=-]?\s*(.*)$",
    re.IGNORECASE,
)
_CONFIG_LABEL_RE = re.compile(
    r"^\s*(?:modello(?:\s+macchina)?|configurazione(?:\s+macchina)?|macchina|linea|tipo\s+macchina)\s*[:#=-]?\s*(.*)$",
    re.IGNORECASE,
)
_ORDER_INLINE_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:CM|COM|COMM|ODV|ORD|JOB|MAT)[-_ ]?(\d{3,}[A-Z0-9/-]*)(?![A-Za-z0-9])",
    re.IGNORECASE,
)
_ORDER_YEAR_CODE_RE = re.compile(r"(?<![A-Za-z0-9])(20\d{2}[-_/]\d{3,6})(?![A-Za-z0-9])")
_ORDER_DIGITS_RE = re.compile(r"(?<!\d)(\d{5,7})(?!\d)")
_MACHINE_MODEL_RE = re.compile(
    r"(?<![A-Za-z0-9])(HAWX(?:\s+E\d+)?|RAPIDA|GENYA|IGENYA|TRINITY|SMARTPRESS|CONTOURBRETON|FORTEZZA|MAXIMA|MATRIX|"
    r"[345]\s*ASSI|BIMANDRINO|DOPPIA\s+TESTA|MONOTESTA)(?![A-Za-z0-9])",
    re.IGNORECASE,
)


def _compute_file_sha256(filepath: str) -> str:
    h = hashlib.sha256()
    with open(filepath, "rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _clean_order_token(raw: str) -> str:
    val = " ".join(str(raw or "").strip().split())
    val = re.sub(r"^[:#=\s-]+", "", val)
    if not val or val.casefold() in {"n/d", "nd", "-", "na", "none", "null"}:
        return ""
    # Evita di scambiare una data per una commessa
    if _ISO_DATE_TOKEN_RE.fullmatch(val):
        return ""
    if re.fullmatch(r"\d{1,2}[/.\-]\d{1,2}[/.\-]\d{2,4}", val):
        return ""
    # Pulisce eventuali suffissi di revisione/estensione attaccati al token
    val = _REV_MARKER_RE.sub("", val).strip(" _-")
    if len(val) < 3 or len(val) > 40:
        return ""
    if not any(ch.isdigit() for ch in val) and not re.search(r"[A-Z]{2,}", val, re.IGNORECASE):
        return ""
    return val.upper()


def _parse_filename_order_metadata(filepath: str) -> dict[str, object]:
    p = Path(filepath)
    stem = p.stem
    is_copy = bool(_COPY_MARKER_RE.search(stem))
    rev_match = _REV_MARKER_RE.search(stem)
    revision = f"Rev{int(rev_match.group(1))}" if rev_match else ""

    cleaned = _COPY_MARKER_RE.sub(" ", stem)
    cleaned = _REV_MARKER_RE.sub(" ", cleaned)
    cleaned = _ISO_DATE_TOKEN_RE.sub(" ", cleaned)
    base_doc_key = " ".join(re.split(r"[\s_-]+", cleaned.casefold())).strip() or stem.casefold()

    order_id = ""
    m_pref = _ORDER_INLINE_RE.search(cleaned)
    if m_pref:
        prefix = m_pref.group(0).split(m_pref.group(1))[0].strip(" -_").upper()
        code = m_pref.group(1).upper()
        order_id = f"{prefix}-{code}" if prefix and not code.startswith(prefix) else code
    elif m_yr := _ORDER_YEAR_CODE_RE.search(cleaned):
        order_id = m_yr.group(1).upper().replace("_", "/")
    elif m_dig := _ORDER_DIGITS_RE.search(cleaned):
        order_id = m_dig.group(1)

    config_tokens = [m.group(1).upper() for m in _MACHINE_MODEL_RE.finditer(cleaned)]
    machine_config = " ".join(dict.fromkeys(config_tokens))

    return {
        "is_copy": is_copy,
        "revision": revision,
        "base_doc_key": base_doc_key,
        "filename_order_id": _clean_order_token(order_id),
        "filename_machine_config": machine_config,
    }


def _extract_sheet_header_metadata(
    xls: pd.ExcelFile,
    sheet_name: str,
    header_rows: int,
) -> tuple[str, str]:
    """Estrae commessa e configurazione macchina dalle righe di intestazione sopra la tabella dati."""
    limit_rows = max(1, min(int(header_rows), 25))
    try:
        hdr_df = pd.read_excel(
            xls,
            sheet_name=sheet_name,
            header=None,
            nrows=limit_rows,
            usecols=lambda c: c < 16,
        )
    except Exception:
        return "", ""

    order_id = ""
    machine_config = ""
    for row_vals in hdr_df.itertuples(index=False, name=None):
        cells = ["" if pd.isna(v) else " ".join(str(v).strip().split()) for v in row_vals]
        for col_idx, cell_text in enumerate(cells):
            if not cell_text:
                continue
            if not order_id:
                m_ord = _ORDER_LABEL_RE.match(cell_text)
                if m_ord:
                    candidate = _clean_order_token(m_ord.group(1))
                    if not candidate:
                        for nxt in cells[col_idx + 1 : col_idx + 4]:
                            candidate = _clean_order_token(nxt)
                            if candidate:
                                break
                    if candidate:
                        order_id = candidate
                elif (m_inline := _ORDER_INLINE_RE.search(cell_text)) and len(cell_text) <= 45:
                    order_id = _clean_order_token(m_inline.group(0))

            if not machine_config:
                m_cfg = _CONFIG_LABEL_RE.match(cell_text)
                if m_cfg:
                    cfg_val = m_cfg.group(1).strip()
                    if not cfg_val:
                        for nxt in cells[col_idx + 1 : col_idx + 3]:
                            if nxt:
                                cfg_val = nxt
                                break
                    if cfg_val and cfg_val.casefold() not in {"n/d", "nd", "-"}:
                        machine_config = cfg_val[:80]
                elif _MACHINE_MODEL_RE.search(cell_text) and len(cell_text) <= 60:
                    machine_config = " ".join(
                        dict.fromkeys(m.group(1).upper() for m in _MACHINE_MODEL_RE.finditer(cell_text))
                    )
        if order_id and machine_config:
            break
    return order_id, machine_config


def _period_bounds(months_back: int) -> tuple[date, date] | tuple[None, None]:
    """Return the inclusive calendar-month period ending today.

    For example, on 2 October, six months means 1 May through 2 October.
    ``0`` means no time constraint: returns ``(None, None)``.
    """
    if months_back == 0:
        return None, None
    if months_back not in {1, 3, 6, 12}:
        raise ValueError("Il periodo deve essere di 1, 3, 6, 12 mesi oppure 0 (nessun limite).")
    end = date.today()
    month_index = end.year * 12 + end.month - 1 - (months_back - 1)
    start_year, start_month_zero = divmod(month_index, 12)
    start_month = start_month_zero + 1
    start = date(start_year, start_month, 1)
    return start, end


_ISO_DATE_RE = re.compile(
    r"^(\d{4})[-/](\d{1,2})[-/](\d{1,2})(?:[T\s]\d{1,2}:\d{2}(?::\d{2})?(?:[.,]\d+)?)?$"
)
_IT_DATE_RE = re.compile(
    r"^(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{2,4})(?:\s+\d{1,2}:\d{2}(?::\d{2})?)?$"
)


def _valid_calendar_date(year: int, month: int, day: int) -> str | None:
    if not (1970 <= year <= 2100):
        return None
    try:
        return date(year, month, day).isoformat()
    except ValueError:
        return None


def _parse_cell_date_iso(date_value: object) -> str | None:
    """Converte un valore cella (data, seriale Excel o testo IT/ISO) in formato ISO YYYY-MM-DD."""
    if isinstance(date_value, pd.Timestamp):
        if pd.isna(date_value):
            return None
        return _valid_calendar_date(int(date_value.year), int(date_value.month), int(date_value.day))
    if isinstance(date_value, datetime):
        return _valid_calendar_date(date_value.year, date_value.month, date_value.day)
    if isinstance(date_value, date):
        return _valid_calendar_date(date_value.year, date_value.month, date_value.day)
    if isinstance(date_value, (int, float)) and not isinstance(date_value, bool):
        serial = float(date_value)
        if math.isfinite(serial) and 1.0 <= serial <= 100000.0:
            dt = datetime(1899, 12, 30) + timedelta(days=serial)
            return _valid_calendar_date(dt.year, dt.month, dt.day)
        return None

    text_date = " ".join(str(date_value).strip().split())
    if not text_date or re.fullmatch(r"[+-]?\d+(?:[.,]\d+)?", text_date):
        return None

    m_iso = _ISO_DATE_RE.fullmatch(text_date)
    if m_iso:
        y, m, d = (int(g) for g in m_iso.groups())
        return _valid_calendar_date(y, m, d)

    m_it = _IT_DATE_RE.fullmatch(text_date)
    if m_it:
        d, m, y = (int(g) for g in m_it.groups())
        if len(m_it.group(3)) == 2:
            y = 2000 + y if y <= 79 else 1900 + y
        return _valid_calendar_date(y, m, d)

    # Supporto date con mese testuale (es. 10 lug 2026 / 10-Jul-2026) senza accettare numeri nudi
    if not any(ch.isalpha() for ch in text_date):
        return None
    parsed = pd.to_datetime(text_date, errors="coerce", dayfirst=True)
    if pd.notna(parsed):
        return _valid_calendar_date(int(parsed.year), int(parsed.month), int(parsed.day))
    return None


class ExcelDataLoader:
    def __init__(
        self,
        params: AnalysisParams,
        normalizer: TextNormalizer,
        target_col_idx: int,
        date_col_idx: int,
        start_row_idx: int,
        log: LogFn,
        progress: ProgressFn,
        status: StatusFn,
        stop_requested: StopFn,
        owner_col_idx: int = -1,
        owner_min_row: int = 13,
    ):
        self.params = params
        self.normalizer = normalizer
        self.target_col_idx = target_col_idx
        self.date_col_idx = date_col_idx
        self.owner_col_idx = owner_col_idx
        self.owner_min_row = max(1, int(owner_min_row))
        self.start_row_idx = start_row_idx
        self.log = log
        self.progress = progress
        self.status = status
        self.stop_requested = stop_requested
        self.warnings: list[str] = []
        self.unverified_date_records: list[dict[str, object]] = []
        self.excluded_records: list[dict[str, object]] = []
        self.exclusion_counts: dict[str, int] = {}
        self.file_audit: list[dict[str, object]] = []
        self.file_stats: dict[str, object] = {}

    def _warn(self, message: str) -> None:
        self.warnings.append(message)
        self.log("AVVISO: " + message + "\n")

    @staticmethod
    def _build_trace_row(
        *,
        file_path: str,
        file_name: str,
        sheet: str,
        excel_row: int,
        cell: str,
        original_text: str,
        raw_date: str,
        date_iso: str | None,
        owner: str,
        reason: str,
        included_in_analysis: bool,
        order_id: str = "",
        machine_config: str = "",
    ) -> dict[str, object]:
        return {
            "FILE": file_name,
            "PERCORSO_FILE": file_path,
            "COMMESSA": order_id or "Non identificabile",
            "CONFIGURAZIONE_MACCHINA": machine_config or "N/D",
            "FOGLIO": sheet,
            "RIGA": excel_row,
            "CELLA": cell,
            "TESTO_ORIGINALE": original_text,
            "DATA_GREZZA": raw_date or "N/D",
            "DATA_ISOLATA": date_iso or "N/D",
            "RESPONSABILE": owner or "N/D",
            "MOTIVO": reason,
            "MOTIVO_ESCLUSIONE": reason if not included_in_analysis else "",
            "INCLUSA_IN_ANALISI": "Si" if included_in_analysis else "No",
        }

    def collect_records(self) -> tuple[list[RowRecord], list[str]]:
        records: list[RowRecord] = []
        self.unverified_date_records = []
        self.excluded_records = []
        self.file_audit = []
        counts: Counter[str] = Counter()

        period_start, period_end = _period_bounds(self.params.period_months)
        period_active = period_start is not None and period_end is not None
        today_iso = date.today().isoformat()
        period_start_iso = period_start.isoformat() if period_start is not None else None
        period_end_iso = period_end.isoformat() if period_end is not None else None

        estimated_units = max(len(self.params.files), 1)
        processed_files = 0
        seen_resolved_paths: dict[str, str] = {}
        seen_hashes: dict[str, str] = {}
        seen_orders_revisions: dict[str, list[tuple[str, str]]] = {}
        seen_orders_configs: dict[str, set[str]] = {}
        seen_base_docs: dict[str, list[str]] = {}

        files_imported = len(self.params.files)
        files_analyzed = 0
        files_discarded = 0

        for filepath in self.params.files:
            if self.stop_requested():
                break

            file_name = os.path.basename(filepath)
            fn_meta = _parse_filename_order_metadata(filepath)
            fn_order_id = str(fn_meta["filename_order_id"] or "")
            fn_config = str(fn_meta["filename_machine_config"] or "")
            revision = str(fn_meta["revision"] or "")
            is_copy = bool(fn_meta["is_copy"])
            base_doc_key = str(fn_meta["base_doc_key"] or "")

            if not os.path.exists(filepath):
                self._warn(f"File non trovato: {filepath}")
                counts["file_or_sheet_error"] += 1
                files_discarded += 1
                self.file_audit.append(
                    {
                        "FILE": file_name,
                        "PERCORSO_FILE": filepath,
                        "STATO": "Scartato (File non trovato)",
                        "COMMESSA": fn_order_id or "Non identificabile",
                        "COMMESSA_IDENTIFICATA": "Si" if fn_order_id else "No",
                        "CONFIGURAZIONE_MACCHINA": fn_config or "N/D",
                        "REVISIONE": revision or "Base",
                        "COPIA_RILEVATA": "Si" if is_copy else "No",
                        "ANOMALIE_INCLUSE": 0,
                        "ANOMALIE_ESCLUSE": 0,
                        "SHA256_BREVE": "",
                        "NOTE": "File non trovato su disco",
                    }
                )
                self.excluded_records.append(
                    self._build_trace_row(
                        file_path=filepath,
                        file_name=file_name,
                        sheet="-",
                        excel_row=0,
                        cell="-",
                        original_text="",
                        raw_date="",
                        date_iso=None,
                        owner="",
                        reason="File non trovato",
                        included_in_analysis=False,
                        order_id=fn_order_id,
                        machine_config=fn_config,
                    )
                )
                processed_files += 1
                self.progress(int(processed_files / estimated_units * 35))
                continue

            resolved_path = os.path.realpath(filepath)
            try:
                file_sha256 = _compute_file_sha256(filepath)
            except OSError:
                file_sha256 = ""

            duplicate_of = seen_resolved_paths.get(resolved_path)
            if not duplicate_of and file_sha256:
                duplicate_of = seen_hashes.get(file_sha256)
            if duplicate_of:
                dup_reason = f"Duplicato esatto di {duplicate_of}"
                self._warn(f"File duplicato scartato ({file_name}): {dup_reason}.")
                counts["file_or_sheet_error"] += 1
                counts["duplicate_file"] += 1
                files_discarded += 1
                self.file_audit.append(
                    {
                        "FILE": file_name,
                        "PERCORSO_FILE": filepath,
                        "STATO": "Scartato (Duplicato esatto)",
                        "COMMESSA": fn_order_id or "Non identificabile",
                        "COMMESSA_IDENTIFICATA": "Si" if fn_order_id else "No",
                        "CONFIGURAZIONE_MACCHINA": fn_config or "N/D",
                        "REVISIONE": revision or "Base",
                        "COPIA_RILEVATA": "Si",
                        "ANOMALIE_INCLUSE": 0,
                        "ANOMALIE_ESCLUSE": 0,
                        "SHA256_BREVE": file_sha256[:12],
                        "NOTE": dup_reason,
                    }
                )
                self.excluded_records.append(
                    self._build_trace_row(
                        file_path=filepath,
                        file_name=file_name,
                        sheet="-",
                        excel_row=0,
                        cell="-",
                        original_text="",
                        raw_date="",
                        date_iso=None,
                        owner="",
                        reason=dup_reason,
                        included_in_analysis=False,
                        order_id=fn_order_id,
                        machine_config=fn_config,
                    )
                )
                processed_files += 1
                self.progress(int(processed_files / estimated_units * 35))
                continue

            seen_resolved_paths[resolved_path] = file_name
            if file_sha256:
                seen_hashes[file_sha256] = file_name

            self.status(f"Apertura {file_name}...")
            try:
                xls_ctx = pd.ExcelFile(filepath)
            except Exception as exc:
                self._warn(f"Impossibile aprire {file_name}: {exc}")
                counts["file_or_sheet_error"] += 1
                files_discarded += 1
                self.file_audit.append(
                    {
                        "FILE": file_name,
                        "PERCORSO_FILE": filepath,
                        "STATO": "Scartato (Errore apertura)",
                        "COMMESSA": fn_order_id or "Non identificabile",
                        "COMMESSA_IDENTIFICATA": "Si" if fn_order_id else "No",
                        "CONFIGURAZIONE_MACCHINA": fn_config or "N/D",
                        "REVISIONE": revision or "Base",
                        "COPIA_RILEVATA": "Si" if is_copy else "No",
                        "ANOMALIE_INCLUSE": 0,
                        "ANOMALIE_ESCLUSE": 0,
                        "SHA256_BREVE": file_sha256[:12],
                        "NOTE": f"Errore apertura file: {exc}",
                    }
                )
                self.excluded_records.append(
                    self._build_trace_row(
                        file_path=filepath,
                        file_name=file_name,
                        sheet="-",
                        excel_row=0,
                        cell="-",
                        original_text="",
                        raw_date="",
                        date_iso=None,
                        owner="",
                        reason=f"Errore apertura file: {exc}",
                        included_in_analysis=False,
                        order_id=fn_order_id,
                        machine_config=fn_config,
                    )
                )
                processed_files += 1
                self.progress(int(processed_files / estimated_units * 35))
                continue

            with xls_ctx as xls:
                if self.params.analyze_all_sheets:
                    sheet_names = list(xls.sheet_names)
                else:
                    sheet = self.params.sheet_name.strip() or "Punti Aperti"
                    if sheet not in xls.sheet_names:
                        self._warn(
                            f"Foglio '{sheet}' non trovato in {file_name}. Fogli disponibili: {', '.join(xls.sheet_names)}"
                        )
                        counts["file_or_sheet_error"] += 1
                        files_discarded += 1
                        self.file_audit.append(
                            {
                                "FILE": file_name,
                                "PERCORSO_FILE": filepath,
                                "STATO": "Scartato (Foglio mancante)",
                                "COMMESSA": fn_order_id or "Non identificabile",
                                "COMMESSA_IDENTIFICATA": "Si" if fn_order_id else "No",
                                "CONFIGURAZIONE_MACCHINA": fn_config or "N/D",
                                "REVISIONE": revision or "Base",
                                "COPIA_RILEVATA": "Si" if is_copy else "No",
                                "ANOMALIE_INCLUSE": 0,
                                "ANOMALIE_ESCLUSE": 0,
                                "SHA256_BREVE": file_sha256[:12],
                                "NOTE": f"Foglio '{sheet}' non trovato",
                            }
                        )
                        self.excluded_records.append(
                            self._build_trace_row(
                                file_path=filepath,
                                file_name=file_name,
                                sheet=sheet,
                                excel_row=0,
                                cell="-",
                                original_text="",
                                raw_date="",
                                date_iso=None,
                                owner="",
                                reason=f"Foglio '{sheet}' non trovato",
                                included_in_analysis=False,
                                order_id=fn_order_id,
                                machine_config=fn_config,
                            )
                        )
                        processed_files += 1
                        self.progress(int(processed_files / estimated_units * 35))
                        continue
                    sheet_names = [sheet]

                header_order = ""
                header_config = ""
                for s_name in sheet_names:
                    h_ord, h_cfg = _extract_sheet_header_metadata(xls, str(s_name), self.start_row_idx)
                    if h_ord and not header_order:
                        header_order = h_ord
                    if h_cfg and not header_config:
                        header_config = h_cfg
                    if header_order and header_config:
                        break

                order_id = header_order or fn_order_id
                order_identified = bool(order_id)
                machine_config = header_config or fn_config

                file_notes: list[str] = []
                if is_copy:
                    msg = f"Il file '{file_name}' presenta marcatori di copia: verificare eventuale duplicazione logica."
                    self._warn(msg)
                    file_notes.append("Possibile copia")
                if base_doc_key:
                    prev_docs = seen_base_docs.setdefault(base_doc_key, [])
                    if prev_docs:
                        msg = (
                            f"Possibile copia/revisione dello stesso giornale macchina: '{file_name}' "
                            f"(precedente: '{prev_docs[0]}')."
                        )
                        self._warn(msg)
                        file_notes.append(f"Variante di {prev_docs[0]}")
                    prev_docs.append(file_name)

                if order_identified:
                    revs = seen_orders_revisions.setdefault(order_id, [])
                    if revs:
                        prev_desc = ", ".join(f"{fn} ({rv})" for fn, rv in revs)
                        self._warn(
                            f"Piu file associati alla commessa {order_id}: '{file_name}' ({revision or 'Base'}) "
                            f"dopo [{prev_desc}]. Verificare che non siano copie o revisioni duplicate."
                        )
                        file_notes.append(f"Piu file su commessa {order_id}")
                    revs.append((file_name, revision or "Base"))

                    if machine_config:
                        cfgs = seen_orders_configs.setdefault(order_id, set())
                        if cfgs and machine_config not in cfgs:
                            self._warn(
                                f"Configurazioni macchina differenti rilevate per la commessa {order_id}: "
                                f"{', '.join(sorted(cfgs | {machine_config}))}."
                            )
                            file_notes.append("Configurazione divergente")
                        cfgs.add(machine_config)
                else:
                    file_notes.append("Commessa non identificabile")

                wanted_cols = {self.target_col_idx}
                if self.date_col_idx >= 0:
                    wanted_cols.add(self.date_col_idx)
                if self.owner_col_idx >= 0:
                    wanted_cols.add(self.owner_col_idx)

                file_had_valid_sheet = False
                file_rows_included = 0
                file_rows_excluded = 0
                file_sheet_errors: list[str] = []

                for sheet_name in sheet_names:
                    if self.stop_requested():
                        break
                    self.status(f"Lettura {file_name} / {sheet_name}...")
                    try:
                        df = pd.read_excel(
                            xls,
                            sheet_name=sheet_name,
                            header=None,
                            usecols=lambda c, cols=wanted_cols: c in cols,
                        )
                    except Exception as exc:
                        self._warn(f"Errore lettura foglio '{sheet_name}' in {file_name}: {exc}")
                        counts["file_or_sheet_error"] += 1
                        file_sheet_errors.append(f"Errore lettura '{sheet_name}'")
                        continue

                    if df.empty and self.target_col_idx not in df.columns:
                        if header_order or header_config:
                            file_had_valid_sheet = True
                            continue
                        self._warn(
                            f"Foglio '{sheet_name}' vuoto o colonna analisi {index_to_col(self.target_col_idx)} assente in {file_name}."
                        )
                        file_sheet_errors.append(f"Foglio '{sheet_name}' vuoto")
                        continue

                    if df.empty:
                        if header_order or header_config:
                            file_had_valid_sheet = True
                            continue
                        self._warn(f"Foglio '{sheet_name}' vuoto in {file_name}.")
                        file_sheet_errors.append(f"Foglio '{sheet_name}' vuoto")
                        continue

                    if self.target_col_idx not in df.columns:
                        self._warn(
                            f"Colonna analisi {index_to_col(self.target_col_idx)} assente in {file_name} / {sheet_name}."
                        )
                        file_sheet_errors.append(f"Colonna {index_to_col(self.target_col_idx)} assente")
                        continue

                    file_had_valid_sheet = True

                    date_col_available = self.date_col_idx >= 0 and self.date_col_idx in df.columns
                    if self.date_col_idx < 0:
                        if period_active:
                            self._warn(
                                f"Colonna data non configurata per {file_name} / {sheet_name}; "
                                "con filtro temporale attivo i record senza data verificabile sono esclusi dalle statistiche del periodo."
                            )
                    elif not date_col_available:
                        if period_active:
                            self._warn(
                                f"Colonna data {index_to_col(self.date_col_idx)} assente in {file_name} / {sheet_name}; "
                                "i record privi di data verificabile sono esclusi dalle statistiche del periodo."
                            )
                        else:
                            self._warn(
                                f"Colonna data {index_to_col(self.date_col_idx)} assente in {file_name} / {sheet_name}; "
                                "analizzo comunque il testo senza data verificata."
                            )

                    owner_col_available = self.owner_col_idx >= 0 and self.owner_col_idx in df.columns
                    if self.owner_col_idx >= 0 and not owner_col_available:
                        self._warn(
                            f"Colonna responsabile {index_to_col(self.owner_col_idx)} assente in {file_name} / {sheet_name}; "
                            "imposto responsabile vuoto."
                        )

                    target_values = df[self.target_col_idx].tolist()
                    date_values = df[self.date_col_idx].tolist() if date_col_available else None
                    owner_values = df[self.owner_col_idx].tolist() if owner_col_available else None
                    date_cache: dict[object, tuple[bool, str | None]] = {}
                    invalid_dates = 0
                    future_dates = 0
                    missing_dates = 0

                    for row_idx in range(self.start_row_idx, len(target_values)):
                        if self.stop_requested():
                            break

                        value = target_values[row_idx]
                        if pd.isna(value):
                            continue
                        original = str(value).strip()
                        if not original:
                            continue

                        excel_row = row_idx + 1
                        cell_ref = f"{index_to_col(self.target_col_idx)}{excel_row}"
                        owner = ""
                        if owner_values is not None and excel_row >= self.owner_min_row and row_idx < len(owner_values):
                            owner_value = owner_values[row_idx]
                            if pd.notna(owner_value):
                                owner = str(owner_value).strip()

                        normalized = self.normalizer.normalize(original)
                        if not normalized.normalized and (
                            self.params.algorithm != "semantico" or not any(c.isalnum() for c in original)
                        ):
                            counts["empty_or_invalid_text"] += 1
                            file_rows_excluded += 1
                            self.excluded_records.append(
                                self._build_trace_row(
                                    file_path=filepath,
                                    file_name=file_name,
                                    sheet=str(sheet_name),
                                    excel_row=excel_row,
                                    cell=cell_ref,
                                    original_text=original,
                                    raw_date="",
                                    date_iso=None,
                                    owner=owner,
                                    reason="Testo non analizzabile",
                                    included_in_analysis=False,
                                    order_id=order_id,
                                    machine_config=machine_config,
                                )
                            )
                            continue

                        date_iso: str | None = None
                        raw_date_str = ""
                        date_reason = ""
                        if date_values is None:
                            date_reason = "Colonna data assente"
                        else:
                            date_value = date_values[row_idx] if row_idx < len(date_values) else None
                            if date_value is None or pd.isna(date_value) or str(date_value).strip() == "":
                                missing_dates += 1
                                date_reason = "Data mancante"
                            else:
                                raw_date_str = str(date_value).strip()
                                try:
                                    cached = date_cache.get(date_value)
                                except TypeError:
                                    cached = None
                                if cached is not None:
                                    is_valid, date_iso = cached
                                    if not is_valid:
                                        invalid_dates += 1
                                        date_reason = "Data non interpretabile"
                                else:
                                    date_iso = _parse_cell_date_iso(date_value)
                                    if date_iso is not None:
                                        entry = (True, date_iso)
                                    else:
                                        invalid_dates += 1
                                        date_reason = "Data non interpretabile"
                                        entry = (False, None)
                                    try:
                                        date_cache[date_value] = entry
                                    except TypeError:
                                        pass

                        is_future = bool(date_iso is not None and date_iso > today_iso)
                        if is_future:
                            future_dates += 1

                        # §8: con periodo temporale attivo, record senza data verificabile o con data futura/fuori periodo vanno esclusi
                        if period_active:
                            assert period_start_iso is not None and period_end_iso is not None
                            if date_iso is None:
                                if date_reason == "Colonna data assente":
                                    counts["missing_date_col"] += 1
                                elif date_reason == "Data mancante":
                                    counts["missing_date"] += 1
                                else:
                                    counts["invalid_date"] += 1
                                file_rows_excluded += 1
                                trace_unverified = self._build_trace_row(
                                    file_path=filepath,
                                    file_name=file_name,
                                    sheet=str(sheet_name),
                                    excel_row=excel_row,
                                    cell=cell_ref,
                                    original_text=original,
                                    raw_date=raw_date_str,
                                    date_iso=None,
                                    owner=owner,
                                    reason=date_reason,
                                    included_in_analysis=False,
                                    order_id=order_id,
                                    machine_config=machine_config,
                                )
                                self.unverified_date_records.append(trace_unverified)
                                self.excluded_records.append(dict(trace_unverified))
                                continue

                            if is_future:
                                counts["future_date"] += 1
                                file_rows_excluded += 1
                                self.excluded_records.append(
                                    self._build_trace_row(
                                        file_path=filepath,
                                        file_name=file_name,
                                        sheet=str(sheet_name),
                                        excel_row=excel_row,
                                        cell=cell_ref,
                                        original_text=original,
                                        raw_date=raw_date_str,
                                        date_iso=date_iso,
                                        owner=owner,
                                        reason="Data futura",
                                        included_in_analysis=False,
                                        order_id=order_id,
                                        machine_config=machine_config,
                                    )
                                )
                                continue

                            if not (period_start_iso <= date_iso <= period_end_iso):
                                counts["out_of_period"] += 1
                                file_rows_excluded += 1
                                self.excluded_records.append(
                                    self._build_trace_row(
                                        file_path=filepath,
                                        file_name=file_name,
                                        sheet=str(sheet_name),
                                        excel_row=excel_row,
                                        cell=cell_ref,
                                        original_text=original,
                                        raw_date=raw_date_str,
                                        date_iso=date_iso,
                                        owner=owner,
                                        reason="Fuori periodo",
                                        included_in_analysis=False,
                                        order_id=order_id,
                                        machine_config=machine_config,
                                    )
                                )
                                continue
                        else:
                            # Senza limite temporale: conserviamo le righe, ma tracciamo comunque quelle prive di data verificata
                            if date_iso is None:
                                self.unverified_date_records.append(
                                    self._build_trace_row(
                                        file_path=filepath,
                                        file_name=file_name,
                                        sheet=str(sheet_name),
                                        excel_row=excel_row,
                                        cell=cell_ref,
                                        original_text=original,
                                        raw_date=raw_date_str,
                                        date_iso=None,
                                        owner=owner,
                                        reason=date_reason,
                                        included_in_analysis=True,
                                        order_id=order_id,
                                        machine_config=machine_config,
                                    )
                                )
                            elif is_future:
                                date_reason = "Data futura"

                        file_rows_included += 1
                        records.append(
                            RowRecord(
                                file_path=filepath,
                                file_name=file_name,
                                sheet=str(sheet_name),
                                row_index=row_idx,
                                excel_row=excel_row,
                                target_col_index=self.target_col_idx,
                                cell=cell_ref,
                                original_text=original,
                                normalized_text=normalized.normalized,
                                tokens=normalized.tokens,
                                technical_codes=normalized.technical_codes,
                                date_iso=date_iso,
                                owner=owner,
                                raw_date=raw_date_str,
                                date_status=date_reason or "VERIFICATA",
                                order_id=order_id,
                                order_identified=order_identified,
                                machine_config=machine_config,
                                file_sha256=file_sha256,
                                file_revision=revision,
                            )
                        )

                    if invalid_dates:
                        self._warn(f"{invalid_dates} date non interpretabili in {file_name} / {sheet_name}.")
                    if future_dates:
                        self._warn(f"{future_dates} date future rilevate in {file_name} / {sheet_name}.")
                    if period_active and missing_dates:
                        self._warn(
                            f"{missing_dates} righe con data mancante escluse dal filtro temporale in {file_name} / {sheet_name}."
                        )

                if file_had_valid_sheet:
                    files_analyzed += 1
                    if file_rows_included > 0:
                        file_status = "Analizzato"
                    elif file_rows_excluded > 0:
                        file_status = "Analizzato (0 anomalie nel periodo)"
                    else:
                        file_status = "Analizzato (0 anomalie)"
                else:
                    files_discarded += 1
                    counts["file_or_sheet_error"] += 1
                    file_status = f"Scartato ({'; '.join(file_sheet_errors) or 'Nessun foglio valido'})"

                self.file_audit.append(
                    {
                        "FILE": file_name,
                        "PERCORSO_FILE": filepath,
                        "STATO": file_status,
                        "COMMESSA": order_id or "Non identificabile",
                        "COMMESSA_IDENTIFICATA": "Si" if order_identified else "No",
                        "CONFIGURAZIONE_MACCHINA": machine_config or "N/D",
                        "REVISIONE": revision or "Base",
                        "COPIA_RILEVATA": "Si" if is_copy else "No",
                        "ANOMALIE_INCLUSE": file_rows_included,
                        "ANOMALIE_ESCLUSE": file_rows_excluded,
                        "SHA256_BREVE": file_sha256[:12],
                        "NOTE": "; ".join(dict.fromkeys(file_notes + file_sheet_errors)) or "OK",
                    }
                )

            processed_files += 1
            self.progress(int(processed_files / estimated_units * 35))

        self.exclusion_counts = {
            "missing_date_col": int(counts["missing_date_col"]),
            "missing_date": int(counts["missing_date"]),
            "invalid_date": int(counts["invalid_date"]),
            "future_date": int(counts["future_date"]),
            "out_of_period": int(counts["out_of_period"]),
            "empty_or_invalid_text": int(counts["empty_or_invalid_text"]),
            "file_or_sheet_error": int(counts["file_or_sheet_error"]),
            "duplicate_file": int(counts["duplicate_file"]),
        }

        analyzed_entries = [row for row in self.file_audit if str(row.get("STATO", "")).startswith("Analizzato")]
        valid_orders = {
            str(row["COMMESSA"])
            for row in analyzed_entries
            if row.get("COMMESSA_IDENTIFICATA") == "Si" and row.get("COMMESSA")
        }
        unidentified_files_count = sum(1 for row in analyzed_entries if row.get("COMMESSA_IDENTIFICATA") != "Si")
        orders_with_anomalies = {r.order_id for r in records if r.order_identified and r.order_id}
        machine_configs = sorted(
            {
                str(row["CONFIGURAZIONE_MACCHINA"])
                for row in analyzed_entries
                if row.get("CONFIGURAZIONE_MACCHINA") and row.get("CONFIGURAZIONE_MACCHINA") != "N/D"
            }
        )
        self.file_stats = {
            "files_imported_count": files_imported,
            "files_analyzed_count": files_analyzed,
            "files_discarded_count": files_discarded,
            "duplicate_files_discarded": int(counts["duplicate_file"]),
            "unique_orders_count": len(valid_orders),
            "valid_orders_count": len(valid_orders),
            "unidentified_orders_count": unidentified_files_count,
            "orders_with_anomalies_count": len(orders_with_anomalies),
            "total_anomalies_count": len(records),
            "machine_configurations": machine_configs,
        }

        by_file = Counter(r.file_name for r in records)
        if by_file:
            self.log("Righe utili lette:\n")
            for file_name, count in by_file.most_common():
                self.log(f"  - {file_name}: {count}\n")
        else:
            self.log("Nessuna riga utile letta.\n")

        self.log(
            f"Popolazione esaminata: file importati={files_imported}, "
            f"file validamente analizzati={files_analyzed}, file scartati={files_discarded} | "
            f"commesse univoche identificate={len(valid_orders)} "
            f"(con anomalie={len(orders_with_anomalies)}, file senza commessa={unidentified_files_count}).\n"
        )

        excluded_total = len(self.excluded_records)
        if not period_active:
            self.log("Periodo anomalie: nessun vincolo temporale.\n")
        else:
            self.log(
                f"Periodo anomalie: {period_start.isoformat()} - {period_end.isoformat()} "
                f"({self.params.period_months} mesi). Record esclusi: {excluded_total} "
                f"(fuori periodo: {self.exclusion_counts['out_of_period']}, "
                f"senza data verificata: {self.exclusion_counts['missing_date_col'] + self.exclusion_counts['missing_date'] + self.exclusion_counts['invalid_date']}, "
                f"date future: {self.exclusion_counts['future_date']}).\n"
            )

        return records, self.warnings
