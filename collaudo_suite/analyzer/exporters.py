from __future__ import annotations

import re
from pathlib import Path

import pandas as pd
from openpyxl.styles import Alignment

from .excel_utils import force_extension
from .models import AnalysisReport

_ILLEGAL_XML_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_WRAP_TOP_ALIGNMENT = Alignment(wrap_text=True, vertical="top")


def _clean_xml_text(value: object) -> object:
    if isinstance(value, str):
        return _ILLEGAL_XML_CHARS_RE.sub("", value)
    return value


def _clean_rows_for_xml(rows: list[dict[str, object]]) -> list[dict[str, object]]:
    return [{k: _clean_xml_text(v) for k, v in row.items()} for row in rows]


def extension_from_filter(selected_filter: str) -> str:
    text = (selected_filter or "").lower()
    if "word" in text or "docx" in text:
        return ".docx"
    if "text" in text or "txt" in text:
        return ".txt"
    if "csv" in text:
        return ".csv"
    return ".xlsx"


def prepare_export_path(path: str, selected_filter: str) -> str:
    return force_extension(path, extension_from_filter(selected_filter))


def _metadata_rows(report: AnalysisReport) -> list[dict[str, object]]:
    rows = [{"CHIAVE": key, "VALORE": value} for key, value in report.metadata.items()]
    for warning in report.warnings:
        rows.append({"CHIAVE": "WARNING", "VALORE": warning})
    for error in report.errors:
        rows.append({"CHIAVE": "ERROR", "VALORE": error})
    return rows


def export_report(report: AnalysisReport, path: str, selected_filter: str) -> list[str]:
    path = prepare_export_path(path, selected_filter)
    suffix = Path(path).suffix.lower()
    if suffix == ".xlsx":
        return _export_xlsx(report, path)
    if suffix == ".csv":
        return _export_csv(report, path)
    if suffix == ".txt":
        return _export_txt(report, path)
    if suffix == ".docx":
        return _export_docx(report, path)
    raise ValueError(f"Formato non supportato: {suffix}")


def _export_xlsx(report: AnalysisReport, path: str) -> list[str]:
    summary_df = pd.DataFrame(_clean_rows_for_xml(report.summary))
    detail_df = pd.DataFrame(_clean_rows_for_xml(report.detail))
    metadata_df = pd.DataFrame(_clean_rows_for_xml(_metadata_rows(report)))

    with pd.ExcelWriter(path, engine="openpyxl") as writer:
        if not summary_df.empty:
            summary_df.to_excel(writer, sheet_name="Sintesi", index=False)
        else:
            pd.DataFrame([{"MESSAGGIO": "Nessun risultato"}]).to_excel(writer, sheet_name="Sintesi", index=False)
        if not detail_df.empty:
            detail_df.to_excel(writer, sheet_name="Dettaglio", index=False)
        metadata_df.to_excel(writer, sheet_name="Metadati", index=False)
        if report.memory_rows:
            pd.DataFrame(_clean_rows_for_xml(report.memory_rows)).to_excel(writer, sheet_name="Memoria", index=False)
        if report.concept_rows:
            pd.DataFrame(_clean_rows_for_xml(report.concept_rows)).to_excel(writer, sheet_name="Concetti", index=False)
        if report.screening_rows:
            pd.DataFrame(_clean_rows_for_xml(report.screening_rows)).to_excel(writer, sheet_name="Da riesaminare", index=False)
        for sheet in writer.book.worksheets:
            sheet.freeze_panes = "A2"
            sheet.auto_filter.ref = sheet.dimensions
            for col_cells in sheet.columns:
                max_len = 0
                col_letter = col_cells[0].column_letter
                for cell in col_cells[:200]:
                    max_len = max(max_len, len(str(cell.value or "")))
                sheet.column_dimensions[col_letter].width = min(max(max_len + 2, 12), 70)
                for cell in col_cells:
                    cell.alignment = _WRAP_TOP_ALIGNMENT
    return [path]


def _export_csv(report: AnalysisReport, path: str) -> list[str]:
    base = Path(path)
    saved: list[str] = []
    summary_rows = report.summary if report.summary else [{"MESSAGGIO": "Nessun risultato"}]
    pd.DataFrame(summary_rows).to_csv(base, index=False, encoding="utf-8-sig")
    saved.append(str(base))

    if report.detail:
        detail_path = base.with_name(base.stem + "_dettaglio.csv")
        pd.DataFrame(report.detail).to_csv(detail_path, index=False, encoding="utf-8-sig")
        saved.append(str(detail_path))

    if report.memory_rows:
        memory_path = base.with_name(base.stem + "_memoria.csv")
        pd.DataFrame(report.memory_rows).to_csv(memory_path, index=False, encoding="utf-8-sig")
        saved.append(str(memory_path))

    if report.concept_rows:
        concept_path = base.with_name(base.stem + "_concetti.csv")
        pd.DataFrame(report.concept_rows).to_csv(concept_path, index=False, encoding="utf-8-sig")
        saved.append(str(concept_path))
    if report.screening_rows:
        review_path = base.with_name(base.stem + "_da_riesaminare.csv")
        pd.DataFrame(report.screening_rows).to_csv(review_path, index=False, encoding="utf-8-sig")
        saved.append(str(review_path))
    metadata_path = base.with_name(base.stem + "_metadati.csv")
    pd.DataFrame(_metadata_rows(report)).to_csv(metadata_path, index=False, encoding="utf-8-sig")
    saved.append(str(metadata_path))
    return saved


def _export_txt(report: AnalysisReport, path: str) -> list[str]:
    with open(path, "w", encoding="utf-8") as handle:
        handle.write("REPORT ANALISI\n")
        handle.write("=" * 80 + "\n\n")
        handle.write("METADATI\n")
        handle.writelines(f"- {key}: {value}\n" for key, value in report.metadata.items())
        if report.warnings:
            handle.write("\nAVVISI\n")
            handle.writelines(f"- {warning}\n" for warning in report.warnings)
        if report.errors:
            handle.write("\nERRORI\n")
            handle.writelines(f"- {error}\n" for error in report.errors)

        handle.write("\nSINTESI\n")
        handle.write("-" * 80 + "\n")
        if not report.summary:
            handle.write("Nessun risultato.\n")
        for row in report.summary:
            handle.writelines(f"{key}: {value}\n" for key, value in row.items())
            handle.write("-" * 80 + "\n")

        if report.detail:
            handle.write("\nDETTAGLIO\n")
            handle.write("-" * 80 + "\n")
            for row in report.detail:
                handle.write(" | ".join(f"{key}: {value}" for key, value in row.items()) + "\n")
        if report.memory_rows:
            handle.write("\nMEMORIA ASSOCIAZIONI\n")
            handle.write("-" * 80 + "\n")
            for row in report.memory_rows:
                handle.write(" | ".join(f"{key}: {value}" for key, value in row.items()) + "\n")
        if report.concept_rows:
            handle.write("\nCONCETTI\n")
            handle.write("-" * 80 + "\n")
            for row in report.concept_rows:
                handle.write(" | ".join(f"{key}: {value}" for key, value in row.items()) + "\n")
        if report.screening_rows:
            handle.write("\nDA RIESAMINARE (priorita proposte)\n")
            handle.write("-" * 80 + "\n")
            for row in report.screening_rows:
                handle.write(" | ".join(f"{key}: {value}" for key, value in row.items()) + "\n")
    return [path]


def _export_docx(report: AnalysisReport, path: str) -> list[str]:
    try:
        from docx import Document  # type: ignore
    except ImportError as exc:
        raise RuntimeError("Per esportare in Word installa python-docx.") from exc

    doc = Document()
    doc.add_heading("Report Analisi", level=0)

    doc.add_heading("Metadati", level=1)
    for key, value in report.metadata.items():
        doc.add_paragraph(str(_clean_xml_text(f"{key}: {value}")))

    if report.warnings:
        doc.add_heading("Avvisi", level=1)
        for warning in report.warnings:
            doc.add_paragraph(str(_clean_xml_text(warning)), style="List Bullet")

    if report.errors:
        doc.add_heading("Errori", level=1)
        for error in report.errors:
            doc.add_paragraph(str(_clean_xml_text(error)), style="List Bullet")

    doc.add_heading("Sintesi", level=1)
    _add_table(doc, _clean_rows_for_xml(report.summary))

    if report.detail:
        doc.add_heading("Dettaglio", level=1)
        _add_table(doc, _clean_rows_for_xml(report.detail))

    if report.memory_rows:
        doc.add_heading("Memoria associazioni", level=1)
        _add_table(doc, _clean_rows_for_xml(report.memory_rows))

    if report.concept_rows:
        doc.add_heading("Concetti", level=1)
        _add_table(doc, _clean_rows_for_xml(report.concept_rows))

    if report.screening_rows:
        doc.add_heading("Da riesaminare (priorita proposte)", level=1)
        for row in _clean_rows_for_xml(report.screening_rows):
            doc.add_paragraph(" | ".join(f"{k}: {v}" for k, v in row.items()))
    doc.save(path)
    return [path]


def _add_table(doc, rows: list[dict[str, object]]) -> None:
    if not rows:
        doc.add_paragraph("Nessun risultato.")
        return
    columns = list(rows[0].keys())
    table = doc.add_table(rows=1, cols=len(columns))
    table.style = "Table Grid"
    for idx, column in enumerate(columns):
        table.rows[0].cells[idx].text = str(_clean_xml_text(str(column)))
    for row in rows:
        cells = table.add_row().cells
        for idx, column in enumerate(columns):
            cells[idx].text = str(_clean_xml_text(str(row.get(column, ""))))
