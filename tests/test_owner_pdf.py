"""Test unitari per colonna responsabile (J), riga di partenza 13/14 e report PDF essenziale."""
from __future__ import annotations

import os
from pathlib import Path

from openpyxl import Workbook, load_workbook

from collaudo_suite.analyzer.analysis import ExcelAnalyzer
from collaudo_suite.analyzer.exporters import export_report
from collaudo_suite.analyzer.models import AnalysisParams, AnalysisReport, RowRecord

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def _extract_pdf_text(pdf_path: Path) -> str:
    from PySide6.QtCore import QCoreApplication
    from PySide6.QtPdf import QPdfDocument
    from PySide6.QtWidgets import QApplication

    _app = QCoreApplication.instance() or QApplication([])
    doc = QPdfDocument()
    status = doc.load(str(pdf_path))
    assert status == QPdfDocument.Error.None_, f"Errore apertura PDF: {status}"
    try:
        pages = [doc.getAllText(i).text() for i in range(doc.pageCount())]
    finally:
        doc.close()
    return "\n".join(pages)


def _create_sheet_rows(
    path: Path,
    *,
    start_row: int,
    rows: list[tuple[str, str, str | None]],
    include_owner_col: bool = True,
    header_owner: str | None = "Responsabile",
) -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = "Punti Aperti"
    # Popola l'intestazione sopra la riga di partenza (riga 12) per verificare assenza di sfasamenti.
    ws.cell(12, 2, "Descrizione anomalia")
    ws.cell(12, 5, "Data")
    if include_owner_col and header_owner is not None:
        ws.cell(12, 10, header_owner)
    if start_row > 13:
        ws.cell(13, 2, "")
        ws.cell(13, 10, "Intestazione ignorata" if include_owner_col else None)

    for offset, (text, dt, owner) in enumerate(rows):
        excel_row = start_row + offset
        ws.cell(excel_row, 2, text)
        ws.cell(excel_row, 5, dt)
        if include_owner_col and owner is not None:
            ws.cell(excel_row, 10, owner)
    wb.save(path)


def test_row_13_and_14_alignment_and_owner_min_row(tmp_path: Path) -> None:
    file_13 = tmp_path / "inizio_13.xlsx"
    file_14 = tmp_path / "inizio_14.xlsx"
    _create_sheet_rows(
        file_13,
        start_row=13,
        rows=[
            ("Perdita olio circuito idraulico", "2026-07-01", "  Mario Rossi  "),
            ("Perdita olio sul circuito idraulico", "2026-07-03", "Luigi Bianchi"),
        ],
    )
    _create_sheet_rows(
        file_14,
        start_row=14,
        rows=[
            ("Perdita olio circuito idraulico mandrino", "2026-07-05", "Mario Rossi"),
            ("Sensore pressione olio guasto", "2026-07-06", "Anna Verdi"),
        ],
    )

    rep_13 = ExcelAnalyzer().run(
        AnalysisParams(
            files=[str(file_13)],
            algorithm="combinato",
            threshold=45,
            min_occurrences=2,
            period_months=0,
            start_cell="B13",
            target_col="B",
            date_col="E",
            owner_col="J",
            stemming=False,
        )
    )
    assert len(rep_13.detail) == 2
    by_row_13 = {r["RIGA"]: r["RESPONSABILE"] for r in rep_13.detail}
    assert by_row_13 == {13: "Mario Rossi", 14: "Luigi Bianchi"}
    assert rep_13.summary[0]["RESPONSABILE"] == "Luigi Bianchi (1), Mario Rossi (1)"

    rep_14 = ExcelAnalyzer().run(
        AnalysisParams(
            files=[str(file_14)],
            algorithm="combinato",
            threshold=45,
            min_occurrences=1,
            period_months=0,
            start_cell="B14",
            target_col="B",
            date_col="E",
            owner_col="J",
            stemming=False,
        )
    )
    by_row_14 = {r["RIGA"]: r["RESPONSABILE"] for r in rep_14.detail}
    assert by_row_14 == {14: "Mario Rossi", 15: "Anna Verdi"}

    # Con start_cell sotto la soglia minima (13), le righe < 13 ignorano J e non falsano l'allineamento delle righe >= 13.
    wb = Workbook()
    ws = wb.active
    ws.title = "Punti Aperti"
    ws.cell(11, 2, "Perdita olio prova anomalia")
    ws.cell(11, 10, "Header da ignorare")
    ws.cell(13, 2, "Perdita olio prova anomalia bis")
    ws.cell(13, 10, "Mario Rossi")
    p_threshold = tmp_path / "soglia_minima.xlsx"
    wb.save(p_threshold)

    rep_thr = ExcelAnalyzer().run(
        AnalysisParams(
            files=[str(p_threshold)],
            algorithm="combinato",
            threshold=45,
            min_occurrences=2,
            period_months=0,
            start_cell="B11",
            target_col="B",
            date_col="Z",
            owner_col="J",
            owner_min_row=13,
            stemming=False,
        )
    )
    by_row_thr = {r["RIGA"]: r["RESPONSABILE"] for r in rep_thr.detail}
    assert by_row_thr == {11: "N/D", 13: "Mario Rossi"}
    assert rep_thr.summary[0]["RESPONSABILE"] == "Mario Rossi"


def test_missing_or_empty_owner_column_warns_without_blocking(tmp_path: Path) -> None:
    missing_col_file = tmp_path / "senza_j.xlsx"
    _create_sheet_rows(
        missing_col_file,
        start_row=14,
        include_owner_col=False,
        rows=[
            ("Valvola pneumatica bloccata", "2026-07-10", None),
            ("Valvola pneumatica non risponde", "2026-07-11", None),
        ],
    )
    rep_missing = ExcelAnalyzer().run(
        AnalysisParams(
            files=[str(missing_col_file)],
            algorithm="combinato",
            threshold=40,
            min_occurrences=2,
            period_months=0,
            start_cell="B14",
            target_col="B",
            date_col="E",
            owner_col="J",
            stemming=False,
        )
    )
    assert len(rep_missing.summary) == 1
    assert rep_missing.summary[0]["RESPONSABILE"] == "N/D"
    assert all(r["RESPONSABILE"] == "N/D" for r in rep_missing.detail)
    assert any("Colonna responsabile J assente" in w for w in rep_missing.warnings)

    empty_col_file = tmp_path / "j_vuota.xlsx"
    _create_sheet_rows(
        empty_col_file,
        start_row=13,
        include_owner_col=True,
        rows=[
            ("Pressostato aria guasto", "2026-07-10", "   "),
            ("Pressostato aria difettoso", "2026-07-11", None),
        ],
    )
    rep_empty = ExcelAnalyzer().run(
        AnalysisParams(
            files=[str(empty_col_file)],
            algorithm="combinato",
            threshold=40,
            min_occurrences=2,
            period_months=0,
            start_cell="B13",
            target_col="B",
            date_col="E",
            owner_col="J",
            stemming=False,
        )
    )
    assert len(rep_empty.summary) == 1
    assert rep_empty.summary[0]["RESPONSABILE"] == "N/D"
    assert not any("Colonna responsabile" in w for w in rep_empty.warnings)


def test_owner_aggregation_single_multiple_and_exports(tmp_path: Path) -> None:
    assert ExcelAnalyzer._aggregate_owners([]) == "N/D"
    base_kwargs = dict(
        file_path="f.xlsx",
        file_name="f.xlsx",
        sheet="Punti Aperti",
        row_index=13,
        excel_row=14,
        target_col_index=1,
        cell="B14",
        original_text="x",
        normalized_text="x",
    )
    single_recs = [RowRecord(**base_kwargs, owner="Mario Rossi"), RowRecord(**base_kwargs, owner="Mario Rossi"), RowRecord(**base_kwargs, owner="")]
    assert ExcelAnalyzer._aggregate_owners(single_recs) == "Mario Rossi"

    multi_recs = [
        RowRecord(**base_kwargs, owner="Luigi Bianchi"),
        RowRecord(**base_kwargs, owner="Mario Rossi"),
        RowRecord(**base_kwargs, owner="Mario Rossi"),
        RowRecord(**base_kwargs, owner="Mario Rossi"),
        RowRecord(**base_kwargs, owner=""),
        RowRecord(**base_kwargs, owner="Anna Verdi"),
    ]
    assert ExcelAnalyzer._aggregate_owners(multi_recs) == "Mario Rossi (3), Anna Verdi (1), Luigi Bianchi (1)"

    path = tmp_path / "multi_owner.xlsx"
    _create_sheet_rows(
        path,
        start_row=14,
        rows=[
            ("Perdita olio centralina idraulica", "2026-07-01", "Mario Rossi"),
            ("Perdita olio su centralina idraulica", "2026-07-02", "Mario Rossi"),
            ("Perdita olio dalla centralina idraulica", "2026-07-03", "Mario Rossi"),
            ("Perdita olio lato centralina idraulica", "2026-07-04", "Luigi Bianchi"),
            ("Emergenza non funzionante riparo", "2026-07-05", "Anna Verdi"),
        ],
    )
    report = ExcelAnalyzer().run(
        AnalysisParams(
            files=[str(path)],
            algorithm="combinato",
            threshold=45,
            min_occurrences=2,
            period_months=0,
            start_cell="B14",
            target_col="B",
            date_col="E",
            owner_col="J",
            stemming=False,
        )
    )
    assert len(report.summary) == 1
    assert report.summary[0]["RESPONSABILE"] == "Mario Rossi (3), Luigi Bianchi (1)"
    assert "CATEGORIA PROPOSTA" in report.summary[0]
    assert "PRIORITA PROPOSTA" in report.summary[0]

    xlsx_out = tmp_path / "report.xlsx"
    export_report(report, str(xlsx_out), "Excel (*.xlsx)")
    wb = load_workbook(xlsx_out, read_only=True)
    try:
        headers = [cell.value for cell in next(wb["Sintesi"].iter_rows(min_row=1, max_row=1))]
        assert "RESPONSABILE" in headers
    finally:
        wb.close()


def test_pdf_standard_and_essential_four_columns_wrapping(tmp_path: Path) -> None:
    many_owners = (
        "Mario Rossi (5), Luigi Bianchi (3), Anna Verdi (2), "
        "Giuseppe Neri-Gialli (2), Elena Conti (1), Marco Esposito (1)"
    )
    report = AnalysisReport(
        mode="no_keywords",
        summary=[
            {
                "ID_GRUPPO": 1,
                "CONCETTO PRINCIPALE DEL GRUPPO": "Perdita olio su centralina idraulica principale lato mandrino con allarme pressione",
                "CONCETTO BREVE": "Perdita olio centralina",
                "NUMERO DI OCCORRENZE": 14,
                "FILE COINVOLTI": 4,
                "INCIDENZA FILE (%)": 100.0,
                "DATA PIU RECENTE": "2026-07-15",
                "RESPONSABILE": many_owners,
                "CATEGORIA PROPOSTA": "Idraulica",
                "PRIORITA PROPOSTA": "Da verificare",
                "CODICI_TECNICI": "E32.0",
            },
            {
                "ID_GRUPPO": 2,
                "CONCETTO PRINCIPALE DEL GRUPPO": "Sensore livello minimo",
                "CONCETTO BREVE": "Sensore livello",
                "NUMERO DI OCCORRENZE": 3,
                "FILE COINVOLTI": 2,
                "INCIDENZA FILE (%)": 50.0,
                "DATA PIU RECENTE": "2026-07-10",
                "RESPONSABILE": "",
                "CATEGORIA PROPOSTA": "Sensori",
                "PRIORITA PROPOSTA": "Non determinata",
                "CODICI_TECNICI": "",
            },
        ],
        screening_rows=[
            {
                "PRIORITA PROPOSTA": "Prioritaria",
                "CATEGORIA PROPOSTA": "Sicurezza",
                "TESTO_ORIGINALE": "Emergenza non funzionante",
                "EVIDENZA PRIORITA": "Emergenza",
                "FILE": "a.xlsx",
                "CELLA": "B14",
            }
        ],
        metadata={"created_at": "2026-12-04 13:30:00", "files_count": 4, "records_read": 17, "groups": 2},
    )

    std_pdf = tmp_path / "standard.pdf"
    export_report(report, str(std_pdf), "PDF (*.pdf)")
    assert std_pdf.read_bytes().startswith(b"%PDF")
    std_text = " ".join(_extract_pdf_text(std_pdf).split())
    assert "RESPONSABILE" in std_text
    assert "Mario Rossi (5)" in std_text
    assert "Marco Esposito (1)" in std_text
    assert "Da riesaminare" in std_text

    ess_pdf = tmp_path / "essenziale.pdf"
    export_report(report, str(ess_pdf), "PDF essenziale (*.pdf)")
    assert ess_pdf.read_bytes().startswith(b"%PDF")
    ess_raw = _extract_pdf_text(ess_pdf)
    ess_text = " ".join(ess_raw.split())
    assert "Concetto principale gruppo" in ess_text
    assert "Occorrenze" in ess_text
    assert "Data più recente" in ess_text
    assert "Responsabile" in ess_text
    assert many_owners in ess_text
    assert "N/D" in ess_text
    assert "Da riesaminare" not in ess_text

    # Verifica anche attivazione tramite report.metadata senza filtro esplicito.
    meta_report = AnalysisReport(
        mode="no_keywords",
        summary=report.summary,
        screening_rows=report.screening_rows,
        metadata={**report.metadata, "pdf_mode": "essential"},
    )
    meta_pdf = tmp_path / "meta_essenziale.pdf"
    export_report(meta_report, str(meta_pdf), "PDF (*.pdf)")
    meta_text = " ".join(_extract_pdf_text(meta_pdf).split())
    assert "Concetto principale gruppo" in meta_text
    assert many_owners in meta_text
    assert "Da riesaminare" not in meta_text


def test_essential_four_columns_across_all_formats(tmp_path: Path) -> None:
    import csv

    from docx import Document

    expected_headers = [
        "Concetto principale gruppo",
        "Occorrenze",
        "Data più recente",
        "Responsabile",
    ]
    report = AnalysisReport(
        mode="no_keywords",
        summary=[
            {
                "ID_GRUPPO": 1,
                "CONCETTO PRINCIPALE DEL GRUPPO": "Perdita olio centralina",
                "CONCETTO BREVE": "Perdita olio",
                "NUMERO DI OCCORRENZE": 4,
                "FILE COINVOLTI": 2,
                "INCIDENZA FILE (%)": 100.0,
                "DATA PIU RECENTE": "2026-07-15",
                "RESPONSABILE": "Mario Rossi (3), Luigi Bianchi (1)",
                "CATEGORIA PROPOSTA": "Idraulica",
                "PRIORITA PROPOSTA": "Da verificare",
                "CODICI_TECNICI": "E32.0",
            },
            {
                "ID_GRUPPO": 2,
                "CONCETTO PRINCIPALE DEL GRUPPO": "Sensore pressione guasto",
                "CONCETTO BREVE": "Sensore pressione",
                "NUMERO DI OCCORRENZE": 2,
                "FILE COINVOLTI": 1,
                "INCIDENZA FILE (%)": 50.0,
                "DATA PIU RECENTE": "",
                "RESPONSABILE": "",
                "CATEGORIA PROPOSTA": "Sensori",
                "PRIORITA PROPOSTA": "Non determinata",
                "CODICI_TECNICI": "",
            },
        ],
        detail=[{"ID_GRUPPO": 1, "FILE": "a.xlsx"}],
        screening_rows=[{"PRIORITA PROPOSTA": "Prioritaria", "TESTO_ORIGINALE": "Emergenza"}],
        metadata={"created_at": "2026-12-04 13:40:00", "files_count": 2, "records_read": 6, "groups": 2},
    )

    xlsx_out = tmp_path / "essenziale.xlsx"
    export_report(report, str(xlsx_out), "Excel essenziale (*.xlsx)")
    wb = load_workbook(xlsx_out, read_only=True)
    try:
        assert wb.sheetnames == ["Sintesi"]
        rows = list(wb["Sintesi"].iter_rows(values_only=True))
        assert list(rows[0]) == expected_headers
        assert list(rows[1]) == ["Perdita olio centralina", 4, "2026-07-15", "Mario Rossi (3), Luigi Bianchi (1)"]
        assert list(rows[2]) == ["Sensore pressione guasto", 2, "N/D", "N/D"]
    finally:
        wb.close()

    csv_out = tmp_path / "essenziale.csv"
    saved_csv = export_report(report, str(csv_out), "CSV essenziale (*.csv)")
    assert saved_csv == [str(csv_out)]
    with open(csv_out, encoding="utf-8-sig", newline="") as handle:
        csv_rows = list(csv.reader(handle))
    assert csv_rows[0] == expected_headers
    assert csv_rows[1] == ["Perdita olio centralina", "4", "2026-07-15", "Mario Rossi (3), Luigi Bianchi (1)"]
    assert csv_rows[2] == ["Sensore pressione guasto", "2", "N/D", "N/D"]

    docx_out = tmp_path / "essenziale.docx"
    export_report(report, str(docx_out), "Word essenziale (*.docx)")
    word_doc = Document(docx_out)
    assert len(word_doc.tables) == 1
    assert len(word_doc.inline_shapes) == 0
    table = word_doc.tables[0]
    assert [cell.text for cell in table.rows[0].cells] == expected_headers
    assert [cell.text for cell in table.rows[1].cells] == [
        "Perdita olio centralina",
        "4",
        "2026-07-15",
        "Mario Rossi (3), Luigi Bianchi (1)",
    ]

    txt_out = tmp_path / "essenziale.txt"
    export_report(report, str(txt_out), "Text essenziale (*.txt)")
    txt_content = txt_out.read_text(encoding="utf-8")
    assert "Concetto principale gruppo: Perdita olio centralina" in txt_content
    assert "Responsabile: Mario Rossi (3), Luigi Bianchi (1)" in txt_content
    assert "DETTAGLIO" not in txt_content
    assert "DA RIESAMINARE" not in txt_content

