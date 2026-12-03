"""Deterministic, configurable screening. Not a safety assessment."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

SEED_RULES = Path(__file__).resolve().parents[1] / 'assets' / 'Regole_classificazione.json'
LEVELS = ('Non determinata', 'Da verificare', 'Prioritaria')

class ClassificationRules:
    def __init__(self, path=''):
        self.path = Path(path).expanduser() if path else SEED_RULES
        raw = self.path.read_bytes()
        self.sha256 = hashlib.sha256(raw).hexdigest()
        data = json.loads(raw.decode('utf-8-sig'))
        if data.get('schema') != 1:
            raise ValueError('Schema regole non supportato (atteso 1).')
        self.categories = self._compile(data['categorie'], 'categoria')
        self.priorities = self._compile(data['priorita'], 'livello')
        if any(label not in LEVELS[1:] for label, _ in self.priorities):
            raise ValueError('Livello priorita non valido.')

    @staticmethod
    def _compile(rows, label_key):
        result = []
        for row in rows:
            label = row[label_key].strip()
            pattern = row['pattern'].strip()
            if not label or not pattern:
                raise ValueError('Regola di classificazione vuota.')
            result.append((label, re.compile(pattern, re.IGNORECASE)))
        return result

    def classify(self, original, normalized=None):
        text = str(original) + '\n' + str(normalized or '')
        categories = sorted({label for label, rx in self.categories if rx.search(text)})
        evidence = []
        priority = 0
        for label, rx in self.priorities:
            match = rx.search(text)
            if match:
                priority = max(priority, LEVELS.index(label))
                evidence.append(f'{label}: {match.group().strip()}')
        return {'CATEGORIA PROPOSTA': ' | '.join(categories) or 'Non classificata',
                'PRIORITA PROPOSTA': LEVELS[priority], 'EVIDENZA PRIORITA': '; '.join(dict.fromkeys(evidence))}

    @staticmethod
    def aggregate(classifications):
        categories = sorted({cat for r in classifications for cat in r['CATEGORIA PROPOSTA'].split(' | ') if cat != 'Non classificata'})
        level = max((LEVELS.index(r['PRIORITA PROPOSTA']) for r in classifications), default=0)
        evidence = '; '.join(dict.fromkeys(r['EVIDENZA PRIORITA'] for r in classifications if r['EVIDENZA PRIORITA']))
        return {'CATEGORIA PROPOSTA': ' | '.join(categories) or 'Non classificata',
                'PRIORITA PROPOSTA': LEVELS[level], 'EVIDENZA PRIORITA': evidence}
