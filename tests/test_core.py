import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path

from openpyxl import Workbook

from collaudo_suite.analyzer.analysis import ExcelAnalyzer
from collaudo_suite.analyzer.excel_utils import (
    cell_to_indices,
    col_to_index,
    index_to_col,
)
from collaudo_suite.analyzer.models import AnalysisParams
from collaudo_suite.analyzer.similarity import UnionFind, calculate_similarity
from collaudo_suite.analyzer.text_utils import TextNormalizer
from collaudo_suite.checklist.core import (
    _map_filter_matches,
    _map_status_is_rejected,
    get_default_map_xlsx_path,
    load_map_items_for_filter,
    map_period_bounds,
    ticket_desc_sort_key,
)
from collaudo_suite.control_exchange import (
    ExternalControl,
    export_controls_json,
    export_controls_xlsx,
    import_controls,
)


class ExcelUtilsTests(unittest.TestCase):
    def test_col_conversion(self):
        self.assertEqual(col_to_index("A"), 0)
        self.assertEqual(col_to_index("AA"), 26)
        self.assertEqual(index_to_col(26), "AA")
        self.assertEqual(cell_to_indices("B14"), (13, 1))
        self.assertEqual(cell_to_indices("14"), (13, -1))


class TextNormalizerTests(unittest.TestCase):
    def test_preserves_technical_codes(self):
        norm = TextNormalizer(stemming=False).normalize("Allarme E32.0 su DM30 e filo 30F-6")
        self.assertIn("E32.0", norm.technical_codes)
        self.assertIn("DM30", norm.technical_codes)
        self.assertIn("30F-6", norm.technical_codes)


class SimilarityTests(unittest.TestCase):
    def test_union_find_connected_component(self):
        uf = UnionFind(4)
        uf.union(0, 1)
        uf.union(1, 2)
        groups = [sorted(v) for v in uf.groups().values()]
        self.assertIn([0, 1, 2], groups)

    def test_similarity_score(self):
        score = calculate_similarity(
            "allarme pressostato aria",
            "pressostato aria generale",
            {"allarme", "pressostato", "aria"},
            {"pressostato", "aria", "generale"},
            "combinato",
        )
        self.assertGreater(score, 40)


class ExchangeTests(unittest.TestCase):
    def test_export_import_roundtrip(self):
        controls = [
            ExternalControl(
                control="Verificare il sensore di livello minimo",
                original="Sensore livello minimo non intervenuto",
                machine="GENYA",
                category="Sensori",
                ticket="12345",
                occurrences=8,
                latest_date="2026-07-08",
            )
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = export_controls_xlsx(controls, Path(tmp) / "controlli.xlsx")
            loaded = import_controls(path)
        self.assertEqual(len(loaded), 1)
        self.assertEqual(loaded[0].control, controls[0].control)
        self.assertEqual(loaded[0].ticket, "12345")
        self.assertEqual(loaded[0].occurrences, 8)

    def test_csv_and_json_import(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            csv_path = tmp_path / "controlli.csv"
            csv_path.write_text(
                "CONTROLLO;MACCHINA;TICKET;OCCORRENZE\n"
                "Verificare il pressostato;TRINITY;9876;4\n",
                encoding="utf-8-sig",
            )
            csv_loaded = import_controls(csv_path)
            self.assertEqual(csv_loaded[0].machine, "TRINITY")
            self.assertEqual(csv_loaded[0].ticket, "9876")

            json_path = export_controls_json(csv_loaded, tmp_path / "controlli.json")
            json_loaded = import_controls(json_path)
            self.assertEqual(json_loaded[0].control, "Verificare il pressostato")
            self.assertEqual(json_loaded[0].occurrences, 4)

    def test_import_analyzer_summary_as_controls(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "report_analyzer.xlsx"
            workbook = Workbook()
            sheet = workbook.active
            sheet.title = "Sintesi"
            sheet.append(["CONCETTO PRINCIPALE DEL GRUPPO", "NUMERO DI OCCORRENZE", "DATA PIU RECENTE"])
            sheet.append(["Sensore non intervenuto", 6, "2026-07-08"])
            workbook.save(path)
            loaded = import_controls(path)
        self.assertEqual(loaded[0].control, "Sensore non intervenuto")
        self.assertEqual(loaded[0].occurrences, 6)


class ChecklistResourcesTests(unittest.TestCase):
    def test_bundled_map_resource_loads(self):
        map_path = get_default_map_xlsx_path()
        if map_path.exists():
            self.assertGreater(len(load_map_items_for_filter(map_path, "")), 0)


class AnalyzerEndToEndTests(unittest.TestCase):
    def test_groups_similar_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "anomalie.xlsx"
            workbook = Workbook()
            sheet = workbook.active
            sheet.title = "Punti Aperti"
            for row in range(1, 14):
                sheet.cell(row=row, column=2, value="")
            values = [
                "Mancato intervento sensore livello minimo",
                "Sensore di livello minimo non intervenuto",
                "Il sensore livello minimo non interviene",
                "Perdita raccordo pneumatico",
            ]
            for offset, value in enumerate(values, start=14):
                sheet.cell(row=offset, column=2, value=value)
                sheet.cell(row=offset, column=5, value=f"2026-07-{offset-10:02d}")
            workbook.save(path)

            report = ExcelAnalyzer().run(
                AnalysisParams(
                    files=[str(path)],
                    algorithm="combinato",
                    threshold=45,
                    min_occurrences=2,
                    start_cell="B14",
                    target_col="B",
                    date_col="E",
                    sheet_name="Punti Aperti",
                    stemming=False,
                )
            )
        self.assertTrue(report.summary)
        self.assertGreaterEqual(report.summary[0]["NUMERO DI OCCORRENZE"], 2)


class MapTicketLinkTests(unittest.TestCase):
    def test_reads_ticket_hyperlink(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "map.xlsx"
            workbook = Workbook()
            sheet = workbook.active
            sheet.title = "Data"
            sheet.append(["Commercial code", "Title", "Ticket Number"])
            sheet.append(["IGenya", "Verificare anomalia", "12345"])
            sheet["C2"].hyperlink = "https://example.invalid/ticket/12345"
            workbook.save(path)
            items = load_map_items_for_filter(path, "IGenya")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].ticket_number, "12345")
        self.assertEqual(items[0].ticket_url, "https://example.invalid/ticket/12345")

class MapTicketGeneratedLinkTests(unittest.TestCase):
    def test_builds_direct_ticket_link_from_ticket_number(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "map_without_hyperlink.xlsx"
            workbook = Workbook()
            sheet = workbook.active
            sheet.title = "Data"
            sheet.append(["Commercial code", "Title", "Ticket Number"])
            sheet.append(["IGenya", "Verificare anomalia", "12345"])
            workbook.save(path)
            items = load_map_items_for_filter(path, "IGenya")
        self.assertEqual(len(items), 1)
        self.assertEqual(
            items[0].ticket_url,
            "https://jarvis.breton.it/UI/#/ticketing/ticket/Ticket_12345",
        )


class TicketDescendingSortTests(unittest.TestCase):
    def test_numeric_ticket_numbers_are_sorted_descending(self):
        tickets = ["99", "Ticket_100", "7", "", "ABC"]
        ordered = sorted(tickets, key=ticket_desc_sort_key, reverse=True)
        self.assertEqual(ordered, ["Ticket_100", "99", "7", "ABC", ""])


class MapTemporalFilterTests(unittest.TestCase):
    @staticmethod
    def _build_map(path: Path, rows, header="Last Modify") -> None:
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "Data"
        sheet.append(["Commercial code", "Title", "Ticket Number", header])
        for row in rows:
            sheet.append(row)
        workbook.save(path)

    def test_filters_against_collaudo_date_inclusive(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "map_dates.xlsx"
            self._build_map(
                path,
                [
                    ["IGenya", "Dentro periodo", "300", datetime(2026, 7, 1, 10, 30)],
                    ["IGenya", "Sul limite", "299", datetime(2026, 6, 24, 0, 0)],
                    ["IGenya", "Troppo vecchio", "298", datetime(2026, 6, 23, 23, 59)],
                    ["IGenya", "Successivo al collaudo", "301", datetime(2026, 7, 25, 0, 0)],
                ],
            )
            items = load_map_items_for_filter(
                path,
                "IGenya",
                reference_date=date(2026, 7, 24),
                months_back=1,
            )
        self.assertEqual([item.ticket_number for item in items], ["300", "299"])

    def test_accepts_italian_string_date_header(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "map_dates_it.xlsx"
            self._build_map(
                path,
                [
                    ["GENYA", "Recente", "10", "15/04/2026"],
                    ["GENYA", "Vecchio", "9", "14/04/2026"],
                ],
                header="Data ultima modifica",
            )
            items = load_map_items_for_filter(
                path,
                "GENYA",
                reference_date="15/07/2026",
                months_back=3,
            )
        self.assertEqual([item.ticket_number for item in items], ["10"])

    def test_calendar_month_clamps_end_of_month(self):
        start, end = map_period_bounds(date(2026, 3, 31), 1)
        self.assertEqual(start, date(2026, 2, 28))
        self.assertEqual(end, date(2026, 3, 31))

    def test_commercial_code_filter_matches_inside_code(self):
        self.assertTrue(_map_filter_matches("NC300-01", "Titolo", "1", "NC300"))
        self.assertTrue(_map_filter_matches("GENYA_PRO", "Titolo", "2", "genya"))
        self.assertTrue(_map_filter_matches("Trinity-ABC", "Titolo", "3", "TRINITY"))
        self.assertTrue(_map_filter_matches("XNC300-01", "Titolo", "4", "NC300"))
        self.assertFalse(_map_filter_matches("MODEL-XYZ", "NC300 nel titolo", "5", "NC300"))

    def test_rejected_map_status_is_excluded(self):
        self.assertTrue(_map_status_is_rejected("Rifiutato"))
        self.assertTrue(_map_status_is_rejected("Rejected by customer"))
        self.assertFalse(_map_status_is_rejected("Approvato"))
        self.assertFalse(_map_status_is_rejected("Non rifiutato"))

    def test_rejected_map_rows_do_not_enter_checklist_pool(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "map_status.xlsx"
            workbook = Workbook()
            sheet = workbook.active
            sheet.title = "Data"
            sheet.append(["Commercial code", "Title", "Ticket Number", "Last Modify", "Status"])
            sheet.append(["GENYA", "Da usare", "100", datetime(2026, 7, 1), "Approvato"])
            sheet.append(["GENYA", "Da escludere", "101", datetime(2026, 7, 1), "Rifiutato"])
            workbook.save(path)
            items = load_map_items_for_filter(
                path,
                "GENYA",
                reference_date=date(2026, 7, 24),
                months_back=1,
            )
        self.assertEqual([item.ticket_number for item in items], ["100"])


    def test_recognized_date_column_without_valid_dates_is_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "map_invalid_dates.xlsx"
            self._build_map(
                path,
                [["IGenya", "Anomalia", "123", "non disponibile"]],
            )
            with self.assertRaisesRegex(ValueError, "non contiene date valide"):
                load_map_items_for_filter(
                    path,
                    "IGenya",
                    reference_date=date(2026, 7, 24),
                    months_back=1,
                )

    def test_generic_data_does_not_match_data_module(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "map_data_module.xlsx"
            workbook = Workbook()
            sheet = workbook.active
            sheet.title = "Data"
            sheet.append(["Commercial code", "Title", "Ticket Number", "Data Module"])
            sheet.append(["IGenya", "Anomalia", "123", "DM30"])
            workbook.save(path)
            with self.assertRaisesRegex(ValueError, "colonna data"):
                load_map_items_for_filter(
                    path,
                    "IGenya",
                    reference_date=date(2026, 7, 24),
                    months_back=1,
                )

    def test_missing_date_column_is_explicit_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "map_no_date.xlsx"
            workbook = Workbook()
            sheet = workbook.active
            sheet.title = "Data"
            sheet.append(["Commercial code", "Title", "Ticket Number"])
            sheet.append(["IGenya", "Anomalia", "123"])
            workbook.save(path)
            with self.assertRaisesRegex(ValueError, "colonna data"):
                load_map_items_for_filter(
                    path,
                    "IGenya",
                    reference_date=date(2026, 7, 24),
                    months_back=1,
                )


class MapCacheInvalidationTests(unittest.TestCase):
    @staticmethod
    def _write_map(path: Path, title: str, ticket: str) -> None:
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "Data"
        sheet.append(["Commercial code", "Title", "Ticket Number"])
        sheet.append(["IGenya", title, ticket])
        workbook.save(path)

    def test_reloads_map_when_same_file_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "map.xlsx"
            self._write_map(path, "Prima anomalia", "100")
            first = load_map_items_for_filter(path, "IGenya")

            self._write_map(path, "Seconda anomalia aggiornata", "101")
            second = load_map_items_for_filter(path, "IGenya")

        self.assertEqual([item.text for item in first], ["Prima anomalia"])
        self.assertEqual([item.text for item in second], ["Seconda anomalia aggiornata"])

    def test_map_row_metadata_cache_hits_and_invalidates(self):
        from collaudo_suite.checklist.core import _cached_map_row_metadata

        _cached_map_row_metadata.cache_clear()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "map_meta.xlsx"
            workbook = Workbook()
            sheet = workbook.active
            sheet.title = "Data"
            sheet.append(["Commercial code", "Title", "Ticket Number", "Last Modify"])
            sheet.append(["GENYA", "Prima anomalia", "100", datetime(2026, 7, 1)])
            sheet["C2"].hyperlink = "https://example.invalid/ticket/100"
            workbook.save(path)

            load_map_items_for_filter(path, "GENYA", reference_date=date(2026, 7, 24), months_back=1)
            hits_after_first = _cached_map_row_metadata.cache_info().hits
            load_map_items_for_filter(path, "GENYA", reference_date=date(2026, 7, 24), months_back=1)
            hits_after_second = _cached_map_row_metadata.cache_info().hits
            self.assertEqual(hits_after_second, hits_after_first + 1)

            workbook2 = Workbook()
            sheet2 = workbook2.active
            sheet2.title = "Data"
            sheet2.append(["Commercial code", "Title", "Ticket Number", "Last Modify"])
            sheet2.append(["GENYA", "Seconda anomalia diversa", "202", datetime(2026, 7, 2)])
            workbook2.save(path)

            second = load_map_items_for_filter(path, "GENYA", reference_date=date(2026, 7, 24), months_back=1)
            self.assertEqual([item.ticket_number for item in second], ["202"])


class AnalyzerCohesionAndLoaderTests(unittest.TestCase):
    def test_clustering_populates_technical_codes_and_splits_chaining_outliers(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "chain.xlsx"
            workbook = Workbook()
            sheet = workbook.active
            sheet.title = "Punti Aperti"
            # Extra unrelated columns to also exercise usecols pruning
            sheet.append(["ColA", "Anomalia", "ColC", "ColD", "Data", "Extra"])
            rows = [
                ("Allarme E32.0 blocco pressione pompa idraulica", "2026-07-01"),
                ("Allarme E32.0 pressione pompa idraulica bassa", "2026-07-02"),
                ("Pressione pompa idraulica sensore temperatura mandrino", "2026-07-03"),
                ("Sensore temperatura mandrino allarme termico motore", "2026-07-04"),
            ]
            for offset, (text, dt) in enumerate(rows, start=2):
                sheet.cell(row=offset, column=1, value=f"IGN-{offset}")
                sheet.cell(row=offset, column=2, value=text)
                sheet.cell(row=offset, column=5, value=dt)
                sheet.cell(row=offset, column=6, value="unused column")
            workbook.save(path)

            report = ExcelAnalyzer().run(
                AnalysisParams(
                    files=[str(path)],
                    algorithm="combinato",
                    threshold=45,
                    min_occurrences=2,
                    start_cell="B2",
                    target_col="B",
                    date_col="E",
                    sheet_name="Punti Aperti",
                    stemming=False,
                )
            )
        self.assertTrue(report.summary)
        self.assertIn("CODICI_TECNICI", report.summary[0])
        self.assertIn("E32.0", report.summary[0]["CODICI_TECNICI"])
        # Outlier chained only via bridge item should not pollute group with near-zero similarity to medoid
        group_texts = [row["TESTO_ORIGINALE"] for row in report.detail if row["ID_GRUPPO"] == 1]
        self.assertNotIn("Sensore temperatura mandrino allarme termico motore", group_texts)

    def test_loader_usecols_missing_date_and_cached_dates(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "mixed_dates.xlsx"
            workbook = Workbook()
            sheet = workbook.active
            sheet.title = "Punti Aperti"
            sheet.append(["Unused", "Testo", "Unused2", "Data"])
            # Duplicate dates + invalid date; target col=B (idx 1), date col=D (idx 3)
            for idx, (text, dt) in enumerate(
                [
                    ("Valvola bloccata", "10/07/2026"),
                    ("Valvola bloccata bis", "10/07/2026"),
                    ("Valvola senza data", "n/d"),
                ],
                start=2,
            ):
                sheet.cell(row=idx, column=2, value=text)
                sheet.cell(row=idx, column=4, value=dt)
            workbook.save(path)

            report = ExcelAnalyzer().run(
                AnalysisParams(
                    files=[str(path)],
                    algorithm="combinato",
                    keyword="valvola",
                    keyword_threshold=60,
                    period_months=0,
                    start_cell="B2",
                    target_col="B",
                    date_col="D",
                    sheet_name="Punti Aperti",
                    stemming=False,
                )
            )
            self.assertEqual(len(report.summary), 3)
            self.assertTrue(any("date non interpretabili" in w for w in report.warnings))

            # Also verify warning when date column does not exist in sheet
            report_no_date = ExcelAnalyzer().run(
                AnalysisParams(
                    files=[str(path)],
                    algorithm="combinato",
                    keyword="valvola",
                    keyword_threshold=60,
                    period_months=0,
                    start_cell="B2",
                    target_col="B",
                    date_col="Z",
                    sheet_name="Punti Aperti",
                    stemming=False,
                )
            )
            self.assertEqual(len(report_no_date.summary), 3)
            self.assertTrue(any("Colonna data Z assente" in w for w in report_no_date.warnings))


class OptimizationRegressionTests(unittest.TestCase):
    def test_sparse_map_xlsx_keeps_hyperlinks_and_dates_aligned(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sparse_map.xlsx"
            workbook = Workbook()
            sheet = workbook.active
            sheet.title = "data"  # case-insensitive sheet matching
            sheet["A1"] = "Commercial code"
            sheet["B1"] = "Sottotitolo"
            sheet["C1"] = "Title"
            sheet["D1"] = "Ticket Status"
            sheet["E1"] = "Ticket"
            sheet["F1"] = "Last Modify"
            # Leave rows 2..4 completely untouched so Excel XML omits them
            sheet["A5"] = "-GENYA-"
            sheet["B5"] = "Sottotitolo ignorato"
            sheet["C5"] = "- Verificare serraggio viti"
            sheet["D5"] = "Approvato"
            sheet["E5"] = "555"
            sheet["E5"].hyperlink = "https://example.invalid/t/555"
            sheet["F5"] = datetime(2026, 7, 10)

            sheet["A6"] = "-GENYA-"
            sheet["B6"] = "Altro"
            sheet["C6"] = "Controllo link insicuro"
            sheet["D6"] = "Approvato"
            sheet["E6"] = "556"
            sheet["E6"].hyperlink = "javascript:alert(1)"
            sheet["F6"] = datetime(2026, 7, 11)
            workbook.save(path)

            items = load_map_items_for_filter(
                path,
                "-GENYA-",
                reference_date=date(2026, 7, 24),
                months_back=1,
            )

        self.assertEqual([item.ticket_number for item in items], ["555", "556"])
        by_ticket = {item.ticket_number: item for item in items}
        self.assertEqual(by_ticket["555"].text, "Verificare serraggio viti")
        self.assertEqual(by_ticket["555"].ticket_url, "https://example.invalid/t/555")
        # Unsafe javascript: hyperlink stripped -> falls back to safe JARVIS URL
        self.assertEqual(by_ticket["556"].ticket_url, "https://jarvis.breton.it/UI/#/ticketing/ticket/Ticket_556")

    def test_loader_keeps_rows_when_date_column_missing_even_with_active_period_and_parses_excel_serials(self):
        from datetime import timedelta

        today = date.today()
        excel_serial_today = (today - date(1899, 12, 30)).days

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "serial_dates.xlsx"
            workbook = Workbook()
            sheet = workbook.active
            sheet.title = "Punti Aperti"
            sheet.append(["ColA", "Anomalia", "DataSeriale"])
            sheet.append(["1", "Sensore velocità mandrino", excel_serial_today])
            sheet.append(["2", "Sensore velocità mandrino anomalo", (today - timedelta(days=2) - date(1899, 12, 30)).days])
            workbook.save(path)

            # 1) Numeric Excel serials parsed as real dates (not 1970 nanoseconds)
            report_serial = ExcelAnalyzer().run(
                AnalysisParams(
                    files=[str(path)],
                    algorithm="combinato",
                    threshold=45,
                    min_occurrences=2,
                    period_months=1,
                    start_cell="B2",
                    target_col="B",
                    date_col="C",
                    sheet_name="Punti Aperti",
                    stemming=False,
                )
            )
            self.assertEqual(len(report_serial.detail), 2)
            self.assertIn(today.isoformat(), {r["DATA"] for r in report_serial.detail})

            # 2) Missing date_col Z with period_months=12 excludes unverified-date rows from period stats and traces them (§8)
            report_missing_date = ExcelAnalyzer().run(
                AnalysisParams(
                    files=[str(path)],
                    algorithm="combinato",
                    threshold=45,
                    min_occurrences=2,
                    period_months=12,
                    start_cell="B2",
                    target_col="B",
                    date_col="Z",
                    sheet_name="Punti Aperti",
                    stemming=False,
                )
            )
            self.assertEqual(len(report_missing_date.detail), 0)
            self.assertEqual(len(report_missing_date.unverified_date_records), 2)
            self.assertEqual(len(report_missing_date.excluded_records), 2)
            self.assertEqual(report_missing_date.metadata["excluded_missing_date_col"], 2)

    def test_italian_accents_semantic_guards_and_cluster_seeding(self):
        import numpy as np

        from collaudo_suite.analyzer.excel_utils import force_extension
        from collaudo_suite.analyzer.semantic import cluster, compatible

        norm = TextNormalizer(stemming=False, use_nltk=False).normalize("Velocità più bassa già segnalata")
        self.assertIn("velocità", norm.tokens)
        self.assertNotIn("più", norm.tokens)
        self.assertNotIn("già", norm.tokens)

        self.assertFalse(compatible("Scheda collaudo strumenti elettrici", "Scheda collaudo strumenti meccanici"))
        self.assertTrue(compatible("Allarme con override > 10,5", "Allarme con override > 10.5"))

        # Confirmed pair (0, 1) conflicts on alarm numbers -> must NOT trap item 0 from clustering with item 2
        texts = ["allarme 1001 pompa", "allarme 2002 pompa", "allarme 1001 pompa bis"]
        vectors = np.array(
            [
                [1.0, 0.0, 0.0],
                [1.0, 0.0, 0.0],
                [1.0, 0.0, 0.0],
            ],
            dtype=np.float32,
        )
        decisions = {("allarme 1001 pompa", "allarme 2002 pompa"): 1}
        groups, _, _ = cluster(texts, vectors, threshold=75, minimum=2, decisions=decisions, originals=texts)
        self.assertEqual(len(groups), 1)
        member_indices = sorted(idx for idx, _ in groups[0][1])
        self.assertEqual(member_indices, [0, 2])

        self.assertTrue(force_extension("report.2026.01", ".xlsx").endswith("report.2026.01.xlsx"))

    def test_cp1252_csv_import_and_illegal_xml_export(self):
        with tempfile.TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / "legacy_cp1252.csv"
            csv_path.write_bytes("CONTROLLO;MACCHINA\r\nVerificare velocità mandrino;GENYA\r\n".encode("cp1252"))
            loaded = import_controls(csv_path)
            self.assertEqual(len(loaded), 1)
            self.assertEqual(loaded[0].control, "Verificare velocità mandrino")

            dirty = [ExternalControl(control="Controllo\x00 sporco\x07 XML", machine="GENYA")]
            xlsx_path = export_controls_xlsx(dirty, Path(tmp) / "clean.xlsx")
            reloaded = import_controls(xlsx_path)
            self.assertEqual(reloaded[0].control, "Controllo sporco XML")

    def test_numeric_and_technical_code_differences_are_not_merged(self):
        from collaudo_suite.analyzer.text_utils import numerically_compatible

        self.assertFalse(numerically_compatible("Allarme 102 pompa olio", "Allarme 103 pompa olio"))
        self.assertFalse(numerically_compatible("Errore E32.0 blocco mandrino", "Errore E32.1 blocco mandrino"))
        self.assertFalse(numerically_compatible("Sensore 1 non risponde", "Sensore 2 non risponde"))
        self.assertTrue(numerically_compatible("Allarme con override > 10,5", "Allarme con override > 10.5"))

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "numbered_rows.xlsx"
            workbook = Workbook()
            sheet = workbook.active
            sheet.title = "Punti Aperti"
            sheet.append(["ColA", "Anomalia"])
            for offset, text in enumerate(
                [
                    "Sensore 1 non risponde",
                    "Sensore 2 non risponde",
                    "Errore E32.0 mandrino",
                    "Errore E32.1 mandrino",
                    "Perdita olio raccordo idraulico",
                    "Perdita olio sul raccordo idraulico",
                ],
                start=2,
            ):
                sheet.cell(row=offset, column=2, value=text)
            workbook.save(path)

            report = ExcelAnalyzer().run(
                AnalysisParams(
                    files=[str(path)],
                    algorithm="combinato",
                    threshold=50,
                    min_occurrences=2,
                    period_months=0,
                    start_cell="B2",
                    target_col="B",
                    date_col="Z",
                    sheet_name="Punti Aperti",
                    stemming=False,
                )
            )
        self.assertEqual(len(report.summary), 1)
        self.assertIn("olio", report.summary[0]["CONCETTO PRINCIPALE DEL GRUPPO"].lower())

    def test_checklist_export_pdf_generates_valid_pdf_with_unicode_and_links(self):
        from collaudo_suite.checklist.core import ChecklistRecord, export_pdf

        with tempfile.TemporaryDirectory() as tmp:
            out_pdf = Path(tmp) / "checklist_out.pdf"
            records = [
                ChecklistRecord(
                    text="Verificare pressione ≥ 5 bar e flusso → OK",
                    source="MAP",
                    kind="MAP",
                    result="Pass",
                    note="Misura rilevata: 5,2 bar ✓",
                    ticket_number="12345",
                    ticket_url="https://example.invalid/ticket/12345",
                ),
                ChecklistRecord(
                    text="Controllo barriera di sicurezza",
                    source="Analyzer",
                    kind="ANALYZER",
                    result="No pass",
                    note="Ripristino necessario Δt > 2s",
                ),
            ]
            result_path = export_pdf(
                records,
                out_pdf,
                header_info={
                    "collaudatore": "Mario Rossi",
                    "reparto": "Collaudo Finale",
                    "data": "03/12/2026",
                    "numero_commessa": "C-2026-01",
                },
            )
            payload = result_path.read_bytes()
        self.assertTrue(payload.startswith(b"%PDF"))
        self.assertGreater(len(payload), 2500)


if __name__ == "__main__":
    unittest.main()

