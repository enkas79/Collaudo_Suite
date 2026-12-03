import numpy as np
import pytest
from openpyxl import Workbook, load_workbook

from collaudo_suite.analyzer.analysis import ExcelAnalyzer
from collaudo_suite.analyzer.exporters import export_report
from collaudo_suite.analyzer.memory import AssociationMemory, pair
from collaudo_suite.analyzer.models import AnalysisParams
from collaudo_suite.analyzer.semantic import (
    SEED,
    TechnicalDictionary,
    cluster,
    compatible,
)


def memberships(result):
    return {frozenset(i for i, _ in members) for _, members in result}


def test_memory_persistent_symmetric_upsert_revoke(tmp_path):
    db = tmp_path / 'associations.sqlite3'
    m = AssociationMemory(db)
    m.save('  PRIMA  FRASE', 'Seconda frase', 1)
    assert AssociationMemory(db).load() == {pair('prima frase', 'seconda frase'): 1}
    AssociationMemory(db).save('SECONDA FRASE', 'prima frase', -1)
    assert m.load() == {pair('prima frase', 'seconda frase'): -1}
    m.save('prima frase', 'seconda frase', 0)
    assert m.load() == {}
    with pytest.raises(ValueError):
        m.save('identica', ' IDENTICA ', 1)


def test_confirmation_prioritized_and_exact_occurrence_counts():
    texts = ['perdita olio', 'perdita olio', 'lubrificante fuoriesce', 'perdita acqua']
    # First two descriptions and water look similar, oil synonym has low vector score.
    vectors = np.array([[1,0],[1,0],[0,1],[1,0]], dtype=np.float32)
    decisions = {pair(texts[0],texts[2]): 1, pair(texts[0],texts[3]): -1}
    groups, _, _ = cluster(texts, vectors, 70, 2, decisions=decisions)
    assert memberships(groups) == {frozenset({0,1,2})}


def test_rejection_prevents_merge_even_if_dictionary_normalizes_both_identically():
    original = ['guasto a', 'guasto b']
    groups, _, _ = cluster(['guasto','guasto'], np.ones((2,1)), 75, 2,
                            originals=original, decisions={pair(*original):-1})
    assert not groups


def test_technical_guards_and_no_transitive_closure():
    texts = ['Allarme 700656', 'Allarme 700657']
    assert not compatible(*texts)
    assert not compatible('asse X non si muove','asse X si muove')
    assert not cluster([t.lower() for t in texts], np.ones((2,1)), 60, 2, originals=texts,
                       decisions={pair(*texts):1})[0]
    texts = ['prima descrizione','seconda descrizione','terza descrizione']
    decisions = {pair(texts[0],texts[1]):1, pair(texts[1],texts[2]):1, pair(texts[0],texts[2]):-1}
    vectors = np.ones((3,1))
    groups, _, _ = cluster(texts, vectors, 60, 1, decisions=decisions)
    member_sets = memberships(groups)
    assert not any({0,2}.issubset(g) for g in member_sets)
    assert any({0,1}.issubset(g) for g in member_sets)
    assert sum(map(len, member_sets)) == 3


def test_default_dictionary_and_engine():
    params = AnalysisParams(files=[])
    assert params.algorithm == 'semantico'
    assert (params.threshold, params.keyword_threshold, params.min_occurrences) == (75,70,2)
    d = TechnicalDictionary()
    assert d.path == SEED and d.path.name == 'Dizionario_tecnico.csv'
    assert d.total_rows >= 156 and d.normalize('MAANDRINO SOFIETTO') == 'mandrino soffietto'
    assert d.total_rows == len(d.aliases) + d.inactive_rows


def test_memory_integrated_pipeline_and_report(tmp_path, monkeypatch):
    from collaudo_suite.analyzer import semantic
    class Encoder:
        tokenizer_sha256 = 'test'
        model_sha256 = 'test'
        def __init__(self, directory): pass
        def encode(self, texts, *args):
            return np.array([[1,0] if 'perdita' in t else [0,1] for t in texts], dtype=np.float32)
    monkeypatch.setattr(semantic, 'LocalEncoder', Encoder)
    p = tmp_path / 'giornale.xlsx'
    wb = Workbook(); ws = wb.active; ws.title = 'Punti Aperti'
    originals = ['Perdita olio', 'Lubrificante fuoriesce', 'Perdita acqua', 'Allarme 700657']
    for i, text in enumerate(originals,14): ws.cell(i,2,text)
    wb.save(p)
    memory_path = tmp_path / 'memory.sqlite3'
    m = AssociationMemory(memory_path)
    m.save(originals[0], originals[1], 1)
    m.save(originals[0], originals[2], -1)
    params = AnalysisParams(files=[str(p)], period_months=0, memory_path=str(memory_path))
    report = ExcelAnalyzer().run(params)
    assert report.metadata['records_read'] == 4
    assert report.metadata['memory_confirmed_grouped'] == 1
    assert report.metadata['memory_rejections_respected'] == 1
    assert report.metadata['dictionary_active_rules'] == len(TechnicalDictionary().aliases)
    assert len(report.review_rows) == 4
    assert len(report.memory_rows) == 2
    assert {r['TESTO_ORIGINALE'] for r in report.detail} == set(originals[:2])
    assert any(r['SCORE_ALGORITMO_VS_RAPPRESENTANTE'] < 75 and r['ASSOCIAZIONE_VS_RAPPRESENTANTE'] == 'Confermata' for r in report.detail)
    path = tmp_path / 'report.xlsx'
    export_report(report, str(path), 'Excel')
    book = load_workbook(path, read_only=True)
    try:
        assert 'Memoria' in book.sheetnames
        assert book['Memoria'].max_row == 3
    finally:
        book.close()
    params.use_memory = False
    without = ExcelAnalyzer().run(params)
    assert without.metadata['memory_enabled'] is False
    assert without.memory_rows == []
    assert not any({originals[0],originals[1]}.issubset({r['TESTO_ORIGINALE'] for r in without.detail if r['ID_GRUPPO']==g['ID_GRUPPO']}) for g in without.summary)
    params.use_memory = True
    params.min_occurrences = 3
    stricter = ExcelAnalyzer().run(params)
    assert stricter.metadata['memory_confirmed_not_grouped'] == 1
    assert any('associazioni confermate' in w for w in stricter.warnings)
