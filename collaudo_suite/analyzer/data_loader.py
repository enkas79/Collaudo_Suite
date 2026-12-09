from __future__ import annotations

import math
import os
import re
from collections import Counter
from collections.abc import Callable
from datetime import date, datetime, timedelta

import pandas as pd

from .excel_utils import index_to_col
from .models import AnalysisParams, RowRecord
from .text_utils import TextNormalizer

LogFn = Callable[[str], None]
ProgressFn = Callable[[int], None]
StatusFn = Callable[[str], None]
StopFn = Callable[[], bool]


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
    ) -> dict[str, object]:
        return {
            "FILE": file_name,
            "PERCORSO_FILE": file_path,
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
        counts: Counter[str] = Counter()

        period_start, period_end = _period_bounds(self.params.period_months)
        period_active = period_start is not None and period_end is not None
        today_iso = date.today().isoformat()
        period_start_iso = period_start.isoformat() if period_start is not None else None
        period_end_iso = period_end.isoformat() if period_end is not None else None

        estimated_units = max(len(self.params.files), 1)
        processed_files = 0

        for filepath in self.params.files:
            if self.stop_requested():
                break

            file_name = os.path.basename(filepath)
            if not os.path.exists(filepath):
                self._warn(f"File non trovato: {filepath}")
                counts["file_or_sheet_error"] += 1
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
                    )
                )
                processed_files += 1
                self.progress(int(processed_files / estimated_units * 35))
                continue

            self.status(f"Apertura {file_name}...")
            try:
                xls_ctx = pd.ExcelFile(filepath)
            except Exception as exc:
                self._warn(f"Impossibile aprire {file_name}: {exc}")
                counts["file_or_sheet_error"] += 1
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
                            )
                        )
                        processed_files += 1
                        self.progress(int(processed_files / estimated_units * 35))
                        continue
                    sheet_names = [sheet]

                wanted_cols = {self.target_col_idx}
                if self.date_col_idx >= 0:
                    wanted_cols.add(self.date_col_idx)
                if self.owner_col_idx >= 0:
                    wanted_cols.add(self.owner_col_idx)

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
                        continue

                    if df.empty and self.target_col_idx not in df.columns:
                        self._warn(
                            f"Foglio '{sheet_name}' vuoto o colonna analisi {index_to_col(self.target_col_idx)} assente in {file_name}."
                        )
                        continue

                    if df.empty:
                        self._warn(f"Foglio '{sheet_name}' vuoto in {file_name}.")
                        continue

                    if self.target_col_idx not in df.columns:
                        self._warn(
                            f"Colonna analisi {index_to_col(self.target_col_idx)} assente in {file_name} / {sheet_name}."
                        )
                        continue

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
                                )
                                self.unverified_date_records.append(trace_unverified)
                                self.excluded_records.append(dict(trace_unverified))
                                continue

                            if is_future:
                                counts["future_date"] += 1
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
                                    )
                                )
                                continue

                            if not (period_start_iso <= date_iso <= period_end_iso):
                                counts["out_of_period"] += 1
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
                                    )
                                )
                            elif is_future:
                                date_reason = "Data futura"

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
        }

        by_file = Counter(r.file_name for r in records)
        if by_file:
            self.log("Righe utili lette:\n")
            for file_name, count in by_file.most_common():
                self.log(f"  - {file_name}: {count}\n")
        else:
            self.log("Nessuna riga utile letta.\n")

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
