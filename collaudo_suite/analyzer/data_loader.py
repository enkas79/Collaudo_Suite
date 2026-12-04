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


def _parse_cell_date_iso(date_value: object) -> str | None:
    """Converte un valore cella (data, seriale Excel o testo) in formato ISO YYYY-MM-DD."""
    if isinstance(date_value, datetime):
        return date_value.strftime("%Y-%m-%d")
    if isinstance(date_value, date):
        return date_value.isoformat()
    if isinstance(date_value, (int, float)) and not isinstance(date_value, bool):
        serial = float(date_value)
        if math.isfinite(serial) and 1.0 <= serial <= 100000.0:
            return (datetime(1899, 12, 30) + timedelta(days=serial)).strftime("%Y-%m-%d")
        return None
    text_date = str(date_value).strip()
    if not text_date or re.fullmatch(r"[+-]?\d+(?:[.,]\d+)?", text_date):
        return None
    dayfirst = not bool(re.match(r"^\d{4}[-/]\d{1,2}[-/]\d{1,2}", text_date))
    parsed = pd.to_datetime(date_value, errors="coerce", dayfirst=dayfirst)
    if pd.notna(parsed):
        return parsed.strftime("%Y-%m-%d")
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

    def _warn(self, message: str) -> None:
        self.warnings.append(message)
        self.log("AVVISO: " + message + "\n")

    def collect_records(self) -> tuple[list[RowRecord], list[str]]:
        records: list[RowRecord] = []
        period_start, period_end = _period_bounds(self.params.period_months)
        excluded_by_period = 0
        estimated_units = max(len(self.params.files), 1)
        processed_files = 0

        for filepath in self.params.files:
            if self.stop_requested():
                break

            file_name = os.path.basename(filepath)
            if not os.path.exists(filepath):
                self._warn(f"File non trovato: {filepath}")
                processed_files += 1
                self.progress(int(processed_files / estimated_units * 35))
                continue

            self.status(f"Apertura {file_name}...")
            try:
                xls_ctx = pd.ExcelFile(filepath)
            except Exception as exc:
                self._warn(f"Impossibile aprire {file_name}: {exc}")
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
                        processed_files += 1
                        self.progress(int(processed_files / estimated_units * 35))
                        continue
                    sheet_names = [sheet]

                wanted_cols = {self.target_col_idx}
                if self.date_col_idx >= 0:
                    wanted_cols.add(self.date_col_idx)
                if self.owner_col_idx >= 0:
                    wanted_cols.add(self.owner_col_idx)
                period_start_iso = period_start.isoformat() if period_start is not None else None
                period_end_iso = period_end.isoformat() if period_end is not None else None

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
                    if self.date_col_idx >= 0 and not date_col_available:
                        self._warn(
                            f"Colonna data {index_to_col(self.date_col_idx)} assente in {file_name} / {sheet_name}; "
                            "analizzo comunque il testo senza data."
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

                    for row_idx in range(self.start_row_idx, len(target_values)):
                        if self.stop_requested():
                            break

                        value = target_values[row_idx]
                        if pd.isna(value):
                            continue
                        original = str(value).strip()
                        if not original:
                            continue

                        normalized = self.normalizer.normalize(original)
                        if not normalized.normalized and (
                            self.params.algorithm != "semantico" or not any(c.isalnum() for c in original)
                        ):
                            continue

                        date_iso = None
                        if date_values is not None:
                            date_value = date_values[row_idx]
                            if pd.notna(date_value):
                                try:
                                    cached = date_cache.get(date_value)
                                except TypeError:
                                    cached = None
                                if cached is not None:
                                    is_valid, date_iso = cached
                                    if not is_valid:
                                        invalid_dates += 1
                                else:
                                    date_iso = _parse_cell_date_iso(date_value)
                                    if date_iso is not None:
                                        entry = (True, date_iso)
                                    else:
                                        invalid_dates += 1
                                        entry = (False, None)
                                    try:
                                        date_cache[date_value] = entry
                                    except TypeError:
                                        pass

                        if (
                            date_values is not None
                            and period_start_iso is not None
                            and period_end_iso is not None
                            and (date_iso is None or not (period_start_iso <= date_iso <= period_end_iso))
                        ):
                            excluded_by_period += 1
                            continue

                        excel_row = row_idx + 1
                        # Mantiene l'allineamento 1:1 sul row_idx del foglio senza offset fissi.
                        owner = ""
                        if owner_values is not None and excel_row >= self.owner_min_row and row_idx < len(owner_values):
                            owner_value = owner_values[row_idx]
                            if pd.notna(owner_value):
                                owner = str(owner_value).strip()

                        records.append(
                            RowRecord(
                                file_path=filepath,
                                file_name=file_name,
                                sheet=str(sheet_name),
                                row_index=row_idx,
                                excel_row=excel_row,
                                target_col_index=self.target_col_idx,
                                cell=f"{index_to_col(self.target_col_idx)}{excel_row}",
                                original_text=original,
                                normalized_text=normalized.normalized,
                                tokens=normalized.tokens,
                                technical_codes=normalized.technical_codes,
                                date_iso=date_iso,
                                owner=owner,
                            )
                        )

                    if invalid_dates:
                        self._warn(f"{invalid_dates} date non interpretabili in {file_name} / {sheet_name}.")

            processed_files += 1
            self.progress(int(processed_files / estimated_units * 35))

        by_file = Counter(r.file_name for r in records)
        if by_file:
            self.log("Righe utili lette:\n")
            for file_name, count in by_file.most_common():
                self.log(f"  - {file_name}: {count}\n")
        else:
            self.log("Nessuna riga utile letta.\n")

        if period_start is None or period_end is None:
            self.log("Periodo anomalie: nessun vincolo temporale.\n")
        else:
            self.log(
                f"Periodo anomalie: {period_start.isoformat()} - {period_end.isoformat()} "
                f"({self.params.period_months} mesi). Righe escluse dal periodo: {excluded_by_period}.\n"
            )

        return records, self.warnings
