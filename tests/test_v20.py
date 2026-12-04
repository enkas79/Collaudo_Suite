"""Regression tests for classification and 2.0 report contracts."""
import json

import numpy as np
import pytest
from openpyxl import Workbook, load_workbook

from collaudo_suite.analyzer.analysis import ExcelAnalyzer
from collaudo_suite.analyzer.classification import ClassificationRules
from collaudo_suite.analyzer.exporters import export_report
from collaudo_suite.analyzer.models import AnalysisParams
from collaudo_suite.analyzer.semantic import TechnicalDictionary


def test_rule_classification_and_aggregation():
    rules = ClassificationRules()
    hi = rules.classify('Emergenza non funzionante e movimento non comandato')
    assert 'Sicurezza' in hi['CATEGORIA PROPOSTA']
    assert 'PRIORITA PROPOSTA' not in hi
    assert 'EVIDENZA PRIORITA' not in hi
    normal = rules.classify('Planarita flangia fuori tolleranza')
    aggregated = rules.aggregate([hi, normal])
    assert 'PRIORITA PROPOSTA' not in aggregated
    assert 'Geometria / metrologia' in aggregated['CATEGORIA PROPOSTA']
    assert 'Sicurezza' in aggregated['CATEGORIA PROPOSTA']
    assert rules.classify('Descrizione non riconosciuta')['CATEGORIA PROPOSTA'] == 'Non classificata'
    assert 'Visione / laser' in rules.classify('Fotocamera non riconosce bollino su lastra acquisita')['CATEGORIA PROPOSTA']
    assert 'Meccanica' in rules.classify('Vite spalla bancale allentata')['CATEGORIA PROPOSTA']
    assert 'Software / CNC' in rules.classify('Tastatore DM30 asse X in errore')['CATEGORIA PROPOSTA']
    assert 'Documentazione' in rules.classify('Etichetta e modulo CM12 incompleti')['CATEGORIA PROPOSTA']


def test_custom_rules_and_validation(tmp_path):
    path = tmp_path / 'regole.json'
    path.write_text(json.dumps({'schema': 1, 'categorie': [{'categoria': 'Test', 'pattern': 'XYZ'}]}))
    custom = ClassificationRules(path)
    assert custom.classify('xyz')['CATEGORIA PROPOSTA'] == 'Test'
    assert 'PRIORITA PROPOSTA' not in custom.classify('xyz')
    path.write_text(json.dumps({'schema': 2, 'categorie': []}))
    with pytest.raises(ValueError, match='Schema'):
        ClassificationRules(path)
    path.write_text(json.dumps({'schema': 1, 'categorie': [{'categoria': '', 'pattern': 'XYZ'}]}))
    with pytest.raises(ValueError, match='Regola di classificazione vuota'):
        ClassificationRules(path)


def workbook(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    wb = Workbook(); ws = wb.active; ws.title = 'Punti Aperti'
    for i, t in enumerate(rows, 14): ws.cell(i, 2, t)
    wb.save(path)


@pytest.fixture
def stub_encoder(monkeypatch):
    from collaudo_suite.analyzer import semantic
    class Encoder:
        tokenizer_sha256 = 'test'
        model_sha256 = 'test'
        def __init__(self, _): pass
        def encode(self, texts, *args):
            # Three mutually orthogonal classes, no model claims.
            return np.array([[1,0,0] if 'connettori' in t else [0,1,0] if 'emergenza' in t else [0,0,1] for t in texts], dtype=np.float32)
    monkeypatch.setattr(semantic, 'LocalEncoder', Encoder)


def test_end_to_end_singletons_and_export(tmp_path, stub_encoder):
    a=tmp_path/'a'/'giornale.xlsx'; b=tmp_path/'b'/'giornale.xlsx'
    workbook(a,['Conettori da verificare','Emergenza non funzionante'])
    workbook(b,['Connettori da verificare','Soffietto danneggiato'])
    d=tmp_path/'d.csv'; d.write_text('termine;variante;stato\nconnettori;conettori;validato\n', encoding='utf-8')
    params=AnalysisParams(files=[str(a),str(b)], period_months=0, dictionary_path=str(d), use_memory=False)
    report=ExcelAnalyzer().run(params)
    assert report.metadata['dictionary_rows_changed'] == 1
    assert report.metadata['records_read'] == 4
    assert report.summary[0]['NUMERO DI OCCORRENZE'] == 2
    assert report.summary[0]['FILE COINVOLTI'] == 2
    assert report.summary[0]['INCIDENZA FILE (%)'] == 100
    assert 'PRIORITA PROPOSTA' not in report.summary[0]
    assert not hasattr(report, 'screening_rows')
    assert len({row['PERCORSO_FILE'] for row in report.detail}) == 2
    xlsx=tmp_path/'report.xlsx'; export_report(report, str(xlsx), 'Excel')
    wb=load_workbook(xlsx, read_only=True)
    assert 'Da riesaminare' not in wb.sheetnames
    assert 'Grafico' in wb.sheetnames
    assert wb['Metadati'].max_column == 3
    wb.close()

    docx_path=tmp_path/'report.docx'; export_report(report, str(docx_path), 'Word')
    from docx import Document
    word_doc = Document(docx_path)
    assert len(word_doc.tables) >= 3
    assert len(word_doc.inline_shapes) >= 1

    pdf_path=tmp_path/'report.pdf'; export_report(report, str(pdf_path), 'PDF')
    assert pdf_path.read_bytes().startswith(b'%PDF')

    outputs=export_report(report,str(tmp_path/'report.csv'),'CSV')
    assert not any(p.endswith('_da_riesaminare.csv') for p in outputs)
    # Keyword must not surface unrelated ungrouped rows.
    params.keyword='connettori da verificare'
    report=ExcelAnalyzer().run(params)
    assert len(report.detail)==2


def test_single_record_below_minimum_produces_no_groups(tmp_path, stub_encoder):
    p=tmp_path/'giornale.xlsx'; workbook(p,['Emergenza non funzionante'])
    report=ExcelAnalyzer().run(AnalysisParams(files=[str(p)], period_months=0, use_memory=False, min_occurrences=2))
    assert not report.summary and not report.detail and not report.has_results


def test_bundle_uses_existing_dictionary_and_rules():
    d=TechnicalDictionary()
    assert d.total_rows==156 and len(d.aliases)==153
    assert ClassificationRules().path.is_file()
