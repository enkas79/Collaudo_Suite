
import numpy as np
import pytest
from openpyxl import Workbook

from collaudo_suite.analyzer.analysis import ExcelAnalyzer
from collaudo_suite.analyzer.models import AnalysisParams
from collaudo_suite.analyzer.semantic import (
    LocalEncoder,
    TechnicalDictionary,
    cluster,
    compatible,
    score,
)


def test_dictionary(tmp_path):
    p = tmp_path / 'dictionary.csv'
    p.write_text('termine;variante;stato\nconnettori;conettori;approvato\nvolantino;mpg;da_validare\n', encoding='utf-8')
    d = TechnicalDictionary(p)
    assert d.normalize('NON METTERE CONETTORI MPG') == 'non mettere connettori mpg'
    assert d.normalize('microconettori') == 'microconettori'
    p.write_text('termine;variante;stato\na;x;approvato\nb;x;approvato\n', encoding='utf-8')
    with pytest.raises(ValueError, match='ambigua'):
        TechnicalDictionary(p)


def test_guards():
    assert not compatible('allarme 700656', 'allarme 700657')
    assert not compatible('completare scheda collaudo meccanica', 'completare scheda collaudo elettrica')
    assert not compatible('movimento override >0', 'movimento override =0')
    assert compatible('mettere nastro vulcanizzante', 'applicare nastro vulcanizzante')


def test_no_chaining_or_lost_members():
    texts = ['same a', 'same b', 'same c', 'same d']
    vectors = np.array([[1,0],[.8,.6],[.28,.96],[.28,.96]], dtype=np.float32)
    result, _, _ = cluster(texts, vectors, 70, 2)
    assert sorted(sorted(i for i, _ in members) for _, members in result) == [[0,1],[2,3]]
    for _, members in result:
        for i, _ in members:
            for j, _ in members:
                assert score(texts[i], texts[j], vectors[i] @ vectors[j]) >= 70


def test_missing_model_fails_explicitly(tmp_path):
    with pytest.raises(ValueError, match='incompleta'):
        LocalEncoder(tmp_path)


def test_full_pipeline_with_stub_vectors(tmp_path, monkeypatch):
    from collaudo_suite.analyzer import semantic
    class Encoder:
        tokenizer_sha256 = 'test'
        def __init__(self, _): pass
        def encode(self, texts, *args):
            return np.array([[1,0] if 'nastro' in t else [0,1] for t in texts], dtype=np.float32)
    monkeypatch.setattr(semantic, 'LocalEncoder', Encoder)
    p = tmp_path / 'giornale.xlsx'
    wb=Workbook(); ws=wb.active; ws.title='Punti Aperti'
    ws['B14']='Mettere nastro vulcanizzante'; ws['B15']='Applicare nastro vulcanizzante'; ws['B16']='Allarme 700656'; wb.save(p)
    params=AnalysisParams(files=[str(p)], algorithm='semantico', period_months=0, min_occurrences=2, threshold=75, stemming=False, memory_path=str(tmp_path / 'memory.sqlite3'))
    report=ExcelAnalyzer().run(params)
    assert report.metadata['records_read']==3
    assert report.summary[0]['NUMERO DI OCCORRENZE']==2
    assert len(report.detail)==2
    assert {r['CELLA'] for r in report.detail}=={'B14','B15'}
    params.keyword='nastro vulcanizzante'; params.keyword_threshold=70
    report=ExcelAnalyzer().run(params)
    assert report.metadata['hits']==2
