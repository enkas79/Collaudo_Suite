"""Local, explicit human decisions on pairs of original descriptions."""
import os
import sqlite3
from contextlib import closing
from pathlib import Path


def data_dir():
    return Path(os.environ.get('LOCALAPPDATA') or Path.home() / '.local' / 'share') / 'CollaudoSuite'


def key(text):
    return ' '.join(text.casefold().split())


def pair(a, b):
    return tuple(sorted((key(a), key(b))))


class AssociationMemory:
    def __init__(self, path=None):
        self.path = Path(path) if path else data_dir() / 'associations.sqlite3'
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as db, db:
            db.execute('CREATE TABLE IF NOT EXISTS decisions (a TEXT NOT NULL, b TEXT NOT NULL, decision INTEGER NOT NULL CHECK(decision IN (-1,1)), updated TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(a,b))')
            db.execute('CREATE TABLE IF NOT EXISTS concepts (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, name_key TEXT NOT NULL UNIQUE)')
            db.execute('CREATE TABLE IF NOT EXISTS concept_members (phrase_key TEXT PRIMARY KEY, text TEXT NOT NULL, concept_id INTEGER NOT NULL REFERENCES concepts(id) ON DELETE CASCADE)')

    def _connect(self):
        db = sqlite3.connect(self.path, timeout=10.0)
        db.execute('PRAGMA foreign_keys=ON')
        try:
            db.execute('PRAGMA journal_mode=WAL')
        except sqlite3.OperationalError:
            pass
        return db

    def load(self):
        with closing(self._connect()) as db:
            return {(a, b): d for a, b, d in db.execute('SELECT a,b,decision FROM decisions')}

    def save(self, a, b, decision):
        a, b = pair(a, b)
        if not a or a == b or decision not in (-1, 0, 1):
            raise ValueError('Selezionare due descrizioni differenti e una decisione valida.')
        with closing(self._connect()) as db, db:
            if decision == 1:
                rows = db.execute('SELECT DISTINCT concept_id FROM concept_members WHERE phrase_key IN (?,?)', (a, b)).fetchall()
                if len(rows) > 1:
                    raise ValueError('Le descrizioni appartengono a concetti distinti: unire i concetti esplicitamente.')
            if decision == -1 and db.execute('SELECT 1 FROM concept_members x JOIN concept_members y ON x.concept_id=y.concept_id WHERE x.phrase_key=? AND y.phrase_key=?', (a, b)).fetchone():
                raise ValueError('Le descrizioni appartengono allo stesso concetto: rimuovere prima il membro da separare.')
            if decision == 0:
                db.execute('DELETE FROM decisions WHERE a=? AND b=?', (a, b))
            else:
                db.execute('INSERT INTO decisions(a,b,decision) VALUES(?,?,?) ON CONFLICT(a,b) DO UPDATE SET decision=excluded.decision, updated=CURRENT_TIMESTAMP', (a, b, decision))

    def _concept_db(self):
        return self._connect()

    def concepts(self):
        """Stable IDs and original phrases; old pair decisions remain intact."""
        with closing(self._concept_db()) as db:
            result = {i: {'name': name, 'members': []} for i, name in db.execute('SELECT id,name FROM concepts ORDER BY name_key')}
            for i, text in db.execute('SELECT concept_id,text FROM concept_members ORDER BY phrase_key'):
                result[i]['members'].append(text)
            return result

    @staticmethod
    def _validate_members(db, texts):
        from itertools import combinations

        from .semantic import compatible
        decisions = {(a,b): d for a,b,d in db.execute('SELECT a,b,decision FROM decisions')}
        for a,b in combinations(texts, 2):
            if not compatible(a,b) or decisions.get(pair(a,b)) == -1:
                raise ValueError(f'Associazione incompatibile o precedentemente rifiutata:\n{a}\n{b}')

    def assign_concept(self, texts, *, name=None, concept_id=None):
        """Atomic create/extend; never silently moves existing members."""
        phrases = {}
        for t in texts:
            if key(t): phrases.setdefault(key(t), ' '.join(t.split()))
        if not phrases or (name is None) == (concept_id is None):
            raise ValueError('Selezionare descrizioni e un solo concetto di destinazione.')
        with closing(self._concept_db()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            if name is not None:
                name = ' '.join(name.split())
                if not name or len(name) > 250:
                    raise ValueError('Nome concetto obbligatorio (massimo 250 caratteri).')
                if db.execute('SELECT 1 FROM concepts WHERE name_key=?',(key(name),)).fetchone():
                    raise ValueError('Nome gia esistente: utilizzare Aggiungi a concetto.')
                concept_id = db.execute('INSERT INTO concepts(name,name_key) VALUES(?,?)',(name,key(name))).lastrowid
            elif not db.execute('SELECT 1 FROM concepts WHERE id=?',(concept_id,)).fetchone():
                raise ValueError('Concetto non trovato.')
            for k in phrases:
                old = db.execute('SELECT concept_id FROM concept_members WHERE phrase_key=?',(k,)).fetchone()
                if old and old[0] != concept_id:
                    raise ValueError('Una descrizione appartiene gia a un altro concetto. Rimuoverla o unire i concetti esplicitamente.')
            existing = dict(db.execute('SELECT phrase_key,text FROM concept_members WHERE concept_id=?',(concept_id,)))
            self._validate_members(db, list({**existing, **phrases}.values()))
            db.executemany('INSERT OR IGNORE INTO concept_members(phrase_key,text,concept_id) VALUES(?,?,?)', [(k,t,concept_id) for k,t in phrases.items()])
            return concept_id

    def rename_concept(self, concept_id, name):
        name = ' '.join(name.split())
        if not name or len(name) > 250:
            raise ValueError('Nome concetto obbligatorio (massimo 250 caratteri).')
        with closing(self._concept_db()) as db, db:
            if db.execute('SELECT 1 FROM concepts WHERE name_key=? AND id<>?',(key(name),concept_id)).fetchone():
                raise ValueError('Nome gia esistente.')
            db.execute('UPDATE concepts SET name=?,name_key=? WHERE id=?',(name,key(name),concept_id))

    def remove_members(self, concept_id, texts):
        with closing(self._concept_db()) as db, db:
            db.executemany('DELETE FROM concept_members WHERE concept_id=? AND phrase_key=?',[(concept_id,key(t)) for t in texts])

    def delete_concept(self, concept_id):
        with closing(self._concept_db()) as db, db:
            db.execute('DELETE FROM concepts WHERE id=?',(concept_id,))

    def merge_concepts(self, target, sources):
        ids = sorted(set(sources) | {target})
        if len(ids) < 2: return
        with closing(self._concept_db()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            marks = ','.join('?' for _ in ids)
            if db.execute(f'SELECT COUNT(*) FROM concepts WHERE id IN ({marks})', ids).fetchone()[0] != len(ids):
                raise ValueError('Concetto non trovato.')
            texts = [t for (t,) in db.execute(f'SELECT text FROM concept_members WHERE concept_id IN ({marks})',ids)]
            self._validate_members(db,texts)
            for i in ids:
                if i != target:
                    db.execute('UPDATE concept_members SET concept_id=? WHERE concept_id=?',(target,i))
                    db.execute('DELETE FROM concepts WHERE id=?',(i,))
