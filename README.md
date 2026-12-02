# Collaudo Suite — 1.6.0

Applicazione desktop Python/PySide6 per il collaudo software: analizza anomalie ricorrenti da file Excel, le trasforma in controlli operativi e le integra nella checklist insieme alle segnalazioni MAP.

**Versione corrente:** 1.6.0 — la fonte ufficiale è [version.txt](version.txt).
**Autore:** Enrico Martini.

## Download e requisiti

- [Ultima release Windows](https://github.com/enkas79/Collaudo_Suite/releases/latest): scaricare l'installer della versione disponibile.
- Per l'esecuzione da sorgente: Python 3.11 o superiore, PySide6 e dipendenze in `pyproject.toml` / `requirements.txt`.
- La distribuzione automatica dell'installer è attualmente prevista per Windows.

## Funzionalità

### Analyzer

- Analisi di uno o più file Excel, con configurazione del foglio, delle colonne del testo e della data e della riga iniziale.
- Ricerca per parole chiave e raggruppamento delle anomalie per similarità, con soglie e numero minimo di occorrenze configurabili.
- Filtro temporale, anche senza limite; riepilogo delle occorrenze, date e codici tecnici, grafico e report.
- Generazione di suggerimenti di controllo, selezione e invio diretto alla Checklist.
- Analisi annullabile e salvataggio delle preferenze.

### Checklist

- Importazione delle segnalazioni MAP da un file riepilogativo Excel locale, con filtro per Commercial code e periodo.
- Periodi di 1, 3, 6 o 12 mesi oppure **Nessun limite**. Con un periodo limitato, le date sono riferite alla data di collaudo e gli estremi sono inclusi.
- Selezione del numero di MAP e integrazione dei controlli Analyzer; importazione di controlli da XLSX, CSV e JSON.
- Compilazione degli esiti Pass / No pass, note, riepilogo e apertura dei link associati ai ticket.
- Salvataggio e riapertura dei lavori `.rcl.json`, rilevazione delle modifiche non salvate e autosalvataggio in una cartella dedicata.
- Esportazione e stampa PDF in background.

L'integrazione diretta con l'API JARVIS non è più disponibile dalla versione 1.5.0. Utilizzare il file MAP Excel. I riferimenti storici a JARVIS nel changelog non descrivono funzionalità attuali.

## Novità della versione 1.6.0

Menu Profilo di ricerca in Analyzer. Tutti i parametri restano modificabili; il profilo viene riconosciuto dai valori effettivi, anche al riavvio. Il periodo e la sorgente dati restano indipendenti.

| Profilo | Keyword | Gruppi | Min. occ. | Limite n² | Max bucket |
| --- | ---: | ---: | ---: | ---: | ---: |
| Ampio | 50 | 45 | 2 | 5000 | 2000 |
| Bilanciato | 65 | 55 | 2 | 5000 | 1500 |
| Restrittivo | 85 | 80 | 3 | 1800 | 900 |

I tre profili usano algoritmo Combinato e stemming italiano. Personalizzato mantiene i valori correnti. Nessuna nuova dipendenza AI.

## Novità della versione 1.5.0

- Rimossa l'integrazione JARVIS API e il relativo selettore della sorgente MAP; compatibilità in lettura con i lavori precedenti che contengono la chiave `map_source`.
- Corretti gli spinbox di Analyzer e Checklist, con frecce grafiche dedicate e spazio sufficiente per il valore numerico.
- Analyzer: lettura delle sole colonne Excel necessarie e cache della conversione delle date; avvisi per date non interpretabili o colonne mancanti.
- Raggruppamento delle anomalie affinato mediante verifica della coerenza dei membri con il rappresentante del gruppo, per ridurre le associazioni spurie per concatenazione.
- Codici tecnici riportati nei risultati e nei controlli suggeriti; preferenze Analyzer persistenti.
- Checklist: cache dei metadati MAP invalidata al cambiamento del file; miglioramenti nella gestione delle modifiche e dell'autosalvataggio.
- Aggiornamenti Windows: generazione del checksum SHA-256 dell'installer nella CI e verifica durante il download quando il checksum è disponibile; un hash non corrispondente interrompe l'aggiornamento.
- Guida PDF aggiornata, rimozione di codice e documenti obsoleti, ampliamento dei test di regressione per core, GUI e updater.

## Versioni intermedie

- **1.4.2:** opzione Nessun limite nei periodi temporali di Analyzer e MAP.
- **1.4.3–1.4.5:** correzioni progressive della visibilità dei valori e delle frecce degli spinbox Analyzer.
- **1.4.6:** rimozione di documentazione progettuale SharePoint relativa a una funzionalità mai implementata.

## Flusso operativo

1. Aprire Analyzer, selezionare i file Excel e configurare le colonne e i criteri di analisi.
2. Avviare l'analisi, verificare i risultati e selezionare i controlli da inviare alla Checklist.
3. Nella Checklist compilare l'intestazione e la data di collaudo, scegliere il file MAP Excel, il Commercial code e il periodo.
4. Premere **Estrai / Aggiorna anteprima**, compilare gli esiti e le note.
5. Salvare il lavoro e produrre il PDF.

Esempio di filtro MAP: data collaudo 24/07/2026 e periodo 1 mese includono le date dal 24/06/2026 al 24/07/2026. Con Nessun limite il vincolo temporale è disattivato.

## Installazione da sorgente

```bat
py -3.11 -m venv .venv
.venv\Scripts\activate
python -m pip install -r requirements.txt
python run_suite.py
```

In alternativa, nell'ambiente Python attivo:

```bat
python -m pip install -e .
collaudo-suite
```

## Sviluppo e test

```bat
python -m pip install -e ".[dev]"
python -m pytest
```

I test in `tests/` coprono logica di analisi, MAP, GUI, aggiornamenti e rimozione delle funzionalità obsolete. La guida operativa è disponibile dal menu Aiuto (F1) o nel [PDF integrato](collaudo_suite/assets/Guida_operativa_Collaudo_Suite.pdf). Per rigenerarla: `python tools/build_help_pdf.py`.

## Architettura

| Percorso | Responsabilità |
| --- | --- |
| `collaudo_suite/main.py` | Finestra principale, navigazione e aggiornamenti |
| `collaudo_suite/analyzer/` | Caricamento Excel, analisi, similarità, report e GUI |
| `collaudo_suite/checklist/` | Estrazione MAP, checklist, salvataggio e PDF |
| `collaudo_suite/control_exchange.py` | Scambio e deduplicazione dei controlli |
| `collaudo_suite/updater.py` | Verifica release, download e integrità installer |
| `collaudo_suite/styles.py` | Stili Qt centralizzati |
| `tests/` | Test automatici |

## Build e release

Eseguire `build_windows.bat` per generare l'eseguibile in `dist/CollaudoSuite/CollaudoSuite.exe`.

Il [workflow GitHub Actions](.github/workflows/build-installers.yml) si avvia manualmente o con push su master che modificano `version.txt`, le icone dell'app, lo script NSIS o `build_windows.bat`. Usa Python 3.11, PyInstaller e NSIS, pubblicando una release `v<versione>` con installer e relativo file `.sha256`.

La suite verifica gli aggiornamenti in background all'avvio o dal menu Aiuto. Su Windows può scaricare e avviare l'installer. Il checksum verifica l'integrità quando disponibile; non equivale a una firma digitale.

## Scorciatoie

- F1: Guida
- Ctrl+S: Salva lavoro
- Ctrl+Shift+S: Salva lavoro con nome
- Ctrl+O: Apri lavoro
- Ctrl+P: Stampa PDF
- Ctrl+Q: Esci

## Changelog storico

## Modifiche della versione 1.3.1

- nuova icona dell'applicazione (finestra, barra delle applicazioni, eseguibile e installer), generata da `tools/build_icon.py` in `collaudo_suite/assets/app_icon.png` / `app_icon.ico`;
- autore indicato in *Aiuto > Informazioni*, nei metadati del pacchetto e nell'installer: **Enrico Martini**.

## Modifiche della versione 1.3.0 (storico)

- rimossa la checklist fissa interna (`Check list.docx`): la checklist è ora composta solo dalle segnalazioni MAP estratte e dai controlli importati dall'Analyzer; nei lavoro `.rcl.json` salvati con versioni precedenti le righe "Fisso" vengono ignorate all'apertura;
- la **Guida** apre un manuale PDF integrato (`collaudo_suite/assets/Guida_operativa_Collaudo_Suite.pdf`) con scorrimento e zoom; il PDF si rigenera da `collaudo_suite/help_dialog.py` con `python tools/build_help_pdf.py`;
- JARVIS (integrazione poi rimossa nella 1.5.0): il codice commerciale viene letto dal campo nativo OmniSearch `propertydefinition_2674/matnr` e la ricerca usa il filtro Commercial code dell'API; scartati i riferimenti opachi (`DatasetElement_…`) come codici; se la cache Excel è aperta in un altro programma, viene salvata con un nuovo nome invece di fallire;
- Checklist: sezioni JARVIS ed Excel mostrate solo per la sorgente selezionata, riepilogo con conteggi Pass / No pass / da verificare, celle esito colorate, link ticket ricavato dalla cella visibile;
- menu *Strumenti*: la voce diventa **Info file MAP**.

## Modifiche della versione 1.2.0

- corretto il popup delle tendine nella barra laterale dell'Analyzer (*Anomalie negli ultimi*, algoritmo di analisi): le opzioni erano bianche su fondo chiaro e quindi illeggibili; ora il popup usa la palette scura della barra laterale;
- barra dei menu riorganizzata: **File** (gli stessi comandi della toolbar), **Strumenti** (*Info file interni*) e **Aiuto** con *Guida* (F1), *Controlla aggiornamenti* e *Informazioni su Collaudo Suite* (autore e versione letta da `version.txt`);
- aggiornamento dall'app: su Windows il pulsante **Scarica e installa** scarica in background l'installer della nuova release (con avanzamento e possibilità di annullare), salva il lavoro, chiude la suite e avvia l'installazione;
- *Esporta PDF* e *Stampa PDF* generano il file in un thread separato: l'interfaccia non si blocca più durante la creazione del PDF;
- stili dell'interfaccia (QSS) centralizzati nel modulo `collaudo_suite/styles.py`;
- `pyproject.toml` legge la versione da `version.txt`.

## Modifiche della versione 1.1.9

- corretto un crash ("Internal C++ object (UpdateCheckWorker) already deleted") che si verificava premendo **Verifica aggiornamenti** dopo il primo controllo (automatico o manuale): lo stato del controllo ora è tracciato con un flag dedicato invece di interrogare un `QThread` potenzialmente già distrutto da `deleteLater`.

## Modifiche della versione 1.1.8

- aggiunta la verifica automatica degli aggiornamenti: all'avvio la suite controlla in background (senza bloccare la GUI) l'ultima release pubblicata su GitHub e, se disponibile una versione più recente, propone di aprire la pagina di download;
- aggiunta la voce di menu **Verifica aggiornamenti** per lanciare il controllo manualmente in qualsiasi momento;
- la versione dell'applicazione viene ora letta dinamicamente da `version.txt` nella root del progetto (o nella cartella dell'eseguibile per le build Windows), anziché essere fissata nel codice;
- aggiunto il workflow GitHub Actions `.github/workflows/build-installers.yml`: a ogni push su `master` che tocca `version.txt` (o manualmente), compila l'eseguibile Windows con PyInstaller, genera l'installer NSIS `CollaudoSuite-Setup-<versione>.exe` (script in `packaging\windows\installer.nsi`) e pubblica automaticamente una GitHub Release (tag `v<versione>`) con l'installer allegato — è la release che la verifica aggiornamenti nell'app va a controllare.

## Modifiche della versione 1.1.7

- aggiunta configurazione `pyproject.toml` con dipendenze, entry point `collaudo-suite` e dati package inclusi;
- corretto il caching del file MAP: se il riepilogativo Excel viene sostituito o aggiornato mantenendo lo stesso percorso, la checklist rilegge i dati aggiornati;
- aggiunto test di regressione per verificare che la cache MAP si invalidi quando il file cambia;
- mantenuta compatibilità con `python run_suite.py` e con il flusso di build Windows esistente.

## Modifiche della versione 1.1.6

- aggiunta la scelta del periodo temporale MAP: **1 mese, 3 mesi, 6 mesi oppure 1 anno**;
- il periodo viene calcolato a ritroso usando come riferimento la **Data di collaudo** dell'intestazione;
- sono inclusi i MAP con data compresa tra il limite iniziale e il giorno del collaudo, estremi inclusi;
- i MAP successivi alla data del collaudo e quelli senza una data valida vengono esclusi;
- riconoscimento automatico delle principali colonne data, tra cui `Last Modify`, `Last Modified`, `Data ultima modifica`, `Created Date`, `Data ticket` e `Data`;
- periodo selezionato memorizzato nelle preferenze e nei file lavoro `.rcl.json`;
- mantenute le funzioni della 1.1.5: collegamento ticket con un clic, ordinamento decrescente, toolbar superiore, Salva e Salva con nome.

Il valore predefinito e **1 anno**, per ridurre il rischio di restringere eccessivamente il pool MAP al primo utilizzo.

