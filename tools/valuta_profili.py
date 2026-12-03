"""Confronta i motori senza usare la memoria durante il raggruppamento.
Le decisioni umane, se fornite, sono usate solo come etichette di verifica.
"""
from __future__ import annotations

import argparse
import csv
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from collaudo_suite.analyzer.analysis import ExcelAnalyzer
from collaudo_suite.analyzer.memory import AssociationMemory, key
from collaudo_suite.analyzer.models import AnalysisParams

PROFILES = (
    ('Classico bilanciato', 'combinato', 65, 55, 2),
    ('ONNX ampio', 'semantico', 60, 65, 2),
    ('ONNX bilanciato', 'semantico', 70, 75, 2),
    ('ONNX restrittivo', 'semantico', 80, 85, 3),
)


def evaluate(report, labels):
    groups = {key(r['text']): r['group'] for r in report.review_rows}
    tp = fp = tn = fn = 0
    for (a,b), decision in labels.items():
        if a not in groups or b not in groups:
            continue
        together = groups[a] is not None and groups[a] == groups[b]
        if decision == 1:
            if together:
                tp += 1
            else:
                fn += 1
        elif together:
            fp += 1
        else:
            tn += 1
    precision = round(tp / (tp + fp), 4) if tp + fp else ''
    recall = round(tp / (tp + fn), 4) if tp + fn else ''
    specificity = round(tn / (tn + fp), 4) if tn + fp else ''
    f1 = round(2*tp / (2*tp + fp + fn), 4) if tp + fn else ''
    return {
        'coppie_etichettate': tp + fp + tn + fn,
        'TP': tp,
        'FP': fp,
        'TN': tn,
        'FN': fn,
        'precisione': precision,
        'recall': recall,
        'specificita': specificity,
        'F1': f1,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('files', nargs='+')
    parser.add_argument('--output', required=True)
    parser.add_argument('--model-dir', default='')
    parser.add_argument('--dizionario', default='')
    parser.add_argument('--memory-db', default='', help='Database gia esistente, usato solo per valutare coppie note')
    parser.add_argument('--foglio', default='Punti Aperti')
    parser.add_argument('--riga', default='14')
    parser.add_argument('--colonna', default='B')
    parser.add_argument('--data', default='E')
    parser.add_argument('--periodo', type=int, choices=[0, 1, 3, 6, 12], default=0)
    args = parser.parse_args()
    labels = {}
    if args.memory_db:
        if not Path(args.memory_db).is_file():
            parser.error('Database memoria non trovato.')
        labels = AssociationMemory(args.memory_db).load()
    output = Path(args.output)
    # Do not silently overwrite an input, existing benchmark, or shared CSV.
    if output.exists():
        parser.error('Il file di output esiste gia: scegliere un nuovo nome.')
    results = []
    failed = False
    for name, algorithm, keyword, threshold, minimum in PROFILES:
        row = {'profilo': name, 'motore': algorithm, 'soglia_gruppi': threshold, 'minimo': minimum}
        print(f'Analisi {name}...', flush=True)
        start = time.perf_counter()
        try:
            params = AnalysisParams(files=args.files, algorithm=algorithm, keyword_threshold=keyword,
                threshold=threshold, min_occurrences=minimum, period_months=args.periodo,
                start_cell=args.riga, target_col=args.colonna, date_col=args.data,
                sheet_name=args.foglio, stemming=algorithm=='combinato',
                exhaustive_limit=5000, max_bucket_size=1500, model_dir=args.model_dir,
                dictionary_path=args.dizionario, use_memory=False)
            report = ExcelAnalyzer().run(params)
            count = len(report.review_rows)
            row.update(righe=count, gruppi=len(report.summary), righe_raggruppate=len(report.detail),
                       copertura=round(len(report.detail)/count,4) if count else '',
                       avvisi=' | '.join(report.warnings), errore='')
            row.update(evaluate(report, labels))
        except Exception as exc:
            failed = True
            row.update(errore=str(exc))
        row['secondi'] = round(time.perf_counter()-start,3)
        results.append(row)
        print(row, flush=True)
    fields = list(dict.fromkeys(k for row in results for k in row))
    with output.open('x', encoding='utf-8-sig', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=fields, delimiter=';')
        writer.writeheader()
        writer.writerows(results)
    print('Risultati:', output, '\nMetriche limitate alle coppie etichettate. Copertura non equivale a correttezza.')
    return int(failed)


if __name__ == '__main__':
    raise SystemExit(main())
