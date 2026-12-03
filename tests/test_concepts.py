import sqlite3

import numpy as np
import pytest
from openpyxl import Workbook, load_workbook

from collaudo_suite.analyzer.analysis import ExcelAnalyzer
from collaudo_suite.analyzer.exporters import export_report
from collaudo_suite.analyzer.memory import AssociationMemory, key, pair
from collaudo_suite.analyzer.models import AnalysisParams
from collaudo_suite.analyzer.semantic import cluster


def test_upgrade_preserves_legacy_pairs_and_crud(tmp_path):
    p = tmp_path / 'old.sqlite3'
    with sqlite3.connect(p) as db:
        db.execute('CREATE TABLE decisions (a TEXT NOT NULL, b TEXT NOT NULL, decision INTEGER NOT NULL, updated TEXT DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(a,b))')
        db.execute('INSERT INTO decisions(a,b,decision) VALUES(?,?,?)', ('prima','seconda',1))
    m = AssociationMemory(p)
    cid = m.assign_concept(['Test uno','Test due','TEST UNO'], name='Concetto A')
    assert len(m.concepts()[cid]['members']) == 2
    m.assign_concept(['Test tre'], concept_id=cid)
    m.rename_concept(cid, 'Concetto nuovo')
    m.remove_members(cid,['TEST DUE'])
    m = AssociationMemory(p)
    assert m.concepts()[cid]['name'] == 'Concetto nuovo'
    assert set(m.concepts()[cid]['members']) == {'Test uno','Test tre'}
    assert m.load() == {pair('prima','seconda'):1}
    m.delete_concept(cid)
    assert m.concepts() == {} and m.load()


def test_atomic_validation_and_explicit_merge(tmp_path):
    m = AssociationMemory(tmp_path/'memory.sqlite3')
    a = m.assign_concept(['Perdita olio'], name='Olio')
    b = m.assign_concept(['Perdita lubrificante'], name='Lubrificante')
    with pytest.raises(ValueError): m.assign_concept(['Perdita olio','Altro'], concept_id=b)
    with pytest.raises(ValueError): m.assign_concept(['X'], name=' OLIO ')
    assert len(m.concepts()) == 2
    with pytest.raises(ValueError): m.save('Perdita olio','Perdita lubrificante',1)
    m.save('Perdita olio','Perdita lubrificante',-1)
    with pytest.raises(ValueError): m.merge_concepts(a,[b])
    assert len(m.concepts()) == 2
    m.save('Perdita olio','Perdita lubrificante',0)
    m.merge_concepts(a,[b]); assert len(m.concepts()[a]['members']) == 2
    with pytest.raises(ValueError): m.save('Perdita olio','Perdita lubrificante',-1)
    with pytest.raises(ValueError): m.assign_concept(['Allarme 700656','Allarme 700657'], name='Allarmi')
    assert list(m.concepts()) == [a]


def test_concepts_override_threshold_but_never_merge_distinct():
    phrases = ['prima','seconda','terza','quarta']
    vectors = np.array([[1,0],[0,1],[1,0],[0,1]],dtype=np.float32)
    concepts = {key(t): i for t, i in zip(phrases, [1, 1, 1, 2], strict=True)}
    groups,_,_=cluster(phrases,vectors,99,1,concepts=concepts)
    assert {frozenset(i for i,_ in members) for _,members in groups} == {frozenset({0,1,2}),frozenset({3})}


def test_named_report_and_suggestion_from_absent_exemplar(tmp_path,monkeypatch):
    from collaudo_suite.analyzer import semantic
    class Encoder:
        tokenizer_sha256='test'; model_sha256='test'
        def __init__(self,_): pass
        def encode(self,texts,*args):
            return np.array([[1,0] if 'perdita' in t else [0,1] for t in texts],dtype=np.float32)
    monkeypatch.setattr(semantic,'LocalEncoder',Encoder)
    db=tmp_path/'memory.sqlite3'; m=AssociationMemory(db)
    m.assign_concept(['Perdita olio','Lubrificante fuoriesce','Perdita circuito olio'], name='Tenuta circuito lubrificazione')
    p=tmp_path/'giornale.xlsx'; wb=Workbook(); ws=wb.active; ws.title='Punti Aperti'
    for i,t in enumerate(['Perdita olio','Lubrificante fuoriesce','Perdita circuito olio lato motore'],14): ws.cell(i,2,t)
    wb.save(p)
    r=ExcelAnalyzer().run(AnalysisParams(files=[str(p)],period_months=0,memory_path=str(db),threshold=75))
    assert r.summary[0]['CONCETTO PRINCIPALE DEL GRUPPO']=='Tenuta circuito lubrificazione'
    assert r.summary[0]['NUMERO DI OCCORRENZE']==2
    assert r.review_rows[2]['suggestion'].startswith('Tenuta circuito lubrificazione')
    assert not r.review_rows[2]['concept'] and len(m.concepts()[1]['members'])==3
    out=tmp_path/'report.xlsx'; export_report(r,str(out),'Excel')
    book=load_workbook(out,read_only=True)
    try: assert 'Concetti' in book.sheetnames
    finally: book.close()
