from __future__ import annotations

import io
import re
import textwrap
import threading
from pathlib import Path
from xml.sax.saxutils import escape as xml_escape

import pandas as pd
from openpyxl.chart import BarChart, Reference
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from .excel_utils import force_extension
from .models import AnalysisReport

_ILLEGAL_XML_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_WRAP_TOP_ALIGNMENT = Alignment(wrap_text=True, vertical="top")
_HEADER_FILL = PatternFill(start_color="1E3A5F", end_color="1E3A5F", fill_type="solid")
_HEADER_FONT = Font(bold=True, color="FFFFFF", size=10)
_HEADER_ALIGNMENT = Alignment(horizontal="left", vertical="center", wrap_text=True)
_ZEBRA_FILL = PatternFill(start_color="F7FAFC", end_color="F7FAFC", fill_type="solid")
_PRIORITY_HIGH_FILL = PatternFill(start_color="FEE2E2", end_color="FEE2E2", fill_type="solid")
_PRIORITY_HIGH_FONT = Font(bold=True, color="991B1B")
_PRIORITY_MED_FILL = PatternFill(start_color="FEF3C7", end_color="FEF3C7", fill_type="solid")
_PRIORITY_MED_FONT = Font(bold=True, color="92400E")
_CONFIRMED_FILL = PatternFill(start_color="DCFCE7", end_color="DCFCE7", fill_type="solid")
_CONFIRMED_FONT = Font(bold=True, color="166534")
_THIN_SIDE = Side(style="thin", color="D9E2EC")
_CELL_BORDER = Border(left=_THIN_SIDE, right=_THIN_SIDE, top=_THIN_SIDE, bottom=_THIN_SIDE)

_FLOAT_COLUMNS = {
    "INCIDENZA FILE (%)",
    "SCORE_KEYWORD",
    "SCORE_VS_RAPPRESENTANTE",
    "SCORE MEDIO VS RAPPRESENTANTE",
    "SCORE_ALGORITMO_VS_RAPPRESENTANTE",
}
_INT_COLUMNS = {
    "ID_GRUPPO",
    "RIGA",
    "NUMERO DI OCCORRENZE",
    "FILE COINVOLTI",
    "FOGLI COINVOLTI",
}
_METADATA_LABELS = {
    "created_at": "Data generazione report",
    "files_count": "Numero file selezionati",
    "eligible_files": "File con righe ammissibili",
    "sheet_mode": "Foglio analizzato",
    "start_row": "Riga iniziale",
    "target_col": "Colonna testo anomalia",
    "date_col": "Colonna data",
    "keyword": "Parola chiave",
    "keyword_threshold": "Soglia parola chiave",
    "period_months": "Periodo filtro (mesi)",
    "period_start": "Inizio periodo",
    "period_end": "Fine periodo",
    "threshold": "Soglia raggruppamento",
    "min_occurrences": "Minimo occorrenze",
    "algorithm": "Motore / algoritmo",
    "stemming_requested": "Stemming richiesto",
    "exhaustive_limit": "Limite confronto completo n^2",
    "max_bucket_size": "Dimensione massima bucket",
    "records_read": "Righe ammissibili lette",
    "hits": "Corrispondenze trovate",
    "groups": "Gruppi individuati",
    "rows_grouped": "Righe raggruppate",
    "rows_not_grouped": "Righe non raggruppate",
    "pairs_compared": "Coppie confrontate",
    "pairs_accepted": "Coppie associate",
    "screening_rows": "Righe da riesaminare",
    "screening_priority_rows": "Righe prioritarie proposte",
    "memory_enabled": "Memoria associazioni attiva",
    "memory_pairs_found": "Decisioni memoria presenti",
    "memory_confirmed_grouped": "Conferme memoria raggruppate",
    "memory_confirmed_not_grouped": "Conferme memoria non raggruppate",
    "memory_rejections_respected": "Separazioni memoria rispettate",
    "dictionary_active_rules": "Regole attive dizionario",
    "dictionary_rows_changed": "Righe modificate dal dizionario",
    "classification_rules": "File regole classificazione",
    "classification_sha256": "SHA-256 regole classificazione",
    "priority_method": "Metodo screening priorita",
    "concepts_split": "Concetti divisi da vincoli",
    "concept_suggestions_count": "Suggerimenti concetto proposti",
    "WARNING": "Avviso",
    "ERROR": "Errore",
}


def _clean_xml_text(value: object) -> object:
    if isinstance(value, str):
        return _ILLEGAL_XML_CHARS_RE.sub("", value)
    return value


def _clean_rows_for_xml(rows: list[dict[str, object]]) -> list[dict[str, object]]:
    return [{k: _clean_xml_text(v) for k, v in row.items()} for row in rows]


def extension_from_filter(selected_filter: str) -> str:
    text = (selected_filter or "").lower()
    if "pdf" in text:
        return ".pdf"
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
    rows = [
        {
            "CHIAVE": key,
            "DESCRIZIONE": _METADATA_LABELS.get(key, key),
            "VALORE": value,
        }
        for key, value in report.metadata.items()
    ]
    for warning in report.warnings:
        rows.append({"CHIAVE": "WARNING", "DESCRIZIONE": "Avviso", "VALORE": warning})
    for error in report.errors:
        rows.append({"CHIAVE": "ERROR", "DESCRIZIONE": "Errore", "VALORE": error})
    return rows


def _summary_kpis(report: AnalysisReport) -> list[tuple[str, str]]:
    meta = report.metadata
    mode_label = "Ricerca parola chiave" if report.mode == "with_keywords" else "Raggruppamento anomalie"
    kpis = [
        ("Modalita analisi", mode_label),
        ("Motore", str(meta.get("algorithm", "N/D"))),
        ("Righe lette", str(meta.get("records_read", len(report.review_rows) or 0))),
    ]
    if report.mode == "with_keywords":
        kpis.append(("Corrispondenze", str(meta.get("hits", len(report.summary)))))
    else:
        kpis.append(("Gruppi trovati", str(meta.get("groups", len(report.summary)))))
        kpis.append(("Righe raggruppate", str(meta.get("rows_grouped", len(report.detail)))))
    kpis.append(("Da riesaminare", str(meta.get("screening_rows", len(report.screening_rows)))))
    kpis.append(("Prioritarie proposte", str(meta.get("screening_priority_rows", 0))))
    kpis.append(("Avvisi", str(len(report.warnings))))
    return kpis


def _render_top_groups_chart_png(summary: list[dict[str, object]]) -> bytes | None:
    top = sorted(summary, key=lambda row: int(row.get("NUMERO DI OCCORRENZE", 0) or 0), reverse=True)[:20]
    if not top:
        return None
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

    labels = [str(row.get("CONCETTO BREVE") or row.get("CONCETTO PRINCIPALE DEL GRUPPO") or "N/D") for row in top]
    values = [int(row.get("NUMERO DI OCCORRENZE", 0) or 0) for row in top]

    figure = Figure(figsize=(8.8, 4.2), dpi=150)
    FigureCanvasAgg(figure)
    axis = figure.add_subplot(111)
    positions = list(range(len(labels)))
    bars = axis.bar(positions, values, color="#1E5B88", edgecolor="#143D5B", linewidth=0.6)
    axis.set_title("Primi 20 gruppi per occorrenze", fontsize=11, fontweight="bold", color="#1E3A5F", pad=10)
    axis.set_ylabel("Occorrenze", fontsize=9, color="#334E5C")
    axis.set_xticks(positions)
    axis.set_xticklabels(
        ["\n".join(textwrap.wrap(label, 18)) for label in labels],
        rotation=38,
        ha="right",
        fontsize=8,
    )
    axis.grid(axis="y", linestyle="--", alpha=0.35)
    axis.set_axisbelow(True)
    for bar, val in zip(bars, values, strict=True):
        axis.text(
            bar.get_x() + bar.get_width() / 2.0,
            bar.get_height() + max(values) * 0.015,
            str(val),
            ha="center",
            va="bottom",
            fontsize=7.5,
            color="#1E3A5F",
        )
    axis.set_ylim(0, max(values) * 1.15 if values else 1)
    figure.tight_layout()

    buffer = io.BytesIO()
    figure.savefig(buffer, format="png", dpi=150)
    figure.clear()
    return buffer.getvalue()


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
    if suffix == ".pdf":
        return _export_pdf(report, path)
    raise ValueError(f"Formato non supportato: {suffix}")


def _style_excel_sheet(sheet) -> None:
    if sheet.max_row < 1 or sheet.max_column < 1:
        return
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    sheet.row_dimensions[1].height = 24

    headers: dict[int, str] = {}
    for col_idx in range(1, sheet.max_column + 1):
        header_cell = sheet.cell(row=1, column=col_idx)
        headers[col_idx] = str(header_cell.value or "")
        header_cell.fill = _HEADER_FILL
        header_cell.font = _HEADER_FONT
        header_cell.alignment = _HEADER_ALIGNMENT
        header_cell.border = _CELL_BORDER

    for row_idx in range(2, sheet.max_row + 1):
        zebra = row_idx % 2 == 0
        for col_idx in range(1, sheet.max_column + 1):
            cell = sheet.cell(row=row_idx, column=col_idx)
            col_name = headers[col_idx]
            text = str(cell.value or "")
            cell.alignment = _WRAP_TOP_ALIGNMENT
            cell.border = _CELL_BORDER
            if zebra:
                cell.fill = _ZEBRA_FILL

            if col_name in _FLOAT_COLUMNS and isinstance(cell.value, (int, float)):
                cell.number_format = "0.0"
            elif col_name in _INT_COLUMNS and isinstance(cell.value, int):
                cell.number_format = "#,##0"

            if col_name == "PRIORITA PROPOSTA":
                if text == "Prioritaria":
                    cell.fill = _PRIORITY_HIGH_FILL
                    cell.font = _PRIORITY_HIGH_FONT
                elif text == "Da verificare":
                    cell.fill = _PRIORITY_MED_FILL
                    cell.font = _PRIORITY_MED_FONT
            elif col_name in {"ESITO", "ASSOCIAZIONE_VS_RAPPRESENTANTE", "DECISIONE"}:
                if text == "CONFLITTO":
                    cell.fill = _PRIORITY_HIGH_FILL
                    cell.font = _PRIORITY_HIGH_FONT
                elif text in {"Confermata", "Stesso gruppo"}:
                    cell.fill = _CONFIRMED_FILL
                    cell.font = _CONFIRMED_FONT

    for col_idx in range(1, sheet.max_column + 1):
        col_letter = get_column_letter(col_idx)
        max_len = len(headers[col_idx])
        for row_idx in range(2, min(sheet.max_row + 1, 202)):
            val = str(sheet.cell(row=row_idx, column=col_idx).value or "")
            longest_line = max((len(line) for line in val.splitlines()), default=0)
            max_len = max(max_len, longest_line)
        sheet.column_dimensions[col_letter].width = min(max(max_len + 3, 12), 70)


def _add_excel_summary_chart(writer: pd.ExcelWriter, summary_df: pd.DataFrame) -> None:
    if summary_df.empty:
        return
    if "CONCETTO BREVE" not in summary_df.columns or "NUMERO DI OCCORRENZE" not in summary_df.columns:
        return
    summary_sheet = writer.sheets.get("Sintesi")
    if summary_sheet is None:
        return

    cols = list(summary_df.columns)
    label_col = cols.index("CONCETTO BREVE") + 1
    value_col = cols.index("NUMERO DI OCCORRENZE") + 1
    top_rows = min(len(summary_df), 20) + 1

    chart_sheet = writer.book.create_sheet(title="Grafico")
    chart_sheet.views.sheetView[0].showGridLines = True
    chart_sheet["A1"] = "Primi 20 gruppi per occorrenze"
    chart_sheet["A1"].font = Font(bold=True, size=13, color="1E3A5F")

    chart = BarChart()
    chart.type = "col"
    chart.style = 10
    chart.title = "Occorrenze per gruppo anomalia"
    chart.y_axis.title = "Occorrenze"
    chart.x_axis.title = "Gruppo"
    chart.legend = None
    data_ref = Reference(summary_sheet, min_col=value_col, min_row=1, max_row=top_rows)
    cats_ref = Reference(summary_sheet, min_col=label_col, min_row=2, max_row=top_rows)
    chart.add_data(data_ref, titles_from_data=True)
    chart.set_categories(cats_ref)
    chart.width = 24
    chart.height = 13
    chart_sheet.add_chart(chart, "A3")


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
            _style_excel_sheet(sheet)
        if report.mode == "no_keywords":
            _add_excel_summary_chart(writer, summary_df)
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
        handle.write("REPORT ANALISI COLLAUDO SUITE\n")
        handle.write("=" * 80 + "\n\n")
        handle.write("RIEPILOGO\n")
        handle.writelines(f"- {label}: {val}\n" for label, val in _summary_kpis(report))

        handle.write("\nMETADATI\n")
        handle.writelines(f"- {_METADATA_LABELS.get(key, key)} ({key}): {value}\n" for key, value in report.metadata.items())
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


def _set_docx_cell_shading(cell, hex_color: str) -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    tc_pr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), hex_color)
    tc_pr.append(shd)


def _mark_docx_row(row, *, is_header: bool = False) -> None:
    from docx.oxml import OxmlElement

    tr_pr = row._tr.get_or_add_trPr()
    tr_pr.append(OxmlElement("w:cantSplit"))
    if is_header:
        tr_pr.append(OxmlElement("w:tblHeader"))


def _export_docx(report: AnalysisReport, path: str) -> list[str]:
    try:
        from docx import Document  # type: ignore
        from docx.enum.section import WD_ORIENT
        from docx.shared import Inches, Mm, Pt, RGBColor
    except ImportError as exc:
        raise RuntimeError("Per esportare in Word installa python-docx.") from exc

    doc = Document()
    section = doc.sections[0]
    section.orientation = WD_ORIENT.LANDSCAPE
    section.page_width, section.page_height = Mm(297), Mm(210)
    section.left_margin = Mm(12)
    section.right_margin = Mm(12)
    section.top_margin = Mm(12)
    section.bottom_margin = Mm(12)

    doc.add_heading("Report Analisi Collaudo Suite", level=0)

    doc.add_heading("Riepilogo esecutivo", level=1)
    kpi_rows = [{"INDICATORE": label, "VALORE": value} for label, value in _summary_kpis(report)]
    _add_docx_table(doc, _clean_rows_for_xml(kpi_rows), font_pt=Pt(9), header_rgb=RGBColor(0xFF, 0xFF, 0xFF))

    if report.mode == "no_keywords" and report.summary:
        chart_png = _render_top_groups_chart_png(report.summary)
        if chart_png:
            doc.add_heading("Distribuzione primi 20 gruppi", level=1)
            doc.add_picture(io.BytesIO(chart_png), width=Inches(9.4))

    doc.add_heading("Sintesi", level=1)
    _add_docx_table(doc, _clean_rows_for_xml(report.summary), font_pt=Pt(8), header_rgb=RGBColor(0xFF, 0xFF, 0xFF))

    if report.screening_rows:
        doc.add_heading("Da riesaminare (priorita proposte)", level=1)
        _add_docx_table(doc, _clean_rows_for_xml(report.screening_rows), font_pt=Pt(8), header_rgb=RGBColor(0xFF, 0xFF, 0xFF))

    if report.detail:
        doc.add_heading("Dettaglio", level=1)
        _add_docx_table(doc, _clean_rows_for_xml(report.detail), font_pt=Pt(7.5), header_rgb=RGBColor(0xFF, 0xFF, 0xFF))

    if report.memory_rows:
        doc.add_heading("Memoria associazioni", level=1)
        _add_docx_table(doc, _clean_rows_for_xml(report.memory_rows), font_pt=Pt(8), header_rgb=RGBColor(0xFF, 0xFF, 0xFF))

    if report.concept_rows:
        doc.add_heading("Concetti", level=1)
        _add_docx_table(doc, _clean_rows_for_xml(report.concept_rows), font_pt=Pt(8), header_rgb=RGBColor(0xFF, 0xFF, 0xFF))

    if report.warnings:
        doc.add_heading("Avvisi", level=1)
        for warning in report.warnings:
            doc.add_paragraph(str(_clean_xml_text(warning)), style="List Bullet")

    if report.errors:
        doc.add_heading("Errori", level=1)
        for error in report.errors:
            doc.add_paragraph(str(_clean_xml_text(error)), style="List Bullet")

    doc.add_heading("Metadati tecnici", level=1)
    meta_table_rows = [
        {"PARAMETRO": str(r["DESCRIZIONE"]), "CHIAVE": str(r["CHIAVE"]), "VALORE": str(r["VALORE"])}
        for r in _metadata_rows(report)
        if r["CHIAVE"] not in {"WARNING", "ERROR"}
    ]
    _add_docx_table(doc, _clean_rows_for_xml(meta_table_rows), font_pt=Pt(8), header_rgb=RGBColor(0xFF, 0xFF, 0xFF))

    doc.save(path)
    return [path]


def _add_docx_table(doc, rows: list[dict[str, object]], *, font_pt, header_rgb) -> None:
    if not rows:
        doc.add_paragraph("Nessun risultato.")
        return
    columns = list(rows[0].keys())
    table = doc.add_table(rows=1, cols=len(columns))
    table.style = "Table Grid"
    _mark_docx_row(table.rows[0], is_header=True)
    for idx, column in enumerate(columns):
        cell = table.rows[0].cells[idx]
        _set_docx_cell_shading(cell, "1E3A5F")
        cell.text = ""
        run = cell.paragraphs[0].add_run(str(_clean_xml_text(str(column))))
        run.bold = True
        run.font.size = font_pt
        run.font.color.rgb = header_rgb
    for row_idx, row in enumerate(rows, start=1):
        table_row = table.add_row()
        _mark_docx_row(table_row, is_header=False)
        for idx, column in enumerate(columns):
            cell = table_row.cells[idx]
            text = str(_clean_xml_text(str(row.get(column, ""))))
            if column == "PRIORITA PROPOSTA" and text == "Prioritaria":
                _set_docx_cell_shading(cell, "FEE2E2")
            elif column == "PRIORITA PROPOSTA" and text == "Da verificare":
                _set_docx_cell_shading(cell, "FEF3C7")
            elif row_idx % 2 == 0:
                _set_docx_cell_shading(cell, "F7FAFC")
            cell.text = ""
            run = cell.paragraphs[0].add_run(text)
            run.font.size = font_pt


_PDF_FONT_LOCK = threading.Lock()


def _register_unicode_fonts() -> tuple[str, str]:
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    candidates = [
        (Path("C:/Windows/Fonts/arial.ttf"), Path("C:/Windows/Fonts/arialbd.ttf")),
        (
            Path("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"),
            Path("/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"),
        ),
    ]
    with _PDF_FONT_LOCK:
        for regular, bold in candidates:
            if regular.is_file() and bold.is_file():
                if "SuiteSans" not in pdfmetrics.getRegisteredFontNames():
                    pdfmetrics.registerFont(TTFont("SuiteSans", str(regular)))
                    pdfmetrics.registerFont(TTFont("SuiteSans-Bold", str(bold)))
                return "SuiteSans", "SuiteSans-Bold"
    return "Helvetica", "Helvetica-Bold"


def _export_pdf(report: AnalysisReport, path: str) -> list[str]:
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER, TA_LEFT
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.pdfgen import canvas as pdf_canvas
    from reportlab.platypus import Image, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    font_reg, font_bold = _register_unicode_fonts()
    out_path = Path(path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    class _NumberedCanvas(pdf_canvas.Canvas):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self._saved_page_states = []

        def showPage(self):
            self._saved_page_states.append(dict(self.__dict__))
            self._startPage()

        def save(self):
            total_pages = len(self._saved_page_states)
            for state in self._saved_page_states:
                self.__dict__.update(state)
                self._draw_footer(total_pages)
                super().showPage()
            super().save()

        def _draw_footer(self, page_count: int) -> None:
            self.saveState()
            self.setStrokeColor(colors.HexColor("#CBD5E1"))
            self.line(10 * mm, 9.5 * mm, 287 * mm, 9.5 * mm)
            self.setFont(font_reg, 7.5)
            self.setFillColor(colors.HexColor("#475569"))
            created = str(report.metadata.get("created_at", ""))
            self.drawString(10 * mm, 5.5 * mm, f"Collaudo Suite - Report Analyzer | {created}")
            self.drawRightString(287 * mm, 5.5 * mm, f"Pag. {self._pageNumber} di {page_count}")
            self.restoreState()

    doc = SimpleDocTemplate(
        str(out_path),
        pagesize=landscape(A4),
        leftMargin=10 * mm,
        rightMargin=10 * mm,
        topMargin=11 * mm,
        bottomMargin=13 * mm,
        title="Report Analisi Collaudo Suite",
        author="Collaudo Suite",
    )

    title_style = ParagraphStyle("RepTitle", fontName=font_bold, fontSize=15, leading=18, textColor=colors.HexColor("#1E3A5F"), alignment=TA_LEFT, spaceAfter=4)
    h2_style = ParagraphStyle("RepH2", fontName=font_bold, fontSize=11, leading=14, textColor=colors.HexColor("#1E3A5F"), spaceBefore=6, spaceAfter=4)
    th_style = ParagraphStyle("RepTH", fontName=font_bold, fontSize=7.4, leading=9, textColor=colors.white, alignment=TA_CENTER)
    cell_style = ParagraphStyle("RepCell", fontName=font_reg, fontSize=7.2, leading=8.8, textColor=colors.HexColor("#1E293B"), alignment=TA_LEFT)
    center_style = ParagraphStyle("RepCenter", parent=cell_style, alignment=TA_CENTER)
    body_style = ParagraphStyle("RepBody", fontName=font_reg, fontSize=8.2, leading=10.5, textColor=colors.HexColor("#334155"))

    def p(text: object, style: ParagraphStyle) -> Paragraph:
        return Paragraph(xml_escape(str(text or "")).replace("\n", "<br/>"), style)

    story: list[object] = [p("Report Analisi Anomalie — Collaudo Suite", title_style)]

    # KPI bar
    kpis = _summary_kpis(report)
    kpi_data = [
        [p(label, th_style) for label, _ in kpis],
        [p(val, center_style) for _, val in kpis],
    ]
    kpi_col_w = (277.0 / max(len(kpis), 1)) * mm
    kpi_table = Table(kpi_data, colWidths=[kpi_col_w] * len(kpis))
    kpi_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1E3A5F")),
        ("BACKGROUND", (0, 1), (-1, 1), colors.HexColor("#F8FAFC")),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#CBD5E1")),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]))
    story.extend([kpi_table, Spacer(1, 3 * mm)])

    if report.mode == "no_keywords" and report.summary:
        chart_png = _render_top_groups_chart_png(report.summary)
        if chart_png:
            story.append(p("Primi 20 gruppi per occorrenze", h2_style))
            story.append(Image(io.BytesIO(chart_png), width=230 * mm, height=108 * mm, hAlign="CENTER"))
            story.append(Spacer(1, 3 * mm))

    # Sintesi table
    story.append(p("Sintesi", h2_style))
    if report.summary:
        if report.mode == "with_keywords":
            cols = [
                ("FILE", 40 * mm, cell_style),
                ("CELLA", 16 * mm, center_style),
                ("TESTO TROVATO", 115 * mm, cell_style),
                ("DATA", 22 * mm, center_style),
                ("SCORE_KEYWORD", 18 * mm, center_style),
                ("CATEGORIA PROPOSTA", 36 * mm, cell_style),
                ("PRIORITA PROPOSTA", 30 * mm, center_style),
            ]
        else:
            cols = [
                ("ID_GRUPPO", 12 * mm, center_style),
                ("CONCETTO PRINCIPALE DEL GRUPPO", 99 * mm, cell_style),
                ("NUMERO DI OCCORRENZE", 18 * mm, center_style),
                ("FILE COINVOLTI", 18 * mm, center_style),
                ("INCIDENZA FILE (%)", 22 * mm, center_style),
                ("DATA PIU RECENTE", 23 * mm, center_style),
                ("CATEGORIA PROPOSTA", 42 * mm, cell_style),
                ("PRIORITA PROPOSTA", 25 * mm, center_style),
                ("CODICI_TECNICI", 18 * mm, center_style),
            ]
        active_cols = [c for c in cols if c[0] in report.summary[0]]
        if not active_cols:
            active_cols = [(k, (277.0 / max(len(report.summary[0]), 1)) * mm, cell_style) for k in report.summary[0]]
        table_data = [[p(name, th_style) for name, _, _ in active_cols]]
        extra_styles = []
        prio_col_idx = next((idx for idx, (name, _, _) in enumerate(active_cols) if name == "PRIORITA PROPOSTA"), -1)
        for r_idx, row in enumerate(report.summary, start=1):
            table_data.append([p(row.get(name, ""), style) for name, _, style in active_cols])
            if r_idx % 2 == 0:
                extra_styles.append(("BACKGROUND", (0, r_idx), (-1, r_idx), colors.HexColor("#F8FAFC")))
            if prio_col_idx >= 0:
                prio = str(row.get("PRIORITA PROPOSTA", ""))
                if prio == "Prioritaria":
                    extra_styles.append(("BACKGROUND", (prio_col_idx, r_idx), (prio_col_idx, r_idx), colors.HexColor("#FEE2E2")))
                    extra_styles.append(("TEXTCOLOR", (prio_col_idx, r_idx), (prio_col_idx, r_idx), colors.HexColor("#991B1B")))
                elif prio == "Da verificare":
                    extra_styles.append(("BACKGROUND", (prio_col_idx, r_idx), (prio_col_idx, r_idx), colors.HexColor("#FEF3C7")))
                    extra_styles.append(("TEXTCOLOR", (prio_col_idx, r_idx), (prio_col_idx, r_idx), colors.HexColor("#92400E")))
        tbl = Table(table_data, colWidths=[w for _, w, _ in active_cols], repeatRows=1, splitByRow=True)
        tbl.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1E3A5F")),
            ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#CBD5E1")),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("TOPPADDING", (0, 0), (-1, -1), 3),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
            *extra_styles,
        ]))
        story.append(tbl)
    else:
        story.append(p("Nessun gruppo o risultato trovato.", body_style))

    if report.screening_rows:
        story.extend([Spacer(1, 3 * mm), p("Da riesaminare (priorita proposte)", h2_style)])
        rev_cols = [
            ("PRIORITA PROPOSTA", 26 * mm, center_style),
            ("CATEGORIA PROPOSTA", 42 * mm, cell_style),
            ("TESTO_ORIGINALE", 118 * mm, cell_style),
            ("EVIDENZA PRIORITA", 41 * mm, cell_style),
            ("FILE", 32 * mm, cell_style),
            ("CELLA", 18 * mm, center_style),
        ]
        rev_data = [[p(name, th_style) for name, _, _ in rev_cols]]
        rev_styles = []
        for r_idx, row in enumerate(report.screening_rows[:150], start=1):
            rev_data.append([p(row.get(name, ""), style) for name, _, style in rev_cols])
            prio = str(row.get("PRIORITA PROPOSTA", ""))
            if prio == "Prioritaria":
                rev_styles.append(("BACKGROUND", (0, r_idx), (0, r_idx), colors.HexColor("#FEE2E2")))
            elif prio == "Da verificare":
                rev_styles.append(("BACKGROUND", (0, r_idx), (0, r_idx), colors.HexColor("#FEF3C7")))
            elif r_idx % 2 == 0:
                rev_styles.append(("BACKGROUND", (0, r_idx), (-1, r_idx), colors.HexColor("#F8FAFC")))
        rev_tbl = Table(rev_data, colWidths=[w for _, w, _ in rev_cols], repeatRows=1, splitByRow=True)
        rev_tbl.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1E3A5F")),
            ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#CBD5E1")),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("TOPPADDING", (0, 0), (-1, -1), 2.5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5),
            *rev_styles,
        ]))
        story.append(rev_tbl)
        if len(report.screening_rows) > 150:
            story.append(p(f"... visualizzate le prime 150 righe su {len(report.screening_rows)} (esportare Excel/CSV per l'elenco completo).", body_style))

    if report.warnings:
        story.extend([Spacer(1, 3 * mm), p("Avvisi", h2_style)])
        for w in report.warnings[:20]:
            story.append(p(f"- {w}", body_style))

    doc.build(story, canvasmaker=_NumberedCanvas)
    return [str(out_path)]
