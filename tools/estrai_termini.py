"""Estrae candidati da giornali Excel senza modificare il dizionario condiviso."""
import argparse
import csv
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from collaudo_suite.analyzer.data_loader import ExcelDataLoader
from collaudo_suite.analyzer.excel_utils import cell_to_indices, col_to_index
from collaudo_suite.analyzer.models import AnalysisParams
from collaudo_suite.analyzer.semantic import TechnicalDictionary
from collaudo_suite.analyzer.text_utils import TextNormalizer


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('files', nargs='+')
    p.add_argument('--dizionario', default='')
    p.add_argument('--output', required=True)
    p.add_argument('--foglio', default='Punti Aperti')
    p.add_argument('--riga', default='14')
    p.add_argument('--colonna', default='B')
    p.add_argument('--minimo', type=int, default=2)
    args = p.parse_args()
    params = AnalysisParams(files=args.files, start_cell=args.riga, target_col=args.colonna, sheet_name=args.foglio, period_months=0)
    dictionary = TechnicalDictionary(args.dizionario)
    output = Path(args.output)
    if output.resolve() == dictionary.path.resolve():
        p.error('Usare un file di proposte separato dal dizionario.')
    loader = ExcelDataLoader(params=params, normalizer=TextNormalizer(stemming=False), target_col_idx=col_to_index(params.target_col), date_col_idx=col_to_index(params.date_col), start_row_idx=cell_to_indices(params.start_cell)[0], log=print, progress=lambda _: None, status=print, stop_requested=lambda: False)
    records, warnings = loader.collect_records()
    with output.open('x', encoding='utf-8-sig', newline='') as f:
        writer = csv.writer(f, delimiter=';')
        writer.writerow(['termine','variante','stato','occorrenze','fonte'])
        for term, count in dictionary.candidates(records, max(1,args.minimo)):
            writer.writerow(['',term,'da_validare',count,'Giornali selezionati'])
    print(f'{len(records)} righe lette; proposte salvate in {output}')
    for w in warnings:
        print(w)

if __name__ == '__main__':
    main()
