from __future__ import annotations

from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QTabWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)


class SuiteHelpDialog(QDialog):
    """Guida operativa unificata di Collaudo Suite."""

    def __init__(self, parent: QWidget | None = None, initial_tab: int = 0) -> None:
        super().__init__(parent)
        self.setWindowTitle("Guida operativa - Collaudo Suite")
        self.resize(940, 720)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._page(self._workflow_html()), "Processo completo")
        self.tabs.addTab(self._page(self._analyzer_html()), "Analyzer")
        self.tabs.addTab(self._page(self._memory_html()), "Memoria e priorità")
        self.tabs.addTab(self._page(self._controls_html()), "Controlli")
        self.tabs.addTab(self._page(self._checklist_html()), "Checklist")
        self.tabs.addTab(self._page(self._save_output_html()), "Salvataggio e PDF")
        self.tabs.addTab(self._page(self._method_html()), "Metodo e limiti")
        self.tabs.setCurrentIndex(max(0, min(initial_tab, self.tabs.count() - 1)))
        layout.addWidget(self.tabs, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    @staticmethod
    def _page(html: str) -> QTextBrowser:
        browser = QTextBrowser()
        browser.setOpenExternalLinks(True)
        browser.setHtml(html)
        return browser

    @staticmethod
    def _base(body: str) -> str:
        return f"""
        <html><head><style>
        body {{ font-family: Arial, sans-serif; font-size: 10.5pt; color: #243442; line-height: 1.45; }}
        h1 {{ color: #22313f; font-size: 19pt; margin: 0 0 10px 0; }}
        h2 {{ color: #2878a8; font-size: 13.5pt; margin-top: 18px; }}
        h3 {{ color: #334e5c; font-size: 11.5pt; margin-top: 14px; }}
        table {{ border-collapse: collapse; width: 100%; margin: 8px 0 14px 0; }}
        th, td {{ border: 1px solid #d7dfe5; padding: 7px; vertical-align: top; }}
        th {{ background: #edf4f8; color: #22313f; }}
        code {{ background: #edf1f4; padding: 1px 4px; border-radius: 3px; }}
        .flow {{ background: #eef6fb; border: 1px solid #b9d9ec; padding: 11px; border-radius: 7px; font-weight: bold; }}
        .warn {{ background: #fff5d9; border: 1px solid #efd183; padding: 10px; border-radius: 7px; }}
        .ok {{ background: #eaf7ef; border: 1px solid #b7ddc4; padding: 10px; border-radius: 7px; }}
        .step {{ color: #2878a8; font-weight: bold; }}
        </style></head><body>{body}</body></html>
        """

    @classmethod
    def _workflow_html(cls) -> str:
        return cls._base("""
        <h1>Processo completo di Collaudo Suite</h1>
        <p>Collaudo Suite collega l'analisi delle anomalie alla compilazione della checklist di collaudo. Questa guida descrive il flusso completo e le due modalita di lavoro: analisi storica delle anomalie e preparazione del verbale di collaudo.</p>
        <div class="flow">File anomalie Excel &rarr; Analyzer &rarr; Controlli operativi &rarr; Checklist &rarr; Pass/No pass &rarr; Salvataggio lavoro &rarr; PDF finale</div>

        <h2>Flusso consigliato</h2>
        <ol>
          <li><span class="step">Apri Analyzer</span> e carica uno o più file Excel contenenti anomalie, segnalazioni o punti aperti.</li>
          <li>Configura il foglio e le colonne in Strumenti &gt; Origine dati e foglio Excel. Imposta il periodo storico nella schermata Analyzer e avvia l'analisi.</li>
          <li>Esamina i gruppi e la scheda Da riesaminare; valida le associazioni e trasforma le anomalie rilevanti in controlli tecnici verificabili.</li>
          <li>Seleziona i controlli validi e usa <b>Invia alla Checklist</b>, oppure esportali in Excel per un uso successivo.</li>
          <li><span class="step">Apri Checklist</span>, compila l'intestazione e configura l'eventuale estrazione MAP.</li>
          <li>Genera l'anteprima: il programma unisce i controlli MAP e quelli importati da Analyzer. I MAP sono filtrati prima per codice commerciale e periodo, poi campionati casualmente.</li>
          <li>Registra per ogni riga l'esito <b>Pass</b> o <b>No pass</b> e le eventuali note.</li>
          <li>Salva il lavoro per poterlo riprendere oppure esporta/stampa il PDF finale.</li>
        </ol>

        <h2>Origine dei controlli</h2>
        <table>
          <tr><th>Gruppo</th><th>Origine</th><th>Funzione</th></tr>
          <tr><td>MAP</td><td>File MAP scelto dall'utente o file interno</td><td>Segnalazioni estratte casualmente e filtrate per Commercial code.</td></tr>
          <tr><td>Analyzer</td><td>Anomalie ricorrenti analizzate</td><td>Controlli aggiuntivi derivati dall'esperienza e dai problemi reali.</td></tr>
        </table>
        <div class="ok"><b>Obiettivo:</b> trasformare le anomalie ricorrenti in verifiche preventive tracciabili durante i collaudi successivi.</div>

        <h2>Orientarsi nell'applicazione</h2>
        <p>Dalla scheda Home si apre Analyzer o Checklist. Il menu <b>File</b> ripropone i comandi principali; <b>Strumenti &gt; Info file MAP</b> mostra i dati delle risorse locali; <b>Strumenti &gt; Origine dati e foglio Excel</b> configura le sorgenti Analyzer; <b>Strumenti &gt; Regole classificazione e priorita</b> seleziona le regole JSON. <b>Aiuto &gt; Guida</b> apre questo manuale. F1 apre la guida. Le icone della barra superiore mostrano il nome del comando al passaggio del mouse.</p>
        """)

    @classmethod
    def _analyzer_html(cls) -> str:
        return cls._base("""
        <h1>Analyzer: impostazione e analisi</h1>
        <h2>1. Prima configurazione del motore ONNX</h2>
        <p>Il motore <b>Semantico ONNX - consigliato</b> è predefinito ad ogni apertura. Utilizza MiniLM multilingue quantizzato su CPU, non un LLM generativo. I dati dei giornali non vengono inviati a servizi AI esterni.</p>
        <p>Per avviare da sorgente, installa le dipendenze nell'ambiente Python 3.11 o superiore con <code>python -m pip install -r requirements.txt</code>. Avvia poi <code>python run_suite.py</code>.</p>
        <p>Posiziona entrambi i file del modello nella cartella <code>models/MiniLM</code> accanto a run_suite.py. Nella versione installata, usa <code>%LOCALAPPDATA%/CollaudoSuite/models/MiniLM</code> oppure la cartella models/MiniLM accanto all'eseguibile. Il modello non è incluso nell'installer; il tokenizer è incluso nel pacchetto sorgente di questa release.</p>
        <ul>
          <li><code>model_quint8_avx2.onnx</code> (circa 118 MB)</li>
          <li><code>tokenizer.json</code> (circa 9 MB)</li>
        </ul>
        <p>Repository ufficiale: sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2 su Hugging Face. I file e i collegamenti di download sono indicati in GUIDA_SEMANTICA.md. Usa <b>Rileva cartella modello</b> oppure <b>Scegli cartella modello</b> per impostare un percorso diverso. Il programma verifica i checksum SHA-256 prima dell'inferenza. Se manca un file o il checksum non coincide, risolvi l'errore senza disattivare la verifica.</p>
        <div class="ok"><b>Dizionario automatico:</b> il CSV incluso Dizionario_tecnico.csv viene caricato senza configurazione. Il file contiene 156 associazioni (153 attive, 3 inattive al rilascio). Per un CSV condiviso, usa Scegli dizionario CSV e seleziona il file nella cartella SharePoint sincronizzata tramite OneDrive. Solo stati approvato e validato sono applicati.</div>
        <h2>2. Impostazione origine dati e foglio Excel</h2>
        <p>Apri <b>Strumenti &gt; Origine dati e foglio Excel</b>. Le impostazioni vengono memorizzate quando premi Salva impostazioni; Annulla ripristina i valori precedenti. Nella barra laterale compare un riepilogo della sorgente attiva.</p>
        <table>
          <tr><th>Campo</th><th>Default</th><th>Significato</th></tr>
          <tr><td>Riga start</td><td>14</td><td>Prima riga da leggere; accetta anche B14.</td></tr>
          <tr><td>Col. analisi</td><td>B</td><td>Colonna della descrizione.</td></tr>
          <tr><td>Col. data</td><td>E</td><td>Colonna data. Necessaria se il periodo è limitato.</td></tr>
          <tr><td>Foglio Excel</td><td>Punti Aperti</td><td>Nome del foglio da leggere.</td></tr>
          <tr><td>Tutti i fogli</td><td>No</td><td>Abilitalo solo se i fogli sono omogenei.</td></tr>
        </table>
        <hr class="pagebreak" />
        <h2>3. Esecuzione dell'analisi</h2>
        <ol>
          <li>Premi Seleziona file Excel e scegli uno o più giornali .xlsx, .xls o .xlsm.</li>
          <li>Imposta Anomalie negli ultimi: 1, 3, 6, 12 mesi oppure Nessun limite. Con periodo limitato, si parte dal primo giorno del mese iniziale fino a oggi; le date mancanti, non valide o future sono escluse. Nessun limite disattiva il filtro temporale.</li>
          <li>Lascia vuota la parola chiave per cercare gruppi ricorrenti; inseriscila per cercare un tema preciso.</li>
          <li>Scegli il profilo e il minimo di occorrenze. I valori sono sempre modificabili.</li>
          <li>Premi Avvia analisi. Stop chiede l'interruzione; attendi la conclusione prima di riavviare.</li>
        </ol>
        <table>
          <tr><th>Profilo ONNX</th><th>Soglia keyword</th><th>Soglia gruppi</th><th>Min. occ.</th></tr>
          <tr><td>Ampio</td><td>60</td><td>65</td><td>2</td></tr>
          <tr><td>Bilanciato (iniziale)</td><td>70</td><td>75</td><td>2</td></tr>
          <tr><td>Restrittivo</td><td>80</td><td>85</td><td>3</td></tr>
        </table>
        <p>Una soglia maggiore tende a ridurre i falsi raggruppamenti, ma può perdere associazioni valide. Il minimo di occorrenze riguarda le righe, non il numero di macchine. Il motore Classico (senza ONNX) è disponibile per confronto o quando manca il modello; usa soglie proprie, stemming, limite n2 e max bucket, ma non il dizionario né la memoria. Fuzzy e Jaccard non sono modalità indipendenti nell'interfaccia.</p>
        <h2>4. Lettura ed esportazione</h2>
        <p>Report testuale mostra avanzamento e sintesi; Grafico mostra i primi 20 gruppi per frequenza; Controlli per Checklist consente la revisione dei controlli. Consulta anche Memoria associazioni e Da riesaminare. Esporta report in Excel, CSV, TXT o Word. Excel conserva Sintesi, Dettaglio, Metadati e, se presenti, Memoria e Da riesaminare.</p>
        <p>Nel report l'incidenza file (%) è il numero di file distinti del gruppo diviso per i file con almeno una riga ammissibile, non una percentuale di macchine necessariamente distinte. Il Dettaglio conserva il percorso, foglio, cella, testo originale e, in ONNX, testo normalizzato e punteggi. I Metadati registrano checksum e regole utilizzate; dictionary_rows_changed indica le righe effettivamente modificate dal dizionario.</p>
        """)

    @classmethod
    def _memory_html(cls) -> str:
        return cls._base("""
        <h1>Memoria, classificazione e priorità</h1>
        <h2>1. Creare e gestire concetti validati</h2>
        <p>La memoria ONNX conserva concetti nominati e decisioni a coppie. Non addestra la rete neurale; riconosce le descrizioni originali ignorando maiuscole e spazi.</p>
        <ol>
          <li>Esegui l'analisi e apri Memoria associazioni. Seleziona una o più descrizioni con Ctrl + clic (o Shift per intervalli), anche di gruppi diversi.</li>
          <li>Premi Crea concetto e inserisci un nome tecnico univoco, ad esempio Tenuta circuito lubrificazione. Oppure usa Aggiungi a concetto esistente.</li>
          <li>Apri Gestisci concetti per consultare i membri, rinominare, rimuovere descrizioni, eliminare o unire più concetti scegliendo il nome da conservare.</li>
          <li>Riesegui l'analisi ONNX. Il nome validato identifica il gruppo; i testi originali restano nel dettaglio. Concetti distinti non vengono uniti automaticamente.</li>
        </ol>
        <p>La colonna Concetto suggerito propone il concetto più simile sopra soglia, anche se le descrizioni già memorizzate non sono nei giornali correnti. Il punteggio è una similarità, non una probabilità. Per memorizzare la nuova descrizione occorre confermarla tramite Aggiungi a concetto esistente.</p>
        <p>Per una singola coppia, seleziona due righe e usa Conferma associazione oppure Separa / non associare; per annullare una decisione usa Revoca decisione selezionata. Le coppie preesistenti restano disponibili. Per separare due membri dello stesso concetto, rimuovi prima il membro da separare.</p>
        <p>Le conferme superano la soglia ma non i vincoli tecnici o i rifiuti già registrati. Ogni descrizione può appartenere a un solo concetto. Il minimo di occorrenze continua a valere. Il foglio Concetti mostra nomi, suggerimenti, testi e fonti; il foglio Memoria riporta le decisioni a coppie. Le nuove decisioni non alterano report già prodotti.</p>
        <p>Il database locale è <code>%LOCALAPPDATA%/CollaudoSuite/associations.sqlite3</code>. Esegui il backup a programma chiuso. L'aggiornamento mantiene le decisioni della 2.0. Disabilita Usa memoria associazioni validate per confrontare l'algoritmo senza memoria; ricerca keyword e motore classico non la utilizzano.</p>
        <hr class="pagebreak" />
        <h2>2. Classificazione e priorità proposte</h2>
        <p>Le regole incluse riconoscono categorie (meccanica, geometria/metrologia, elettrica, software/CNC, impianti, lubrificazione, sicurezza, documentazione e visione/laser). Una descrizione può appartenere a più categorie. Le categorie sono proposte, non diagnosi di causa.</p>
        <table>
          <tr><th>Livello</th><th>Interpretazione</th></tr>
          <tr><td>Prioritaria</td><td>Un pattern esplicito suggerisce un'anomalia da valutare tempestivamente (es. movimento non comandato, emergenza non funzionante).</td></tr>
          <tr><td>Da verificare</td><td>Il testo contiene indicatori da esaminare, es. interblocchi, collisioni, override, allarmi numerici o STOP NC.</td></tr>
          <tr><td>Non determinata</td><td>Nessuna regola di priorità attivata. Non equivale a rischio basso o assenza di pericolo.</td></tr>
        </table>
        <p>Ogni segnalazione è classificata separatamente; un gruppo eredita le categorie presenti e il livello proposto più alto. Le evidenze indicano i termini intercettati, non una prova di causa o gravità.</p>
        <div class="warn"><b>Importante:</b> la classificazione è uno screening lessicale configurabile, non una valutazione del rischio. Può produrre falsi positivi e falsi negativi. Non sostituisce i controlli di sicurezza previsti, i criteri di collaudo né l'approvazione tecnica.</div>
        <h2>3. Righe da riesaminare e regole personalizzate</h2>
        <p>La scheda Da riesaminare include tutte le righe non raggruppate e tutte quelle con indicatori di attenzione. Filtra per Prioritarie, Da verificare o Non raggruppate. La ricerca keyword mostra solo le corrispondenze con indicatori. Leggi la descrizione e la fonte prima di decidere.</p>
        <p>Le segnalazioni non raggruppate con priorità proposta diversa da Non determinata sono disponibili come controlli aggiuntivi, inizialmente deselezionati, in Controlli per Checklist. Selezionale solo dopo validazione. Le altre righe restano consultabili nel report e nella memoria.</p>
        <p>Per modificare le categorie o i criteri di attenzione, crea una copia di <code>collaudo_suite/assets/Regole_classificazione.json</code> (schema 1). Modifica le espressioni regolari nelle sezioni categorie e priorita; i livelli ammessi sono Prioritaria e Da verificare. Apri Strumenti &gt; Regole classificazione e priorita, seleziona il JSON e salva. Il pulsante Usa regole incluse ripristina il default. Il file e il relativo checksum sono registrati nel report.</p>
        """)

    @classmethod
    def _controls_html(cls) -> str:
        return cls._base("""
        <h1>Creazione dei controlli per la Checklist</h1>
        <p>Dopo l'analisi, il programma propone un testo di controllo per i gruppi selezionabili e per le righe singole con indicatori di attenzione (inizialmente deselezionate). Il testo e una bozza da validare, non una diagnosi automatica.</p>
        <h2>Come procedere</h2>
        <ol>
          <li>Apri la scheda <b>Controlli per Checklist</b>.</li>
          <li>Leggi il gruppo origine e verifica le righe dettagliate che lo compongono.</li>
          <li>Correggi il testo proposto rendendolo un'azione osservabile e verificabile.</li>
          <li>Mantieni, quando disponibile, il riferimento al ticket per la tracciabilità.</li>
          <li>Seleziona solo i controlli tecnicamente validi.</li>
          <li>Usa <b>Seleziona tutti</b> o <b>Deseleziona tutti</b> come punto di partenza, quindi premi <b>Invia alla Checklist</b> per il trasferimento diretto oppure esporta i controlli in Excel.</li>
        </ol>

        <h2>Regole di scrittura consigliate</h2>
        <table>
          <tr><th>Debole</th><th>Migliore</th></tr>
          <tr><td>Problema pressostato.</td><td>Verificare il corretto intervento del pressostato aria generale e la comparsa dell'allarme associato.</td></tr>
          <tr><td>Manca rondella.</td><td>Verificare la presenza e il corretto montaggio della rondella prevista dal disegno.</td></tr>
          <tr><td>Controllare sensore.</td><td>Verificare attivazione, disattivazione e timeout del sensore nelle due posizioni di lavoro.</td></tr>
        </table>
        <div class="warn"><b>Controllo scientifico:</b> una ricorrenza statistica non dimostra da sola una causa comune. Prima di creare il controllo, verificare che le anomalie raggruppate descrivano realmente lo stesso fenomeno tecnico.</div>
        <h2>Duplicati</h2>
        <p>Durante il trasferimento alla Checklist, i controlli equivalenti già presenti vengono ignorati mediante confronto del testo normalizzato.</p>
        <p>Il trasferimento diretto porta alla scheda Checklist e aggiorna la tabella gia generata senza cancellare gli esiti degli altri controlli. L'importazione da file e disponibile in Checklist per Excel, CSV e JSON. Il pulsante <b>Svuota</b> rimuove i controlli Analyzer importati dalla sessione corrente; non modifica i file sorgente.</p>
        """)

    @classmethod
    def _checklist_html(cls) -> str:
        return cls._base("""
        <h1>Compilazione della Checklist</h1>
        <h2>1. Intestazione</h2>
        <p>Compila <b>Collaudatore</b>, <b>Reparto</b>, <b>Data</b> e <b>Numero Commessa</b>. Il pulsante <b>Today</b> imposta la data odierna. L'intestazione di un nuovo lavoro parte vuota; usa <b>Apri lavoro</b> per riprendere una sessione salvata.</p>


        <h2>2. Controlli MAP</h2>
        <ol>
          <li>Imposta il numero di segnalazioni da estrarre (predefinito 3); usa <b>0</b> per non aggiungere MAP.</li>
          <li>Scegli il filtro Commercial code: per esempio <b>NC300</b>, <b>GENYA</b>, <b>TRINITY</b>, <b>Tutti</b>, oppure digita una stringa personalizzata. La corrispondenza e per inclusione nel valore del codice commerciale: <code>300</code> trova, ad esempio, <code>NC30000068</code>. Non filtra per titolo o numero ticket.</li>
          <li>Scegli il periodo di 1, 3, 6 o 12 mesi oppure Nessun limite. Con periodo limitato, il riferimento e la <b>Data</b> del collaudo (non necessariamente oggi). Gli estremi sono inclusi: il limite iniziale si calcola a mesi di calendario e il giorno del collaudo e incluso. Le righe successive alla data di collaudo e le righe senza data valida sono escluse.</li>
          <li>Premi <b>Sfoglia...</b> e seleziona il riepilogativo Excel; se il percorso e vuoto viene usato il file MAP interno, se presente. Sono riconosciute intestazioni equivalenti a <code>Titolo</code>, <code>Commessa S Codice commerciale</code> e <code>Numero Ticket</code>, oltre a vari nomi per la data (ad esempio <code>Last Modify</code>, <code>Data ultima modifica</code>, <code>Created Date</code> o <code>Data ticket</code>).</li>
          <li>Le righe vengono filtrate per stato non escluso, titolo, data e codice commerciale; i duplicati vengono eliminati e il numero richiesto e campionato casualmente dal pool residuo. Ogni aggiornamento puo quindi restituire MAP diversi. Il riepilogo sopra la tabella riporta dimensione del pool, filtro, periodo, file usato ed eventuali avvisi.</li>
        </ol>

        <h3>Scaricare manualmente il file MAP da JARVIS</h3>
        <p>Puoi scaricare manualmente il riepilogativo Excel direttamente da JARVIS:</p>
        <ol>
          <li>Apri <b>Ticketing &gt; Ricevuti</b>.</li>
          <li>Apri il pannello <b>Filtra</b> e collega le condizioni con <b>AND</b>.</li>
          <li>Imposta <b>Linea di business</b> su <b>Uno tra</b> e scegli la linea corretta per il codice commerciale richiesto. La linea di business non e fissa e puo variare.</li>
          <li>Imposta <b>Commessa S - Codice commerciale</b> su <b>Contiene</b> e inserisci il codice, ad esempio <code>NC300</code>.</li>
          <li>Imposta <b>Ticket - Modello ticket</b> su <b>Uno tra</b> e scegli <b>Segnalazione MAP</b>.</li>
          <li>Applica i filtri e verifica il codice commerciale e il numero dei risultati.</li>
          <li>Apri il menu con i tre puntini in alto a destra, scegli <b>Esporta</b> e salva il risultato in formato Excel.</li>
          <li>Usa un nome descrittivo, ad esempio <code>MAP_NC300_2026-10-07.xlsx</code>, quindi seleziona il file nella sezione <b>File MAP riepilogativo</b> della Checklist.</li>
        </ol>
        <hr class="pagebreak" />
        <h2>Sequenza visuale JARVIS</h2>
        <img src="jarvis_map_01.png" alt="JARVIS - ricerca documentale" />
        <img src="jarvis_map_02.png" alt="JARVIS - ticket ricevuti" />
        <hr class="pagebreak" />
        <h2>Sequenza visuale JARVIS - filtri ed esportazione</h2>
        <img src="jarvis_map_03.png" alt="JARVIS - filtri MAP" />
        <img src="jarvis_map_04.png" alt="JARVIS - esportazione Excel" />
        <hr class="pagebreak" />
        <h2>Verifica del file MAP</h2>
        <div class="warn"><b>Controllo del file:</b> il riepilogativo deve riportare almeno il codice commerciale, il titolo della segnalazione, il numero ticket, la data di modifica e lo stato. In Collaudo Suite il codice viene cercato nella colonna equivalente a <b>Commessa S - Codice commerciale</b>.</div>

        <h2>3. Controlli Analyzer</h2>
        <p>Possono arrivare direttamente dal modulo Analyzer o essere importati dal file Excel esportato in precedenza.</p>

        <h2>4. Generazione e compilazione</h2>
        <ol>
          <li>Premi <b>Estrai / Aggiorna anteprima</b>.</li>
          <li>Controlla l'elenco completo prima di iniziare il collaudo.</li>
          <li>Per ogni riga seleziona <b>Pass</b> oppure <b>No pass</b>. Le due opzioni sono alternative.</li>
          <li>Inserisci nelle note valori misurati, anomalie, riferimenti o azioni eseguite.</li>
        </ol>
        <div class="warn"><b>Attenzione:</b> non usare Pass per indicare semplicemente che il controllo è stato letto. Pass significa che la condizione verificata è conforme ai criteri applicabili.</div>

        <h2>Ticket e aggiornamento dell'elenco</h2>
        <p>Il numero nella colonna <b>Ticket</b> e un collegamento: un clic apre il ticket JARVIS nel browser predefinito. Se dopo <b>Estrai / Aggiorna anteprima</b> cambia l'elenco o l'ordine, clicca il numero nella riga desiderata: il collegamento e associato alla cella del ticket visualizzata, non alla posizione precedente nella lista. Se non si apre, controlla che il browser sia configurato e che JARVIS sia raggiungibile; verifica il ticket dalla sua pagina e riprova.</p>
        <p>La tabella e divisa in sezioni <b>SEGNALAZIONI MAP</b> e <b>CONTROLLI IMPORTATI DA ANALYZER</b>. L'aggiornamento MAP rigenera il campione MAP; cerca di preservare gli esiti e le note associandoli ai controlli che restano nel nuovo elenco. Prima di cambiare filtri o file MAP, salva il lavoro se i risultati inseriti devono essere conservati.</p>

        <h2>Importare e gestire controlli Analyzer</h2>
        <p>Il trasferimento diretto da Analyzer e preferibile per la sessione in corso. In alternativa usa <b>Importa...</b> per selezionare un file Excel, CSV o JSON con i controlli. <b>Svuota</b> rimuove il gruppo Analyzer dalla checklist corrente. Controlla sempre numero e testo dei controlli importati prima di generare il documento finale.</p>
        """)

    @classmethod
    def _save_output_html(cls) -> str:
        return cls._base("""
        <h1>Salvataggio, ripresa ed esportazione</h1>
        <h2>Comandi nella barra superiore</h2>
        <p>Le icone della barra superiore permettono di esportare o stampare il PDF, salvare, salvare con nome, aprire un lavoro ed uscire dal programma. Posizionando il mouse sull'icona viene mostrata la funzione.</p>

        <h2>Salva lavoro</h2>
        <p>Al primo salvataggio viene richiesto il nome del file. I salvataggi successivi aggiornano direttamente lo stesso file senza richiedere nuovamente il nome. Usa <b>Salva con nome</b> per creare una copia o cambiare destinazione.</p>
        <p>Memorizza la sessione corrente in un file lavoro JSON con estensione <code>.rcl.json</code>, inclusi:</p>
        <ul>
          <li>dati di intestazione;</li>
          <li>controlli MAP e Analyzer;</li>
          <li>ticket;</li>
          <li>codice/filtro e periodo MAP, percorso del file MAP e dati dei controlli importati;</li>
          <li>esiti Pass/No pass;</li>
          <li>note.</li>
        </ul>
        <p>I percorsi proposti sono nella cartella <b>Download</b>. La suite effettua anche un autosalvataggio del lavoro corrente. I file di lavoro possono contenere informazioni di collaudo: conservarli in una posizione autorizzata.</p>

        <h2>Apri lavoro</h2>
        <p>Ricarica una sessione salvata e permette di proseguire il collaudo senza perdere gli esiti già inseriti.</p>

        <h2>Esporta PDF</h2>
        <p>Crea il report finale senza richiedere la stampa immediata. Usalo per archiviazione o invio.</p>

        <h2>Stampa PDF</h2>
        <p>Genera il PDF e lo apre nel visualizzatore predefinito, lasciando all'utente il controllo della stampa.</p>

        <h2>Aggiornamenti</h2>
        <p>All'avvio la suite verifica in background se è disponibile una nuova versione; il controllo si può avviare anche da <b>Aiuto &gt; Controlla aggiornamenti</b>. Su Windows il pulsante <b>Scarica e installa</b> scarica l'installer, salva il lavoro corrente, chiude l'applicazione e avvia l'installazione.</p>

        <hr class="pagebreak" />
        <h2>Verifiche prima della chiusura</h2>
        <ol>
          <li>Controllare che l'intestazione sia completa.</li>
          <li>Verificare che ogni controllo applicabile abbia un esito.</li>
          <li>Motivare i No pass con note sufficienti.</li>
          <li>Controllare la presenza dei ticket importati.</li>
          <li>Aprire il PDF e verificare impaginazione e completezza.</li>
        </ol>

        <h2>Scorciatoie da tastiera</h2>
        <table><tr><th>Combinazione</th><th>Azione</th></tr>
          <tr><td><code>Ctrl+S</code></td><td>Salva lavoro</td></tr>
          <tr><td><code>Ctrl+Shift+S</code></td><td>Salva lavoro con nome</td></tr>
          <tr><td><code>Ctrl+O</code></td><td>Apri lavoro</td></tr>
          <tr><td><code>Ctrl+P</code></td><td>Stampa PDF</td></tr>
          <tr><td><code>Ctrl+Q</code></td><td>Esci</td></tr>
          <tr><td><code>F1</code></td><td>Apri Guida</td></tr>
        </table>

        <h2>Risoluzione dei problemi</h2>
        <table><tr><th>Sintomo</th><th>Controllo / soluzione</th></tr>
          <tr><td>Modello ONNX non pronto</td><td>Verifica la cartella selezionata e la presenza di model_quint8_avx2.onnx e tokenizer.json. Se il checksum è errato, recupera il file originale. Non disabilitare i controlli. Il motore Classico è selezionabile manualmente.</td></tr>
          <tr><td>Origine dati o foglio non corretti</td><td>Apri Strumenti &gt; Origine dati e foglio Excel, verifica riga iniziale, colonne e nome del foglio, quindi salva.</td></tr>
          <tr><td>Nessun MAP estratto</td><td>Controlla numero richiesto, codice commerciale, data collaudo, periodo e file MAP selezionato. Il riepilogo indica quanti record sono entrati nel pool. Verifica intestazioni e colonna data del file Excel; date future e non valide sono escluse.</td></tr>
          <tr><td>Filtro MAP senza risultati</td><td>Usa temporaneamente <b>Tutti</b>, poi confronta il valore effettivo della colonna <b>Commessa S Codice commerciale</b>. Il filtro e una sottostringa: deve comparire nel codice.</td></tr>
          <tr><td>Ticket JARVIS non si apre</td><td>Riprova dopo l'aggiornamento della lista cliccando il numero ticket nella riga corretta. Verifica connessione, browser predefinito e accesso JARVIS.</td></tr>
          <tr><td>Modifiche o esiti non ritrovati</td><td>Apri il file lavoro salvato piu recente. Controlla il nome/percorso indicato dopo il salvataggio e verifica che non sia stato aperto un altro lavoro.</td></tr>
          <tr><td>PDF incompleto o non aggiornato</td><td>Completa la checklist, salva il lavoro, esporta un nuovo PDF e apri il file appena creato. Prima di distribuire il PDF, verifica intestazione, tutte le pagine, esiti e note.</td></tr>
        </table>
        """)

    @classmethod
    def _method_html(cls) -> str:
        return cls._base("""
        <h1>Metodo, interpretazione e limiti</h1>
        <h2>Come lavora l'Analyzer</h2>
        <p>Il motore ONNX usa il dizionario, embedding MiniLM di 384 dimensioni e un punteggio combinato: 80% similarità coseno e 20% similarità testuale RapidFuzz. I vincoli espliciti su allarmi, negazioni, override e documentazione elettrica/meccanica riducono alcuni falsi accorpamenti. Il raggruppamento richiede coerenza fra tutte le coppie, evitando concatenazioni spurie; il rappresentante è scelto tramite medoid ponderato (campione massimo di 200 testi distinti). Le descrizioni originali e i codici tecnici restano tracciabili.</p>

        <h2>Verifica scientifica del metodo</h2>
        <p>I pesi e le soglie sono iniziali, non dimostrati ottimali. Confronta gli stessi giornali usando tools/valuta_profili.py. Il confronto disattiva la memoria durante il raggruppamento e può usare le coppie validate come etichette con --memory-db. Precisione e recall si riferiscono alle sole coppie etichettate. Usa un campione di validazione rappresentativo e separato da quello di calibrazione. La dimensione massima per ONNX è di 20.000 righe; il costo del confronto cresce con il numero di descrizioni distinte. Il metodo greedy non garantisce un optimum globale.</p>
        <h2>Ipotesi da verificare</h2>
        <ul>
          <li>Descrizioni simili possono riferirsi a cause differenti.</li>
          <li>Descrizioni differenti possono rappresentare lo stesso problema.</li>
          <li>Una frequenza alta può dipendere da un difetto ricorrente, ma anche da una modalità di registrazione ripetitiva.</li>
          <li>Un'anomalia rara può avere criticità elevata e non deve essere esclusa solo perché non raggiunge il minimo di occorrenze.</li>
        </ul>

        <h2>Buone pratiche</h2>
        <ul>
          <li>Leggere sempre le righe originali nel dettaglio.</li>
          <li>Mantenere costanti algoritmo e soglie quando si confrontano periodi diversi.</li>
          <li>Usare il ticket per risalire alla segnalazione originale.</li>
          <li>Separare frequenza, gravità e probabilità di rilevazione: non sono la stessa cosa.</li>
        </ul>

        <div class="ok"><b>Conclusione:</b> Collaudo Suite è uno strumento di supporto decisionale. L'analisi automatica individua candidati; la validazione tecnica resta responsabilità dell'operatore e del processo qualità.</div>
        """)
