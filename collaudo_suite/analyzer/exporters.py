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

from .excel_utils import force_extension, sanitize_spreadsheet_rows
from .models import AnalysisReport

_ILLEGAL_XML_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_WRAP_TOP_ALIGNMENT = Alignment(wrap_text=True, vertical="top")
_HEADER_FILL = PatternFill(start_color="1E3A5F", end_color="1E3A5F", fill_type="solid")
_HEADER_FONT = Font(bold=True, color="FFFFFF", size=10)
_HEADER_ALIGNMENT = Alignment(horizontal="left", vertical="center", wrap_text=True)
_ZEBRA_FILL = PatternFill(start_color="F7FAFC", end_color="F7FAFC", fill_type="solid")
_CONFLICT_FILL = PatternFill(start_color="FEE2E2", end_color="FEE2E2", fill_type="solid")
_CONFLICT_FONT = Font(bold=True, color="991B1B")
_CONFIRMED_FILL = PatternFill(start_color="DCFCE7", end_color="DCFCE7", fill_type="solid")
_CONFIRMED_FONT = Font(bold=True, color="166534")
_THIN_SIDE = Side(style="thin", color="D9E2EC")
_CELL_BORDER = Border(left=_THIN_SIDE, right=_THIN_SIDE, top=_THIN_SIDE, bottom=_THIN_SIDE)

_FLOAT_COLUMNS = {
    "INCIDENZA FILE (%)",
    "INCIDENZA COMMESSE (%)",
    "SCORE_KEYWORD",
    "SCORE_VS_RAPPRESENTANTE",
    "SCORE MEDIO VS RAPPRESENTANTE",
    "SCORE_ALGORITMO_VS_RAPPRESENTANTE",
}
_INT_COLUMNS = {
    "ID_GRUPPO",
    "RIGA",
    "NUMERO DI OCCORRENZE",
    "Occorrenze",
    "FILE COINVOLTI",
    "FOGLI COINVOLTI",
    "COMMESSE COINVOLTE",
    "RECIDIVE COMMESSA",
    "ANOMALIE_INCLUSE",
    "ANOMALIE_ESCLUSE",
    "FILE_ASSOCIATI",
    "ANOMALIE_TOTALI",
    "GRUPPI_DISTINTI",
    "RECIDIVE_SU_COMMESSA",
}
_METADATA_LABELS = {
    "created_at": "Data generazione report",
    "files_count": "Numero file selezionati",
    "files_imported_count": "File importati",
    "files_analyzed_count": "File validamente analizzati",
    "files_discarded_count": "File scartati",
    "duplicate_files_discarded": "File duplicati scartati",
    "eligible_files": "File con righe ammissibili",
    "unique_orders_count": "Commesse univoche identificate",
    "valid_orders_count": "Denominatore commesse valide",
    "unidentified_orders_count": "File senza commessa identificabile",
    "orders_with_anomalies_count": "Commesse con anomalie",
    "total_anomalies_count": "Totale anomalie incluse",
    "machine_configurations": "Configurazioni macchina rilevate",
    "incidence_denominator_type": "Tipo denominatore incidenza",
    "incidence_denominator_value": "Denominatore incidenza commesse",
    "sheet_mode": "Foglio analizzato",
    "start_row": "Riga iniziale",
    "target_col": "Colonna testo anomalia",
    "date_col": "Colonna data",
    "owner_col": "Colonna responsabile",
    "owner_min_row": "Riga minima responsabile",
    "export_mode": "Modalita esportazione",
    "pdf_mode": "Modalita PDF",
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
    "rows_isolated": "Anomalie isolate",
    "rows_in_review_groups": "Righe in gruppi da riesaminare",
    "rows_not_grouped": "Righe non raggruppate",
    "review_groups_count": "Gruppi da riesaminare",
    "critical_records_count": "Anomalie critiche (Sicurezza)",
    "unclassified_records_count": "Record non classificati",
    "unverified_date_count": "Anomalie senza data verificata",
    "excluded_records_count": "Record esclusi (totali)",
    "excluded_missing_date_col": "Esclusi: colonna data assente",
    "excluded_missing_date": "Esclusi: data mancante",
    "excluded_invalid_date": "Esclusi: data non interpretabile",
    "excluded_future_date": "Esclusi: data futura",
    "excluded_out_of_period": "Esclusi: fuori periodo",
    "memory_conflicts_count": "Conflitti memoria / regole",
    "accounted_eligible_rows": "Righe ammissibili contabilizzate",
    "pairs_compared": "Coppie confrontate",
    "pairs_accepted": "Coppie associate",
    "memory_enabled": "Memoria associazioni attiva",
    "memory_pairs_found": "Decisioni memoria presenti",
    "memory_confirmed_grouped": "Conferme memoria raggruppate",
    "memory_confirmed_not_grouped": "Conferme memoria non raggruppate",
    "memory_rejections_respected": "Separazioni memoria rispettate",
    "dictionary_active_rules": "Regole attive dizionario",
    "dictionary_rows_changed": "Righe modificate dal dizionario",
    "classification_rules": "File regole classificazione",
    "classification_sha256": "SHA-256 regole classificazione",
    "concepts_split": "Concetti divisi da vincoli",
    "concept_suggestions_count": "Suggerimenti concetto proposti",
    "ai_mode": "Modalita AI ibrida",
    "embedding_model": "Modello embedding",
    "embedding_license": "Licenza embedding",
    "llm_model": "Modello LLM",
    "llm_license": "Licenza LLM",
    "ai_device_requested": "Dispositivo richiesto",
    "ai_device_used": "Dispositivo embedding usato",
    "llm_device_used": "Dispositivo LLM usato",
    "llm_active": "LLM attivo",
    "llm_calls": "Chiamate LLM eseguite",
    "ai_peak_ram_mb": "Picco RAM processo (MB)",
    "ai_ram_budget_gb": "Budget RAM AI (GB)",
    "ai_effective_batch_size": "Batch embedding effettivo",
    "ai_elapsed_sec": "Tempo AI totale (s)",
    "ai_timing_norm_sec": "Tempo normalizzazione (s)",
    "ai_timing_embed_sec": "Tempo embedding (s)",
    "ai_timing_cluster_sec": "Tempo clustering (s)",
    "ai_timing_llm_sec": "Tempo LLM (s)",
    "ai_cache_hits": "Cache AI hits",
    "ai_cache_misses": "Cache AI misses",
    "ai_cache_size_mb": "Dimensione cache AI (MB)",
    "ai_executive_summary": "Sintesi esecutiva LLM",
    "WARNING": "Avviso",
    "ERROR": "Errore",
}


def _clean_xml_text(value: object) -> object:
    if isinstance(value, str):
        return _ILLEGAL_XML_CHARS_RE.sub("", value)
    return value


def _clean_rows_for_xml(rows: list[dict[str, object]]) -> list[dict[str, object]]:
    return [{k: _clean_xml_text(v) for k, v in row.items()} for row in rows]


def _review_group_table_rows(report: AnalysisReport) -> list[dict[str, object]]:
    return [
        {k: v for k, v in row.items() if k != "PROPOSTA_SUDDIVISIONE_GRUPPI"}
        for row in report.review_groups
    ]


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
    files_analyzed = meta.get("files_analyzed_count")
    files_imported = meta.get("files_imported_count", meta.get("files_count"))
    files_kpi = f"{files_analyzed}/{files_imported}" if files_analyzed is not None else str(files_imported or "N/D")
    valid_orders = meta.get("valid_orders_count")
    orders_with_anom = meta.get("orders_with_anomalies_count")
    if valid_orders is not None:
        orders_kpi = f"{orders_with_anom or 0}/{valid_orders}" if int(valid_orders) > 0 else "N/D"
    else:
        orders_kpi = "N/D"
    kpis = [
        ("Modalita analisi", mode_label),
        ("Motore", str(meta.get("algorithm", "N/D"))),
        ("File analizz./imp.", files_kpi),
        ("Commesse anom./val.", orders_kpi),
        ("Anomalie lette", str(meta.get("records_read", len(report.review_rows) or 0))),
    ]
    if report.mode == "with_keywords":
        kpis.append(("Corrispondenze", str(meta.get("hits", len(report.summary)))))
    else:
        kpis.append(("Gruppi validati", str(meta.get("groups", len(report.summary)))))
        kpis.append(("Righe raggruppate", str(meta.get("rows_grouped", len(report.detail)))))
        if report.review_groups:
            kpis.append(("Da riesaminare", str(len(report.review_groups))))
        if report.isolated_records:
            kpis.append(("Isolate", str(len(report.isolated_records))))
    if report.excluded_records:
        kpis.append(("Escluse", str(len(report.excluded_records))))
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


def _is_essential_mode(report: AnalysisReport, selected_filter: str) -> bool:
    filter_text = (selected_filter or "").lower()
    if any(token in filter_text for token in ("essenzial", "sintetic", "4 colonne", "essential")):
        return True
    for key in ("export_mode", "pdf_mode"):
        meta_mode = str(report.metadata.get(key, "") or "").strip().lower()
        if meta_mode in {"essential", "essenziale", "compact", "4_columns"}:
            return True
    return bool(report.metadata.get("export_essential") or report.metadata.get("pdf_essential"))


def _is_essential_pdf(report: AnalysisReport, selected_filter: str) -> bool:
    return _is_essential_mode(report, selected_filter)


def _essential_columns(report: AnalysisReport) -> list[tuple[str, str]]:
    if report.mode == "with_keywords":
        return [
            ("TESTO TROVATO", "Anomalia / testo trovato"),
            ("FILE", "File"),
            ("DATA", "Data"),
            ("RESPONSABILE", "Responsabile"),
        ]
    return [
        ("CONCETTO PRINCIPALE DEL GRUPPO", "Concetto principale gruppo"),
        ("NUMERO DI OCCORRENZE", "Occorrenze"),
        ("DATA PIU RECENTE", "Data più recente"),
        ("RESPONSABILE", "Responsabile"),
    ]


def _essential_summary_rows(report: AnalysisReport) -> list[dict[str, object]]:
    cols = _essential_columns(report)
    rows: list[dict[str, object]] = []
    for row in report.summary:
        out_row: dict[str, object] = {}
        for source_key, label in cols:
            val = row.get(source_key, "")
            if source_key in {"RESPONSABILE", "DATA PIU RECENTE", "DATA"} and (val is None or str(val).strip() == ""):
                val = "N/D"
            elif source_key == "NUMERO DI OCCORRENZE":
                val = int(val or 0)
            out_row[label] = val
        rows.append(out_row)
    return rows


def export_report(report: AnalysisReport, path: str, selected_filter: str) -> list[str]:
    path = prepare_export_path(path, selected_filter)
    essential = _is_essential_mode(report, selected_filter)
    suffix = Path(path).suffix.lower()
    if suffix == ".xlsx":
        return _export_xlsx(report, path, essential=essential)
    if suffix == ".csv":
        return _export_csv(report, path, essential=essential)
    if suffix == ".txt":
        return _export_txt(report, path, essential=essential)
    if suffix == ".docx":
        return _export_docx(report, path, essential=essential)
    if suffix == ".pdf":
        return _export_pdf(report, path, essential=essential)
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

            if col_name in {"ESITO", "ASSOCIAZIONE_VS_RAPPRESENTANTE", "DECISIONE"}:
                if text == "CONFLITTO":
                    cell.fill = _CONFLICT_FILL
                    cell.font = _CONFLICT_FONT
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


def _export_xlsx(report: AnalysisReport, path: str, *, essential: bool = False) -> list[str]:
    summary_source = _essential_summary_rows(report) if essential else report.summary
    summary_df = pd.DataFrame(sanitize_spreadsheet_rows(summary_source))

    with pd.ExcelWriter(path, engine="openpyxl") as writer:
        if not summary_df.empty:
            summary_df.to_excel(writer, sheet_name="Sintesi", index=False)
        else:
            pd.DataFrame([{"MESSAGGIO": "Nessun risultato"}]).to_excel(writer, sheet_name="Sintesi", index=False)
        if not essential:
            extra_sheets = [
                ("Dettaglio", report.detail),
                ("Commesse", report.order_summary),
                ("Audit file e commesse", report.file_audit),
                ("Gruppi da riesaminare", _review_group_table_rows(report)),
                ("Membri riesame", report.review_group_members),
                ("Anomalie isolate", report.isolated_records),
                ("Anomalie critiche", report.critical_records),
                ("Non classificate", report.unclassified_records),
                ("Anomalie senza data verificata", report.unverified_date_records),
                ("Record esclusi", report.excluded_records),
                ("Conflitti memoria", report.memory_conflicts),
                ("Memoria", report.memory_rows),
                ("Concetti", report.concept_rows),
            ]
            for sheet_name, rows_data in extra_sheets:
                if rows_data:
                    pd.DataFrame(sanitize_spreadsheet_rows(rows_data)).to_excel(
                        writer, sheet_name=sheet_name, index=False
                    )
            metadata_df = pd.DataFrame(sanitize_spreadsheet_rows(_metadata_rows(report)))
            metadata_df.to_excel(writer, sheet_name="Metadati", index=False)
        for sheet in writer.book.worksheets:
            _style_excel_sheet(sheet)
        if not essential and report.mode == "no_keywords":
            _add_excel_summary_chart(writer, summary_df)
    return [path]


def _export_csv(report: AnalysisReport, path: str, *, essential: bool = False) -> list[str]:
    base = Path(path)
    saved: list[str] = []
    summary_source = _essential_summary_rows(report) if essential else report.summary
    summary_rows = sanitize_spreadsheet_rows(summary_source) if summary_source else [{"MESSAGGIO": "Nessun risultato"}]
    pd.DataFrame(summary_rows).to_csv(base, index=False, encoding="utf-8-sig")
    saved.append(str(base))
    if essential:
        return saved

    extra_csvs = [
        ("_dettaglio.csv", report.detail),
        ("_commesse.csv", report.order_summary),
        ("_audit_file_commesse.csv", report.file_audit),
        ("_gruppi_da_riesaminare.csv", _review_group_table_rows(report)),
        ("_membri_riesame.csv", report.review_group_members),
        ("_isolate.csv", report.isolated_records),
        ("_critiche.csv", report.critical_records),
        ("_non_classificate.csv", report.unclassified_records),
        ("_senza_data_verificata.csv", report.unverified_date_records),
        ("_esclusi.csv", report.excluded_records),
        ("_conflitti_memoria.csv", report.memory_conflicts),
        ("_memoria.csv", report.memory_rows),
        ("_concetti.csv", report.concept_rows),
    ]
    for suffix, rows_data in extra_csvs:
        if rows_data:
            target = base.with_name(base.stem + suffix)
            pd.DataFrame(sanitize_spreadsheet_rows(rows_data)).to_csv(target, index=False, encoding="utf-8-sig")
            saved.append(str(target))

    metadata_path = base.with_name(base.stem + "_metadati.csv")
    pd.DataFrame(sanitize_spreadsheet_rows(_metadata_rows(report))).to_csv(
        metadata_path, index=False, encoding="utf-8-sig"
    )
    saved.append(str(metadata_path))
    return saved


def _export_txt(report: AnalysisReport, path: str, *, essential: bool = False) -> list[str]:
    with open(path, "w", encoding="utf-8") as handle:
        if essential:
            handle.write("REPORT ANALISI COLLAUDO SUITE (ESSENZIALE)\n")
            handle.write("=" * 80 + "\n\n")
            files_count = report.metadata.get("files_count", "N/D")
            records_read = report.metadata.get("records_read", len(report.review_rows) or 0)
            count_label = (
                f"Corrispondenze: {report.metadata.get('hits', len(report.summary))}"
                if report.mode == "with_keywords"
                else f"Gruppi individuati: {report.metadata.get('groups', len(report.summary))}"
            )
            handle.write(f"File analizzati: {files_count} | Righe lette: {records_read} | {count_label}\n\n")
            handle.write("SINTESI (4 COLONNE)\n")
            handle.write("-" * 80 + "\n")
            summary_rows = _essential_summary_rows(report)
            if not summary_rows:
                handle.write("Nessun risultato.\n")
            for row in summary_rows:
                handle.writelines(f"{key}: {value}\n" for key, value in row.items())
                handle.write("-" * 80 + "\n")
            return [path]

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

        txt_sections = [
            ("DETTAGLIO", report.detail),
            ("COMMESSE ESAMINATE", report.order_summary),
            ("AUDIT FILE E COMMESSE", report.file_audit),
            ("GRUPPI DA RIESAMINARE", _review_group_table_rows(report)),
            ("MEMBRI GRUPPI DA RIESAMINARE", report.review_group_members),
            ("ANOMALIE ISOLATE", report.isolated_records),
            ("ANOMALIE CRITICHE (SICUREZZA)", report.critical_records),
            ("RECORD NON CLASSIFICATI", report.unclassified_records),
            ("ANOMALIE SENZA DATA VERIFICATA", report.unverified_date_records),
            ("RECORD ESCLUSI", report.excluded_records),
            ("CONFLITTI MEMORIA / REGOLE", report.memory_conflicts),
            ("MEMORIA ASSOCIAZIONI", report.memory_rows),
            ("CONCETTI", report.concept_rows),
        ]
        for title, rows_data in txt_sections:
            if rows_data:
                handle.write(f"\n{title}\n")
                handle.write("-" * 80 + "\n")
                for row in rows_data:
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


def _export_docx(report: AnalysisReport, path: str, *, essential: bool = False) -> list[str]:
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

    if essential:
        doc.add_heading("Report Analisi Anomalie — Riepilogo essenziale", level=0)
        files_count = report.metadata.get("files_count", "N/D")
        records_read = report.metadata.get("records_read", len(report.review_rows) or 0)
        count_label = (
            f"Corrispondenze: {report.metadata.get('hits', len(report.summary))}"
            if report.mode == "with_keywords"
            else f"Gruppi individuati: {report.metadata.get('groups', len(report.summary))}"
        )
        doc.add_paragraph(f"File analizzati: {files_count} | Righe lette: {records_read} | {count_label}")
        doc.add_heading("Sintesi", level=1)
        widths = (
            [Mm(143), Mm(45), Mm(28), Mm(57)]
            if report.mode == "with_keywords"
            else [Mm(143), Mm(26), Mm(32), Mm(72)]
        )
        _add_docx_table(
            doc,
            _clean_rows_for_xml(_essential_summary_rows(report)),
            font_pt=Pt(9),
            header_rgb=RGBColor(0xFF, 0xFF, 0xFF),
            col_widths=widths,
        )
        doc.save(path)
        return [path]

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

    docx_sections = [
        ("Dettaglio", report.detail, Pt(7.5)),
        ("Commesse esaminate", report.order_summary, Pt(7.5)),
        ("Audit file e commesse", report.file_audit, Pt(7.5)),
        ("Gruppi da riesaminare", _review_group_table_rows(report), Pt(7.5)),
        ("Anomalie isolate", report.isolated_records, Pt(7.5)),
        ("Anomalie critiche (Sicurezza)", report.critical_records, Pt(7.5)),
        ("Record non classificati", report.unclassified_records, Pt(7.5)),
        ("Anomalie senza data verificata", report.unverified_date_records, Pt(7.5)),
        ("Record esclusi", report.excluded_records, Pt(7.5)),
        ("Conflitti memoria / regole", report.memory_conflicts, Pt(8)),
        ("Memoria associazioni", report.memory_rows, Pt(8)),
        ("Concetti", report.concept_rows, Pt(8)),
    ]
    for title, rows_data, pt in docx_sections:
        if rows_data:
            doc.add_heading(title, level=1)
            _add_docx_table(doc, _clean_rows_for_xml(rows_data), font_pt=pt, header_rgb=RGBColor(0xFF, 0xFF, 0xFF))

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


def _add_docx_table(
    doc,
    rows: list[dict[str, object]],
    *,
    font_pt,
    header_rgb,
    col_widths: list[object] | None = None,
) -> None:
    if not rows:
        doc.add_paragraph("Nessun risultato.")
        return
    columns = list(rows[0].keys())
    table = doc.add_table(rows=1, cols=len(columns))
    table.style = "Table Grid"
    if col_widths and len(col_widths) == len(columns):
        table.autofit = False
    _mark_docx_row(table.rows[0], is_header=True)
    for idx, column in enumerate(columns):
        cell = table.rows[0].cells[idx]
        if col_widths and idx < len(col_widths):
            cell.width = col_widths[idx]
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
            if col_widths and idx < len(col_widths):
                cell.width = col_widths[idx]
            text = str(_clean_xml_text(str(row.get(column, ""))))
            if row_idx % 2 == 0:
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


def _export_pdf(report: AnalysisReport, path: str, *, essential: bool = False) -> list[str]:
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
            suffix_label = " (Essenziale)" if essential else ""
            self.drawString(10 * mm, 5.5 * mm, f"Collaudo Suite - Report Analyzer{suffix_label} | {created}")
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
    th_font_size = 8.4 if essential else 7.4
    th_leading = 10.5 if essential else 9.0
    cell_font_size = 8.0 if essential else 7.2
    cell_leading = 10.2 if essential else 8.8
    th_style = ParagraphStyle(
        "RepTH",
        fontName=font_bold,
        fontSize=th_font_size,
        leading=th_leading,
        textColor=colors.white,
        alignment=TA_CENTER,
        splitLongWords=True,
    )
    cell_style = ParagraphStyle(
        "RepCell",
        fontName=font_reg,
        fontSize=cell_font_size,
        leading=cell_leading,
        textColor=colors.HexColor("#1E293B"),
        alignment=TA_LEFT,
        splitLongWords=True,
    )
    center_style = ParagraphStyle("RepCenter", parent=cell_style, alignment=TA_CENTER)
    body_style = ParagraphStyle("RepBody", fontName=font_reg, fontSize=8.2, leading=10.5, textColor=colors.HexColor("#334155"))

    def p(text: object, style: ParagraphStyle) -> Paragraph:
        return Paragraph(xml_escape(str(text or "")).replace("\n", "<br/>"), style)

    if essential:
        story: list[object] = [p("Report Analisi Anomalie — Riepilogo essenziale", title_style)]
        files_count = report.metadata.get("files_count", "N/D")
        records_read = report.metadata.get("records_read", len(report.review_rows) or 0)
        count_label = (
            f"Corrispondenze: {report.metadata.get('hits', len(report.summary))}"
            if report.mode == "with_keywords"
            else f"Gruppi individuati: {report.metadata.get('groups', len(report.summary))}"
        )
        story.append(p(f"File analizzati: {files_count} | Righe lette: {records_read} | {count_label}", body_style))
        story.append(Spacer(1, 3 * mm))
    else:
        story = [p("Report Analisi Anomalie — Collaudo Suite", title_style)]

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

        story.append(p("Sintesi", h2_style))

    # Sintesi table
    if report.summary:
        if essential:
            if report.mode == "with_keywords":
                active_cols = [
                    ("TESTO TROVATO", "Anomalia / testo trovato", 147 * mm, cell_style),
                    ("FILE", "File", 45 * mm, cell_style),
                    ("DATA", "Data", 28 * mm, center_style),
                    ("RESPONSABILE", "Responsabile", 57 * mm, cell_style),
                ]
            else:
                active_cols = [
                    ("CONCETTO PRINCIPALE DEL GRUPPO", "Concetto principale gruppo", 147 * mm, cell_style),
                    ("NUMERO DI OCCORRENZE", "Occorrenze", 25 * mm, center_style),
                    ("DATA PIU RECENTE", "Data più recente", 32 * mm, center_style),
                    ("RESPONSABILE", "Responsabile", 73 * mm, cell_style),
                ]
        else:
            if report.mode == "with_keywords":
                cols = [
                    ("FILE", "FILE", 36 * mm, cell_style),
                    ("CELLA", "CELLA", 14 * mm, center_style),
                    ("TESTO TROVATO", "TESTO TROVATO", 111 * mm, cell_style),
                    ("DATA", "DATA", 21 * mm, center_style),
                    ("RESPONSABILE", "RESPONSABILE", 39 * mm, cell_style),
                    ("SCORE_KEYWORD", "SCORE_KEYWORD", 16 * mm, center_style),
                    ("CATEGORIA PROPOSTA", "CATEGORIA PROPOSTA", 40 * mm, cell_style),
                ]
            else:
                cols = [
                    ("ID_GRUPPO", "ID", 10 * mm, center_style),
                    ("CONCETTO PRINCIPALE DEL GRUPPO", "CONCETTO PRINCIPALE DEL GRUPPO", 74 * mm, cell_style),
                    ("NUMERO DI OCCORRENZE", "OCC.", 13 * mm, center_style),
                    ("FILE COINVOLTI", "FILE", 13 * mm, center_style),
                    ("COMMESSE COINVOLTE", "COMM.", 14 * mm, center_style),
                    ("INCIDENZA COMMESSE (%)", "INC. COMM. (%)", 18 * mm, center_style),
                    ("DATA PIU RECENTE", "DATA PIU RECENTE", 21 * mm, center_style),
                    ("RESPONSABILE", "RESPONSABILE", 42 * mm, cell_style),
                    ("CATEGORIA PROPOSTA", "CATEGORIA PROPOSTA", 42 * mm, cell_style),
                    ("CODICI_TECNICI", "CODICI_TECNICI", 30 * mm, center_style),
                ]
            active_cols = [c for c in cols if c[0] in report.summary[0]]
            if not active_cols:
                active_cols = [(k, k, (277.0 / max(len(report.summary[0]), 1)) * mm, cell_style) for k in report.summary[0]]

        table_data = [[p(label, th_style) for _, label, _, _ in active_cols]]
        extra_styles = []
        for r_idx, row in enumerate(report.summary, start=1):
            row_cells = []
            for key_name, _, _, style in active_cols:
                val = row.get(key_name, "")
                if key_name in {"RESPONSABILE", "DATA PIU RECENTE", "DATA"} and (val is None or str(val).strip() == ""):
                    val = "N/D"
                row_cells.append(p(val, style))
            table_data.append(row_cells)
            if r_idx % 2 == 0:
                extra_styles.append(("BACKGROUND", (0, r_idx), (-1, r_idx), colors.HexColor("#F8FAFC")))
        tbl = Table(table_data, colWidths=[w for _, _, w, _ in active_cols], repeatRows=1, splitByRow=True)
        tbl.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1E3A5F")),
            ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#CBD5E1")),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("TOPPADDING", (0, 0), (-1, -1), 3.5 if essential else 3),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5 if essential else 3),
            *extra_styles,
        ]))
        story.append(tbl)
    else:
        story.append(p("Nessun gruppo o risultato trovato.", body_style))

    def _append_pdf_section(title: str, rows_data: list[dict[str, object]], cols_spec: list[tuple[str, str, float, ParagraphStyle]]) -> None:
        if not rows_data:
            return
        story.extend([Spacer(1, 3 * mm), p(title, h2_style)])
        active = [c for c in cols_spec if c[0] in rows_data[0]]
        if not active:
            active = [(k, k, (277.0 / max(len(rows_data[0]), 1)) * mm, cell_style) for k in list(rows_data[0].keys())[:6]]
        sec_data = [[p(lbl, th_style) for _, lbl, _, _ in active]]
        sec_extra = []
        for idx_r, row_d in enumerate(rows_data[:120], start=1):
            sec_data.append([p(row_d.get(k, ""), st) for k, _, _, st in active])
            if idx_r % 2 == 0:
                sec_extra.append(("BACKGROUND", (0, idx_r), (-1, idx_r), colors.HexColor("#F8FAFC")))
        sec_tbl = Table(sec_data, colWidths=[w for _, _, w, _ in active], repeatRows=1, splitByRow=True)
        sec_tbl.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1E3A5F")),
            ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#CBD5E1")),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("TOPPADDING", (0, 0), (-1, -1), 2.5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5),
            *sec_extra,
        ]))
        story.append(sec_tbl)

    if not essential:
        _append_pdf_section(
            "Commesse esaminate",
            report.order_summary,
            [
                ("COMMESSA", "Commessa", 36 * mm, cell_style),
                ("STATO_COMMESSA", "Stato", 38 * mm, center_style),
                ("FILE_ASSOCIATI", "File", 16 * mm, center_style),
                ("CONFIGURAZIONE_MACCHINA", "Configurazione", 45 * mm, cell_style),
                ("ANOMALIE_TOTALI", "Anomalie", 20 * mm, center_style),
                ("GRUPPI_DISTINTI", "Gruppi", 18 * mm, center_style),
                ("RECIDIVE_SU_COMMESSA", "Recidive", 20 * mm, center_style),
                ("ELENCO_FILE", "File associati", 84 * mm, cell_style),
            ],
        )
        _append_pdf_section(
            "Audit file e commesse",
            report.file_audit,
            [
                ("FILE", "File", 52 * mm, cell_style),
                ("STATO", "Stato", 42 * mm, cell_style),
                ("COMMESSA", "Commessa", 34 * mm, cell_style),
                ("REVISIONE", "Rev.", 18 * mm, center_style),
                ("CONFIGURAZIONE_MACCHINA", "Configurazione", 38 * mm, cell_style),
                ("ANOMALIE_INCLUSE", "Incl.", 15 * mm, center_style),
                ("ANOMALIE_ESCLUSE", "Escl.", 15 * mm, center_style),
                ("NOTE", "Note", 63 * mm, cell_style),
            ],
        )
        _append_pdf_section(
            "Gruppi da riesaminare",
            _review_group_table_rows(report),
            [
                ("ID_GRUPPO_REVISIONE", "ID", 18 * mm, center_style),
                ("CONCETTO PROPOSTO", "Concetto proposto", 72 * mm, cell_style),
                ("STATO_VALIDAZIONE", "Stato", 28 * mm, center_style),
                ("NUMERO DI OCCORRENZE", "Occ.", 14 * mm, center_style),
                ("MOTIVAZIONE", "Motivazione", 75 * mm, cell_style),
                ("PROPOSTA_SUDDIVISIONE", "Proposta suddivisione", 70 * mm, cell_style),
            ],
        )
        _append_pdf_section(
            "Anomalie isolate",
            report.isolated_records,
            [
                ("FILE", "File", 38 * mm, cell_style),
                ("CELLA", "Cella", 15 * mm, center_style),
                ("TESTO_ORIGINALE", "Anomalia", 110 * mm, cell_style),
                ("DATA", "Data", 22 * mm, center_style),
                ("CATEGORIA PROPOSTA", "Categoria", 42 * mm, cell_style),
                ("MOTIVO_ISOLAMENTO", "Motivo", 50 * mm, cell_style),
            ],
        )
        _append_pdf_section(
            "Anomalie senza data verificata",
            report.unverified_date_records,
            [
                ("FILE", "File", 40 * mm, cell_style),
                ("CELLA", "Cella", 15 * mm, center_style),
                ("TESTO_ORIGINALE", "Anomalia", 115 * mm, cell_style),
                ("DATA_GREZZA", "Data grezza", 30 * mm, center_style),
                ("MOTIVO", "Motivo", 52 * mm, cell_style),
                ("INCLUSA_IN_ANALISI", "Inclusa", 25 * mm, center_style),
            ],
        )
        _append_pdf_section(
            "Record esclusi",
            report.excluded_records,
            [
                ("FILE", "File", 40 * mm, cell_style),
                ("CELLA", "Cella", 15 * mm, center_style),
                ("TESTO_ORIGINALE", "Anomalia", 125 * mm, cell_style),
                ("DATA_GREZZA", "Data grezza", 32 * mm, center_style),
                ("MOTIVO_ESCLUSIONE", "Motivo esclusione", 65 * mm, cell_style),
            ],
        )

    ai_summary = str(report.metadata.get("ai_executive_summary", "") or "").strip()
    if not essential and ai_summary:
        story.extend([Spacer(1, 3 * mm), p("Sintesi tecnica AI", h2_style)])
        for line in ai_summary.splitlines():
            clean_line = line.strip()
            if clean_line:
                story.append(p(clean_line, body_style))

    if not essential and report.warnings:
        story.extend([Spacer(1, 3 * mm), p("Avvisi", h2_style)])
        for w in report.warnings[:20]:
            story.append(p(f"- {w}", body_style))

    doc.build(story, canvasmaker=_NumberedCanvas)
    return [str(out_path)]
