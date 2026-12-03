# Collaudo Suite 2.1.1 — Analyzer semantico e memoria

## Avvio rapido

Il motore predefinito ad ogni apertura del programma è **Semantico ONNX - consigliato**. Il profilo iniziale è Bilanciato (keyword 70, gruppi 75, minimo 2). Non occorre scegliere il dizionario: viene utilizzato il CSV incluso, `collaudo_suite/assets/Dizionario_tecnico.csv`, con le 156 associazioni del progetto ricevuto (153 validate e 3 inattive al momento della release di sviluppo).

1. Installare le dipendenze nell'ambiente Python 3.11+: `python -m pip install -r requirements.txt`.
2. Conservare il modello già scaricato nella cartella `models/MiniLM` accanto a `run_suite.py`. La cartella deve contenere **entrambi** i file indicati sotto. Nella versione installata Windows il percorso automatico consigliato è `%LOCALAPPDATA%/CollaudoSuite/models/MiniLM` (è accettato anche `models/MiniLM` accanto all'eseguibile). Un percorso personalizzato può essere selezionato e viene memorizzato. Il pulsante Rileva cartella modello ripristina la ricerca automatica.
3. Avviare `python run_suite.py`. Il modello viene caricato solo al momento dell'analisi ONNX, non all'apertura della suite. Se manca un file, viene mostrato un errore esplicito, senza passaggio automatico al motore classico.
4. Configurare foglio, colonne e riga iniziale dal menu Strumenti > Origine dati e foglio Excel; selezionare i giornali Excel e il periodo nella barra laterale. Premere Analizza e verificare risultati e fonti prima di inviarli alla Checklist.

### File del modello

- [model_quint8_avx2.onnx](https://huggingface.co/sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2/resolve/main/onnx/model_quint8_avx2.onnx) (circa 118 MB; non incluso nello ZIP né nell'installer).
- [tokenizer.json](https://huggingface.co/sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2/resolve/main/tokenizer.json) (circa 9 MB; nella sorgente ricevuta è già presente, verificato con SHA-256).

Entrambi i file sono verificati con SHA-256 prima dell'inferenza. Se la versione del file remoto cambia, non aggirare il controllo: procurarsi la revisione corrispondente o verificare la nuova versione prima di aggiornare gli hash nel codice. L'errore mostra valore atteso e rilevato. Non è previsto download automatico. L'analisi e la memoria funzionano offline; l'updater originale della suite rimane attivo.

## Motori e profili

ONNX usa MiniLM multilingue quantizzato su CPU, batch di 16, due thread, massimo 128 token per frase. Niente modello generativo o PyTorch. Lo stemming è disattivato nel motore semantico; il confronto usa il testo originale con le sostituzioni del dizionario. Il punteggio combina **80% similarità coseno + 20% similarità testuale RapidFuzz**. Il controllo testuale riduce il peso di associazioni vaghe, ma non costituisce una verifica di equivalenza tecnica. Le corrispondenze esatte ricevono 100. Le soglie sono iniziali, da calibrare.

| Profilo ONNX | Keyword | Gruppi | Min. occorrenze |
| --- | ---: | ---: | ---: |
| Ampio | 60 | 65 | 2 |
| Bilanciato | 70 | 75 | 2 |
| Restrittivo | 80 | 85 | 3 |

I profili cambiano solo i parametri del motore selezionato. Il motore **Classico (senza ONNX)** rimane disponibile per emergenza e confronto con i report precedenti; conserva i propri profili e lo stemming opzionale. Le modalità Fuzzy e Jaccard non sono più selezionabili singolarmente nell'interfaccia, ma le funzioni restano nel codice per il motore classico e la compatibilità. Il classico non utilizza dizionario o memoria. Le soglie dei due motori non sono confrontabili direttamente. Il motore scelto per l'analisi è riportato nei Metadati.

Il complete-link raggruppa solo descrizioni coerenti tra tutte le coppie. Allarmi esplicitamente differenti, condizioni override esplicitamente diverse, documenti elettrici/meccanici esplicitamente differenti ed espressioni identiche salvo negazione esplicita sono esclusi. Le regole non coprono tutte le possibili incompatibilità. Le descrizioni originali identiche (salvo maiuscole e spazi) vengono confrontate una sola volta e tutte le occorrenze restano conteggiate; massimo 20.000 righe, costo di confronto ancora quadratico nel numero di descrizioni distinte, senza matrice NxN in memoria. L'ordine delle descrizioni è stabilizzato per testo; il clustering resta greedy e non garantisce il raggruppamento globalmente ottimo.

## Dizionario tecnico

Viene letto automaticamente il file incluso nella versione 2.1.1. Il nome operativo è sempre `Dizionario_tecnico.csv`. Il file dell'utente presente nello ZIP è mantenuto senza alterare gli stati di validazione. Solo gli stati `approvato` o `validato` sono utilizzati, anche per il file incluso. Per usare il dizionario SharePoint, sincronizzare la raccolta autorizzata con OneDrive e scegliere il CSV esterno. Questo sostituisce il file incluso e viene riletto a ogni analisi; non viene modificato automaticamente. Il pulsante **Usa dizionario incluso** ripristina il default. La preferenza del dizionario esterno è memorizzata dalla 1.8, senza ereditare automaticamente il vecchio percorso 1.7.

Formato UTF-8: `termine;variante;stato;fonte` (una variante per riga). La schermata mostra regole attive e inattive. Il foglio Metadati registra percorso e SHA-256 effettivo, numero di regole e modello. Il Dettaglio riporta sia testo originale sia testo effettivamente normalizzato. I Metadati includono dictionary_rows_changed (numero di righe modificate dal dizionario, rispetto a testo ripulito da maiuscole e spazi). Non è stata effettuata una sincronizzazione diretta SharePoint.

## Memoria delle associazioni validate

**Novità 2.1:** selezionare più righe (Ctrl/Shift + clic), premere **Crea concetto** e assegnare un nome tecnico, oppure **Aggiungi a concetto esistente**. In **Gestisci concetti** si possono rinominare, unire, eliminare e rimuovere membri. Il suggerimento ONNX confronta anche le descrizioni salvate non presenti nell'analisi corrente: va approvato manualmente. Concetti differenti sono mantenuti separati; una descrizione ha una sola appartenenza. I nomi sono riportati nella sintesi e nel foglio Concetti; le descrizioni originali rimangono in Dettaglio. La migrazione conserva tutte le decisioni precedenti.

La memoria è distinta dal dizionario: registra concetti nominati con più descrizioni originali e decisioni a coppie, non sinonimi globali. È attiva di default nel raggruppamento ONNX e non altera i testi o le fonti originali. Non è utilizzata nella ricerca per keyword né nel motore classico.

1. Eseguire un'analisi, anche se non sono emersi gruppi.
2. Aprire la scheda **Memoria associazioni**. La tabella superiore include tutte le descrizioni ammissibili, anche quelle non raggruppate; mostra gruppo, prima fonte e numero di occorrenze della descrizione. Usare il filtro se necessario.
3. Selezionare due righe differenti con Ctrl + clic, leggere i testi e la fonte. Premere **Conferma associazione** se appartengono alla stessa anomalia tecnica, oppure **Separa / non associare** se non devono essere raggruppate. Confermare il dialogo. La decisione sostituisce un'eventuale decisione precedente sulla stessa coppia.
4. Rieseguire l'analisi ONNX. Le conferme esplicite ricevono precedenza e superano la sola soglia di similarità; i rifiuti impediscono l'unione. I vincoli tecnici e la coerenza di tutte le coppie prevalgono: una conferma non obbliga a creare un gruppo incoerente. Non si presume che A=B e B=C implichino A=C. Se il gruppo non raggiunge il minimo di occorrenze non viene esportato.
5. La tabella inferiore mostra le associazioni salvate e l'esito nell'ultima analisi. Per eliminare una decisione, selezionarla e premere **Revoca decisione selezionata**. I report già generati non cambiano retroattivamente. La checkbox **Usa memoria associazioni validate** permette di confrontare lo stesso corpus con o senza decisioni umane.

Le decisioni sono persistenti in SQLite, Windows: `%LOCALAPPDATA%/CollaudoSuite/associations.sqlite3`; su altri sistemi: `~/.local/share/CollaudoSuite/associations.sqlite3` (o LOCALAPPDATA se impostata). Non vengono distribuite nell'installer. Il database è locale all'utente, non condiviso su SharePoint, non contiene approvazioni automatiche. Conservare copie di backup in un'area aziendale autorizzata con il programma chiuso. Le decisioni sono applicate solo a coppie identiche dopo normalizzazione di maiuscole/spazi; una frase nuova simile deve essere valutata dall'embedding e, se necessario, validata di nuovo. La memoria non addestra il modello. Verificare che descrizioni generiche abbiano lo stesso significato tra modelli macchina diversi.

Il report Excel aggiunge il foglio **Memoria** se entrambe le descrizioni di almeno una decisione sono presenti. Registra esito, gruppi e decisione. Una conferma non applicata genera un avviso. Il Dettaglio distingue il punteggio algoritmico dalla similarità effettiva usata per il raggruppamento (100 in caso di conferma diretta). Il checksum dello snapshot delle decisioni consente di riprodurre le condizioni dell'analisi se il database viene conservato.

## Classificazione tecnica e priorità (2.0)

Regole deterministiche incluse in `collaudo_suite/assets/Regole_classificazione.json` (schema 1). La classificazione è multietichetta; la priorità proposta è Non determinata, Da verificare oppure Prioritaria. Un gruppo eredita le categorie dei membri e il livello più alto. Le evidenze riportano i pattern intercettati. Non determinata non equivale a rischio basso: lo screening non sostituisce la valutazione del rischio né il collaudo.

La scheda **Da riesaminare** mostra righe non raggruppate e righe con indicatori di attenzione; in ricerca keyword solo le corrispondenze segnalate. Il report Excel aggiunge il foglio omonimo se ci sono righe. Le segnalazioni non raggruppate con priorità proposta vengono incluse fra i controlli candidati, inizialmente deselezionate. Validarle prima del trasferimento. La sintesi aggiunge INCIDENZA FILE (%), calcolata sui file distinti con almeno una riga ammissibile (non necessariamente macchine distinte).

Per personalizzare le regole copia il JSON, modifica le espressioni regolari e selezionalo in Strumenti > Regole classificazione e priorita. Il percorso e il checksum sono registrati nei Metadati. I livelli ammessi per le regole sono Da verificare e Prioritaria. Nessuna modifica automatica del file condiviso.

## Estrazione e confronto

Per estrarre candidati terminologici, senza modificare il dizionario:

```bat
python tools\estrai_termini.py "C:\Giornali\Giornale_1.xlsx" "C:\Giornali\Giornale_2.xlsx" --output proposte.csv --minimo 2
```

La proposta automatica non stabilisce sinonimi; compilare il termine canonico e validare manualmente prima di importare nel dizionario.

Per confrontare i profili sullo stesso insieme di file, senza applicare le decisioni della memoria al raggruppamento:

```bat
python tools\valuta_profili.py "C:\Giornali\Giornale_1.xlsx" "C:\Giornali\Giornale_2.xlsx" --output benchmark.csv
```

Con `--memory-db` seguito dal percorso del database si ottiene anche una valutazione delle coppie già etichettate presenti nei dati (precisione/recall sulle sole coppie note, non sull'intero campione). Vedere `--help` per configurazione di foglio/colonne/periodo, dizionario e modello. Il benchmark non scrive nella memoria e non è una dimostrazione di qualità se il campione di etichette è piccolo o selezionato.

## Verifiche e limiti di questa versione

Versione di sviluppo 2.1.1, non pubblicata. Sono stati eseguiti i test automatici del core e dell'integrazione con vettori sintetici, inclusa la persistenza della memoria e l'esportazione. Il file tokenizer ricevuto ha checksum corretto. La prova reale del modello, la GUI PySide6 e l'installer Windows richiedono l'ambiente di destinazione. I pesi/soglie proposti non derivano da un benchmark reale ONNX. Conservare la versione precedente per confronto e validare le anomalie e i controlli, specialmente quelli di sicurezza. La guida PDF generale è aggiornata alla 2.1.1; il pulsante `?` dell’Analyzer, F1 e Aiuto > Guida aprono lo stesso PDF.
