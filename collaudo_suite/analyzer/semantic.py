"""CPU-only semantic analysis. No network access or generative model at runtime."""
from __future__ import annotations

import csv
import hashlib
import re
import sys
from collections import Counter, defaultdict
from itertools import chain, combinations
from pathlib import Path

import numpy as np

from .memory import data_dir, key
from .similarity import fuzzy_score

MODEL_ID = 'sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2'
MODEL_FILE = 'model_quint8_avx2.onnx'
MODEL_SHA256 = '98a01d88b7de996cdea58c32ca71208c09968d143798814b2ea09d3439dc334f'
TOKENIZER_SHA256 = '2c3387be76557bd40970cec13153b3bbf80407865484b209e655e5e4729076b8'
SEMANTIC_WEIGHT = 0.8
TEXT_WEIGHT = 0.2
SEED = Path(__file__).resolve().parents[1] / 'assets' / 'Dizionario_tecnico.csv'

_ENCODER_CACHE: dict[tuple[str, int, int, int, int], tuple[object, object, set[str], str, str]] = {}


def default_model_dir():
    local = data_dir() / "models" / "MiniLM"
    if getattr(sys, "frozen", False):
        candidates = [local, Path(sys.executable).resolve().parent / "models" / "MiniLM"]
    else:
        candidates = [Path(__file__).resolve().parents[2] / "models" / "MiniLM", local]
    return str(next((p for p in candidates if (p / MODEL_FILE).is_file() and (p / "tokenizer.json").is_file()), candidates[0]))


def digest(path):
    with open(path, 'rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


class TechnicalDictionary:
    """CSV (comma/semicolon), one alias per row, approved associations only."""
    def __init__(self, path=''):
        self.path = Path(path).expanduser() if path else SEED
        if not self.path.is_file():
            raise ValueError(f'Dizionario non trovato: {self.path}. Verificare la sincronizzazione SharePoint.')
        raw = self.path.read_bytes()
        self.sha256 = hashlib.sha256(raw).hexdigest()
        text = raw.decode('utf-8-sig')
        if not text.strip():
            raise ValueError('Dizionario CSV vuoto.')
        delimiter = ';' if ';' in text.splitlines()[0] else ','
        reader = csv.DictReader(text.splitlines(), delimiter=delimiter)
        required = {'termine', 'variante', 'stato'}
        if not required.issubset(reader.fieldnames or []):
            raise ValueError('CSV dizionario: richieste colonne termine, variante, stato (minuscole).')
        self.aliases = {}
        self.total_rows = 0
        self.inactive_rows = 0
        for row in reader:
            if not any(row.values()):
                continue
            self.total_rows += 1
            if (row['stato'] or '').strip().casefold() not in {'approvato', 'validato'}:
                self.inactive_rows += 1
                continue
            alias = self.clean(row['variante'])
            canonical = self.clean(row['termine'])
            if not alias or not canonical:
                raise ValueError('Dizionario: variante o termine approvato vuoto.')
            if alias in self.aliases and self.aliases[alias] != canonical:
                raise ValueError(f'Dizionario: variante ambigua: {alias}')
            self.aliases[alias] = canonical
        self.pattern = (
            re.compile(
                r'(?<![\w.])(?:' + '|'.join(re.escape(a) for a in sorted(self.aliases, key=lambda a: (-len(a), a))) + r')(?![\w.])'
            )
            if self.aliases
            else None
        )

    @staticmethod
    def clean(text):
        return ' '.join(str(text or '').casefold().split())

    def normalize(self, text):
        text = self.clean(text)
        return self.pattern.sub(lambda m: self.aliases[m.group()], text) if self.pattern else text

    def candidates(self, records, minimum=2):
        """Extract recurring words/phrases, not automatic synonyms or approvals."""
        counts = Counter()
        known = set(self.aliases) | set(self.aliases.values())
        from .text_utils import FALLBACK_STOPWORDS
        for record in records:
            words = re.findall(r'\b[a-zà-öø-ÿ][a-zà-öø-ÿ0-9_-]*\b', self.clean(record.original_text))
            terms = set()
            for size in (1, 2, 3):
                for i in range(len(words) - size + 1):
                    parts = words[i:i + size]
                    if len(parts[0]) < 3 or len(parts[-1]) < 3 or parts[0] in FALLBACK_STOPWORDS or parts[-1] in FALLBACK_STOPWORDS:
                        continue
                    term = ' '.join(parts)
                    if term not in known:
                        terms.add(term)
            counts.update(terms)
        return [(term, n) for term, n in counts.most_common() if n >= minimum]


class LocalEncoder:
    def __init__(self, directory):
        directory = Path(directory or default_model_dir()).expanduser()
        model = directory / MODEL_FILE
        tokenizer = directory / 'tokenizer.json'
        if not model.is_file() or not tokenizer.is_file():
            missing = ', '.join(p.name for p in (model, tokenizer) if not p.is_file())
            raise ValueError(
                f'Cartella modello incompleta: {directory}\n'
                f'File mancanti: {missing}. Copiare i file ufficiali in questa cartella oppure selezionare la cartella corretta. Vedere GUIDA_SEMANTICA.md.'
            )
        m_stat = model.stat()
        t_stat = tokenizer.stat()
        cache_key = (str(model.resolve()), m_stat.st_mtime_ns, m_stat.st_size, t_stat.st_mtime_ns, t_stat.st_size)
        cached = _ENCODER_CACHE.get(cache_key)
        if cached is not None:
            self.tokenizer, self.session, self.inputs, self.tokenizer_sha256, self.model_sha256 = cached
            return

        model_hash = digest(model)
        tokenizer_hash = digest(tokenizer)
        if model_hash != MODEL_SHA256:
            raise ValueError(
                f'Checksum del modello ONNX non corrispondente.\nAtteso: {MODEL_SHA256}\nRilevato: {model_hash}\nScaricare il modello ufficiale indicato nella guida.'
            )
        if tokenizer_hash != TOKENIZER_SHA256:
            raise ValueError(
                f'Checksum tokenizer non corrispondente.\nAtteso: {TOKENIZER_SHA256}\nRilevato: {tokenizer_hash}\nVerificare il file tokenizer.json originale.'
            )
        try:
            import onnxruntime as ort
            from tokenizers import Tokenizer
        except ImportError as exc:
            raise RuntimeError('Dipendenze semantiche mancanti: installare requirements.txt.') from exc
        self.tokenizer = Tokenizer.from_file(str(tokenizer))
        pad_token = '<pad>'
        pad_id = self.tokenizer.token_to_id(pad_token)
        if pad_id is None:
            raise ValueError('Tokenizer incompatibile: token <pad> assente.')
        self.tokenizer.enable_truncation(max_length=128)
        self.tokenizer.enable_padding(pad_id=pad_id, pad_token=pad_token)
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 2
        opts.inter_op_num_threads = 1
        opts.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        self.session = ort.InferenceSession(str(model), sess_options=opts, providers=['CPUExecutionProvider'])
        self.inputs = {item.name for item in self.session.get_inputs()}
        self.tokenizer_sha256 = tokenizer_hash
        self.model_sha256 = model_hash
        _ENCODER_CACHE[cache_key] = (self.tokenizer, self.session, self.inputs, self.tokenizer_sha256, self.model_sha256)

    def encode(self, texts, check_stop=lambda: None, update=lambda n: None):
        # Deduplicate exact texts within a run; batch to bound memory.
        unique = list(dict.fromkeys(texts))
        lookup = {text: i for i, text in enumerate(unique)}
        blocks = []
        for start in range(0, len(unique), 16):
            check_stop()
            enc = self.tokenizer.encode_batch(unique[start:start + 16])
            mask = np.array([e.attention_mask for e in enc], dtype=np.int64)
            values = {
                'input_ids': np.array([e.ids for e in enc], dtype=np.int64),
                'attention_mask': mask,
                'token_type_ids': np.array([e.type_ids for e in enc], dtype=np.int64),
            }
            result = self.session.run(None, {k: values[k] for k in self.inputs})[0]
            if result.ndim != 3 or result.shape[-1] != 384:
                raise ValueError('Output ONNX inatteso: attesi token embedding di dimensione 384.')
            pooled = (result * mask[..., None]).sum(axis=1) / np.maximum(mask.sum(axis=1, keepdims=True), 1)
            blocks.append((pooled / np.maximum(np.linalg.norm(pooled, axis=1, keepdims=True), 1e-12)).astype(np.float32))
            update(min(start + 16, len(unique)))
        if not blocks:
            return np.empty((0, 384), dtype=np.float32)
        return np.concatenate(blocks)[[lookup[t] for t in texts]]


_NEG_RE = re.compile(r'\b(?:non|not)\s+')
_NEG_CUE_RE = re.compile(r'\b(?:non|not|senza|assenza|mancanza|mancato|mancata|impossibile|nessun[oa]?|mai)\b')
_OVERRIDE = re.compile(r'\boverride\s*([><=]+)\s*(\d+(?:[.,]\d+)?)')
_DOC = re.compile(r'\b(?:scheda|documentazione|collaudo|strumenti)\b')
_MECH_RE = re.compile(r'\bmeccanic[oaie]\b')
_ELEC_RE = re.compile(r'\belettric[oahei]+\b')
_EXPLICIT_AXIS_LIST_RE = re.compile(r'\bass[ei]\s+([xyzabc](?:\s*(?:,|/|e)\s*[xyzabc])*)\b')
_EXPLICIT_AXIS_SUFFIX_RE = re.compile(r'\b([xyzabc])[-\s]?axis\b')

_FLUID_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ('acqua', re.compile(r'\bacqua\b|\bidric[oaie]\b')),
    ('olio', re.compile(r'\bolio\b|\boleodinamic[oaie]\b')),
    ('aria', re.compile(r'\baria\b|\bpneumatic[oaie]\b')),
    ('grasso', re.compile(r'\bgrasso\b')),
    ('emulsione', re.compile(r'\bemulsion[ei]\b')),
)

_OPPOSITE_POLE_PAIRS: tuple[tuple[re.Pattern[str], re.Pattern[str]], ...] = (
    (
        re.compile(r'\b(?:alt[oaie]|superiore|superiori|sopra)\b'),
        re.compile(r'\b(?:bass[oaie]|inferiore|inferiori|sotto)\b'),
    ),
    (
        re.compile(r'\b(?:anteriore|anteriori|frontale|frontali|davanti)\b'),
        re.compile(r'\b(?:posteriore|posteriori|retro)\b'),
    ),
    (
        re.compile(r'\b(?:destr[oaie]|dx)\b'),
        re.compile(r'\b(?:sinistr[oaie]|sx)\b'),
    ),
    (
        re.compile(r'\b(?:intern[oaie])\b'),
        re.compile(r'\b(?:estern[oaie])\b'),
    ),
    (
        re.compile(r'\b(?:eccessiv[oaie]|tropp[oa]\s+alt[oa]|elevat[oaie]|sovrapressione|sovraccaric[oa])\b'),
        re.compile(r'\b(?:insufficient[ei]|assenza\s+di|mancanza\s+di|nessun[oa]?\s+gioc[oa]|senza\s+gioc[oa]|sottopressione)\b'),
    ),
    (
        re.compile(r'\b(?:non\s+si\s+avvia|non\s+parte|mancato\s+avvio|non\s+si\s+accende)\b'),
        re.compile(r'\b(?:non\s+si\s+arresta|non\s+si\s+ferma|mancato\s+arresto|non\s+si\s+spegne)\b'),
    ),
    (
        re.compile(r'\b(?:non\s+sale|salita|in\s+salita)\b'),
        re.compile(r'\b(?:non\s+scende|discesa|in\s+discesa|cade)\b'),
    ),
    (
        re.compile(r'\b(?:mancato\s+intervento|non\s+interviene)\b'),
        re.compile(r'\b(?:intervento\s+intempestivo|falso\s+intervento|scatta\s+da\s+sol[oa])\b'),
    ),
    (
        re.compile(r'\bapert[oaie]\b'),
        re.compile(r'\bchius[oaie]\b'),
    ),
    (
        re.compile(r'\bon\b'),
        re.compile(r'\boff\b'),
    ),
    (
        re.compile(r'\b(?:blocc[oa]|bloccaggi[oa]|bloccat[oaie])\b'),
        re.compile(r'\b(?:sblocc[oa]|sbloccaggi[oa]|sbloccat[oaie])\b'),
    ),
)

_TOKEN_CONTENT_RE = re.compile(r'[a-zà-öø-ÿ0-9]{3,}')


def _extract_explicit_axes(text: str) -> set[str]:
    axes: set[str] = set()
    for grp in _EXPLICIT_AXIS_LIST_RE.findall(text):
        axes.update(re.findall(r'[xyzabc]', grp))
    for ch in _EXPLICIT_AXIS_SUFFIX_RE.findall(text):
        axes.add(ch)
    return axes


def _extract_fluids(text: str) -> set[str]:
    return {name for name, rx in _FLUID_PATTERNS if rx.search(text)}


def _has_opposite_poles(a: str, b: str) -> bool:
    for rx_pos, rx_neg in _OPPOSITE_POLE_PAIRS:
        a1, a2 = bool(rx_pos.search(a)), bool(rx_neg.search(a))
        b1, b2 = bool(rx_pos.search(b)), bool(rx_neg.search(b))
        if (a1 and b2 and not a2 and not b1) or (a2 and b1 and not a1 and not b2):
            return True
    return False


def compatible(a, b):
    from .text_utils import numerically_compatible

    a, b = key(a), key(b)
    # Conservative guard: only an explicit negation of the same expression.
    if len(_NEG_RE.findall(a)) != len(_NEG_RE.findall(b)) and _NEG_RE.sub('', a) == _NEG_RE.sub('', b):
        return False
    neg_a = bool(_NEG_CUE_RE.search(a))
    neg_b = bool(_NEG_CUE_RE.search(b))
    if neg_a != neg_b:
        toks_a = set(_TOKEN_CONTENT_RE.findall(_NEG_CUE_RE.sub(' ', a)))
        toks_b = set(_TOKEN_CONTENT_RE.findall(_NEG_CUE_RE.sub(' ', b)))
        union = toks_a | toks_b
        if union and (len(toks_a & toks_b) / len(union)) >= 0.65:
            return False
    if not numerically_compatible(a, b):
        return False
    axes_a = _extract_explicit_axes(a)
    axes_b = _extract_explicit_axes(b)
    if axes_a and axes_b and axes_a != axes_b:
        return False
    fluids_a = _extract_fluids(a)
    fluids_b = _extract_fluids(b)
    if fluids_a and fluids_b and fluids_a.isdisjoint(fluids_b):
        return False
    if _has_opposite_poles(a, b):
        return False
    override_a = {(op, val.replace(',', '.')) for op, val in _OVERRIDE.findall(a)}
    override_b = {(op, val.replace(',', '.')) for op, val in _OVERRIDE.findall(b)}
    if override_a and override_b and override_a.isdisjoint(override_b):
        return False
    if _DOC.search(a) and _DOC.search(b):
        mech_a, elec_a = bool(_MECH_RE.search(a)), bool(_ELEC_RE.search(a))
        mech_b, elec_b = bool(_MECH_RE.search(b)), bool(_ELEC_RE.search(b))
        if (mech_a and not elec_a and elec_b and not mech_b) or (mech_b and not elec_b and elec_a and not mech_a):
            return False
    return True


def score(a, b, cosine):
    if not compatible(a, b):
        return -1.0
    if a == b:
        return 100.0
    return SEMANTIC_WEIGHT * max(0.0, min(100.0, float(cosine) * 100)) + TEXT_WEIGHT * fuzzy_score(a, b)


def cluster(texts, vectors, threshold, minimum, check_stop=lambda: None, update=lambda n: None, decisions=None, originals=None, concepts=None):
    """Complete-link with priority for explicitly confirmed pairs.

    Deduplicate only equal original descriptions (case/whitespace), expand all
    occurrences at output. A rejection or technical conflict always prevents a
    merge, even via another confirmed pair. No NxN allocation.
    """
    if len(texts) > 20000:
        raise ValueError('Modalita semantica: massimo 20.000 righe per analisi; ridurre il periodo o suddividere i file.')
    decisions = decisions or {}
    concepts = concepts or {}
    originals = texts if originals is None else originals
    if len(originals) != len(texts) or len(vectors) < len(texts):
        raise ValueError('Dimensioni dei dati semantici non coerenti.')
    by_key = defaultdict(list)
    for i, original in enumerate(originals):
        by_key[key(original)].append(i)
    keys = sorted(by_key)
    rows = [by_key[k] for k in keys]
    index = {k: i for i, k in enumerate(keys)}
    normalized = [texts[ids[0]] for ids in rows]
    vecs = vectors[[ids[0] for ids in rows]]
    if not keys:
        return [], 0, 0
    n = len(keys)
    weights = [len(ids) for ids in rows]
    same_normalized = defaultdict(set)
    for i, text in enumerate(normalized):
        same_normalized[text].add(i)
    confirmed = defaultdict(set)
    for (a, b), value in decisions.items():
        if value == 1 and a in index and b in index:
            ia, ib = index[a], index[b]
            confirmed[ia].add(ib)
            confirmed[ib].add(ia)

    concept_members = defaultdict(list)
    for i, k in enumerate(keys):
        if k in concepts:
            concept_members[concepts[k]].append(i)

    def effective(i, j, cosine):
        if not compatible(keys[i], keys[j]) or not compatible(normalized[i], normalized[j]):
            return -1.0
        decision = decisions.get(tuple(sorted((keys[i], keys[j]))), 0)
        ca, cb = concepts.get(keys[i]), concepts.get(keys[j])
        if decision == -1 or (ca is not None and cb is not None and ca != cb):
            return -1.0
        return 100.0 if decision == 1 or (ca is not None and ca == cb) else score(normalized[i], normalized[j], cosine)

    groups = {}  # root -> unique description indices
    owner = {}
    compared = accepted = 0

    def singleton(i):
        if i not in owner:
            owner[i] = i
            groups[i] = [i]
        return owner[i]

    # Seed confirmed pairs before assigning unvalidated neighbours. Do not force
    # transitive closure: all cross-pairs must still meet guards and threshold.
    named_pairs = (p for members in concept_members.values() for p in combinations(members, 2))
    legacy_pairs = ((i, j) for i in sorted(confirmed) for j in sorted(confirmed[i]) if i < j)
    for i, j in chain(named_pairs, legacy_pairs):
        check_stop()
        root_a = owner.get(i)
        root_b = owner.get(j)
        if root_a is not None and root_a == root_b:
            continue
        group_a = groups[root_a] if root_a is not None else [i]
        group_b = groups[root_b] if root_b is not None else [j]
        cross_ok = True
        count = 0
        for u in group_a:
            check_stop()
            for v in group_b:
                value = effective(u, v, vecs[u] @ vecs[v])
                compared += 1
                count += 1
                if value < threshold:
                    cross_ok = False
                    break
            if not cross_ok:
                break
        if cross_ok:
            a, b = singleton(i), singleton(j)
            for v in groups[b]:
                owner[v] = a
            groups[a].extend(groups.pop(b))
            accepted += count

    processed = 0
    for i in range(n):
        check_stop()
        if i not in owner:
            if groups:
                cosines = vecs @ vecs[i]
                # Safe upper bound (the lexical contribution cannot exceed 20).
                candidates = set(np.flatnonzero(SEMANTIC_WEIGHT * np.clip(cosines, 0, 1) * 100 + TEXT_WEIGHT * 100 + 1e-5 >= threshold).tolist())
                candidates.update(confirmed.get(i, ()))
                if keys[i] in concepts:
                    candidates.update(concept_members.get(concepts[keys[i]], ()))
                candidates.update(same_normalized[normalized[i]])
                best, best_score = None, -1.0
                for root, group in groups.items():
                    if not all(j in candidates for j in group):
                        continue
                    scores = [effective(i, j, cosines[j]) for j in group]
                    compared += len(scores)
                    if min(scores) >= threshold and min(scores) > best_score:
                        best, best_score = root, min(scores)
                if best is not None:
                    accepted += len(groups[best])
                    groups[best].append(i)
                    owner[i] = best
            singleton(i)
        processed += weights[i]
        update(processed)

    refined = []
    for group in groups.values():
        check_stop()
        if sum(weights[i] for i in group) < minimum:
            continue
        # Weighted medoid on at most 200 distinct texts, exact occurrence counts.
        sample = group[:200]

        def medoid_score(i, s=sample):
            check_stop()
            return sum(weights[j] * (100.0 if j == i else effective(i, j, vecs[i] @ vecs[j])) for j in s)

        representative = max(sample, key=medoid_score)
        members = []
        for j in group:
            value = 100.0 if j == representative else effective(representative, j, vecs[representative] @ vecs[j])
            members.extend((row, value) for row in rows[j])
        refined.append((rows[representative][0], sorted(members)))
    refined.sort(key=lambda g: (-len(g[1]), key(originals[g[0]])))
    return refined, compared, accepted
