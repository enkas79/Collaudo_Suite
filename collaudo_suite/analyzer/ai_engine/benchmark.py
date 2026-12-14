"""Benchmark comparativo interno tra motore Classico, Embedding e motore AI Ibrido."""
from __future__ import annotations

import json
import os
import time
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import psutil

from ..semantic import cluster as semantic_cluster
from ..semantic import compatible, score
from ..similarity import UnionFind, calculate_similarity, compatible_for_comparison
from ..text_utils import TextNormalizer, numerically_compatible
from .cache_manager import AICacheManager
from .config import AIConfig, AIMode, load_ai_config
from .dictionary_manager import BRETON_DICT_SEED, BretonDictionaryManager
from .embedding_engine import UnifiedEmbeddingEngine
from .hardware_detector import HardwareDetector
from .hybrid_engine import HybridAIEngine
from .llm_engine import LocalLLMEngine


@dataclass(slots=True)
class GroundTruthPair:
    id: str
    text_a: str
    text_b: str
    expected_equivalent: bool
    category: str
    note: str = ""


@dataclass(slots=True)
class BenchmarkMetrics:
    engine_name: str
    embedding_model: str
    llm_model: str
    device: str
    available: bool
    reason_unavailable: str = ""
    precision: float = 0.0
    recall: float = 0.0
    f1: float = 0.0
    cluster_accuracy: float = 0.0
    false_positives: int = 0
    false_negatives: int = 0
    true_positives: int = 0
    true_negatives: int = 0
    total_time_sec: float = 0.0
    avg_ms_per_anomaly: float = 0.0
    peak_ram_mb: float = 0.0
    llm_calls: int = 0
    dataset_origin: str = ""
    warnings: list[str] = field(default_factory=list)


def _load_breton_evidence_texts() -> set[str]:
    texts: set[str] = set()
    if BRETON_DICT_SEED.is_file():
        data = json.loads(BRETON_DICT_SEED.read_text(encoding="utf-8"))
        for row in data.get("evidences", []):
            txt = str(row.get("Descrizione originale", "") or "").strip()
            if txt:
                texts.add(" ".join(txt.casefold().split()))
    return texts


def load_breton_ground_truth_dataset() -> tuple[list[str], list[GroundTruthPair]]:
    """Costruisce il dataset storico da casi Breton reali e coppie trappola."""
    anomalies: list[str] = []
    if BRETON_DICT_SEED.is_file():
        data = json.loads(BRETON_DICT_SEED.read_text(encoding="utf-8"))
        for row in data.get("evidences", []):
            txt = str(row.get("Descrizione originale", "") or "").strip()
            if txt and txt not in anomalies:
                anomalies.append(txt)

    pairs = [
        GroundTruthPair(
            "GT01",
            "Frigo  centralina elettrica non configurato per allarme filtro intasato",
            "Allarme filtro climatizzatore quadro elettrico non configurato",
            True,
            "equivalente_termine",
            "T005 + A004: stessa configurazione allarme filtro quadro elettrico",
        ),
        GroundTruthPair(
            "GT02",
            "RETRACT non Funziona",
            "Retract non funziona",
            True,
            "equivalente_case",
            "A009: stessa anomalia maiuscole/minuscole",
        ),
        GroundTruthPair(
            "GT03",
            "CIELO SBATTE :Applicare la gomma come su 86430 Beta",
            "Soffietto a cielo urti e sbattimenti in chiusura trave",
            True,
            "equivalente_sinonimo",
            "T006 + A001: urti soffietto a cielo",
        ),
        GroundTruthPair(
            "GT04",
            "Mancano licenze software Siemens sul controllo",
            "Non sono state ordinate tutte le corrette licenze sfw",
            True,
            "equivalente_abbreviazione",
            "T001 + A002: licenze mancanti",
        ),
        GroundTruthPair(
            "GT05",
            "Asse Z cade di 0,7mm allo spegnimento ausigliari",
            "Cedimento asse Z allo spegnimento ausiliari",
            True,
            "equivalente_refuso",
            "T007 + A005: caduta asse Z spegnimento ausiliari",
        ),
        GroundTruthPair(
            "GT06",
            "Mancano licenze software Siemens sul controllo",
            "Da completare la registrazione delle licenze sfw già ordinate",
            False,
            "correlata_differente",
            "Regola Breton: licenze mancanti != registrazione incompleta",
        ),
        GroundTruthPair(
            "GT07",
            "Da volantino con porte chiuse Feed in JOG assi lineari da ottimizzare",
            "Da volantino con porte aperte velocità massima 2000mm/min",
            False,
            "sicurezza_porte",
            "Regola sicurezza Breton: non equiparare porte chiuse e porte aperte",
        ),
        GroundTruthPair(
            "GT08",
            "Asse Z cade di 0,7mm allo spegnimento ausigliari",
            "Asse X cade di 0,7mm allo spegnimento ausigliari",
            False,
            "sicurezza_assi",
            "Regola sicurezza Breton: non equiparare assi diversi (Z vs X)",
        ),
        GroundTruthPair(
            "GT09",
            "Allarme E32.0 su mandrino principale",
            "Allarme E41.2 su mandrino principale",
            False,
            "codice_allarme",
            "Codici allarme differenti non accorpabili",
        ),
        GroundTruthPair(
            "GT10",
            "Tastatore utensile non configurato su cambio utensile",
            "Guaina portacavi rovinata su catenaria asse Y",
            False,
            "non_correlata",
            "Componenti e guasti completamente differenti",
        ),
    ]
    for p in pairs:
        if p.text_a not in anomalies:
            anomalies.append(p.text_a)
        if p.text_b not in anomalies:
            anomalies.append(p.text_b)
    return anomalies, pairs


def build_independent_validation_dataset() -> tuple[list[str], list[GroundTruthPair], dict[str, str]]:
    """Genera un dataset sintetico indipendente (>= 520 coppie), disgiunto dalle evidenze seed Breton."""
    breton_evidences = _load_breton_evidence_texts()

    # 40 famiglie tecniche indipendenti (ciascuna con 4 parafrasi equivalenti => 40 * 6 = 240 coppie positive)
    families: list[tuple[str, str, tuple[str, str, str, str]]] = [
        (
            "FAM_01",
            "equivalente_mandrino",
            (
                "Rumore anomalo cuscinetto mandrino principale a 6000 rpm",
                "Rumorosita cuscinetti mandrino principale ad alti giri",
                "Vibrazione e rumore su cuscinetto testa mandrino principale",
                "Fischio cuscinetto mandrino principale durante rotazione",
            ),
        ),
        (
            "FAM_02",
            "equivalente_mandrino",
            (
                "Sbloccaggio cono portautensile lento sul mandrino verticale",
                "Ritardo nello sblocco cono utensile su mandrino verticale",
                "Sgancio cono utensile rallentato al mandrino verticale",
                "Mandrino verticale fatica a sbloccare il cono portautensile",
            ),
        ),
        (
            "FAM_03",
            "equivalente_riduttore",
            (
                "Surriscaldamento riduttore epicycloidale asse C sopra 75 gradi",
                "Temperatura elevata su riduttore asse C oltre 75 gradi",
                "Eccessivo riscaldamento del riduttore rotativo asse C",
                "Riduttore asse C scalda oltre soglia termica normale",
            ),
        ),
        (
            "FAM_04",
            "equivalente_riduttore",
            (
                "Trafilamento grasso dal paraolio riduttore asse A",
                "Perdita di grasso su guarnizione riduttore asse A",
                "Fuoriuscita grasso dal riduttore testa asse A",
                "Paraolio riduttore asse A lascia passare grasso lubrificante",
            ),
        ),
        (
            "FAM_05",
            "equivalente_guide",
            (
                "Pattino anteriore guida lineare asse X impuntato",
                "Scorrimento irregolare pattino guida asse X lato anteriore",
                "Attrito anomalo su pattino lineare anteriore asse X",
                "Guida asse X con pattino anteriore che tende a bloccarsi",
            ),
        ),
        (
            "FAM_06",
            "equivalente_guide",
            (
                "Raschiatore pattino asse Y deteriorato con ingresso polvere",
                "Pattino guida asse Y con raschiapolvere danneggiato",
                "Guarnizione raschiatore rovinata su pattino asse Y",
                "Raschiatore sporco e lesionato su pattino lineare asse Y",
            ),
        ),
        (
            "FAM_07",
            "equivalente_encoder",
            (
                "Testina riga ottica asse Y sporca con perdita segnale",
                "Segnale riga ottica asse Y intermittente per testina sporca",
                "Contaminazione su testina di lettura riga ottica asse Y",
                "Errore lettura trasduttore lineare asse Y da sporcizia",
            ),
        ),
        (
            "FAM_08",
            "equivalente_encoder",
            (
                "Connettore encoder motore asse Z allentato sul morsetto",
                "Fissaggio precario cavo encoder servo asse Z",
                "Spina encoder motore asse Z non serrata correttamente",
                "Contatto instabile connettore encoder asse Z",
            ),
        ),
        (
            "FAM_09",
            "equivalente_cremagliera",
            (
                "Gioco pignone cremagliera asse X da registrare a 0.03 mm",
                "Recupero gioco meccanico tra pignone e cremagliera asse X",
                "Backlash eccessivo su accoppiamento cremagliera asse X",
                "Precarico pignone cremagliera asse X richiede regolazione",
            ),
        ),
        (
            "FAM_10",
            "equivalente_cremagliera",
            (
                "Ugello lubrificazione cremagliera asse Y ostruito",
                "Otturazione ingrassatore su cremagliera traslazione asse Y",
                "Mancata lubrificazione cremagliera asse Y per ugello tappato",
                "Erogatore lubrificante cremagliera asse Y bloccato",
            ),
        ),
        (
            "FAM_11",
            "equivalente_sensori",
            (
                "Sensore prossimita sportello cambio utensile fuori posizione",
                "Prossimita porta magazzino utensili disallineato in rilevamento",
                "Micro sensore sportello cambio utensile non rileva battuta",
                "Distanza errata su sensore prossimita sportello magazzino utensili",
            ),
        ),
        (
            "FAM_12",
            "equivalente_finecorsa",
            (
                "Finecorsa software positivo asse Z tarato troppo corto",
                "Limite corsa superiore software asse Z impostato errato",
                "Parametro finecorsa massimo asse Z limita la risalita",
                "Soglia finecorsa positivo asse Z da ricalibrare nel CNC",
            ),
        ),
        (
            "FAM_13",
            "equivalente_soffietti",
            (
                "Soffietto laterale sinistro asse X tagliato da trucioli caldi",
                "Taglio sulla tela del soffietto sinistro asse X",
                "Lacerazione soffietto protezione sinistra asse X",
                "Soffietto sinistro asse X forato in zona scorrimento",
            ),
        ),
        (
            "FAM_14",
            "equivalente_pneumatica",
            (
                "Regolatore pressione aria gruppo FRL slitta durante vibrazioni",
                "Ghiera riduttore pressione aria non mantiene taratura 6 bar",
                "Valvola regolazione aria impianto pneumatico stara sotto vibrazione",
                "Deriva pressione su regolatore pneumatico linea principale",
            ),
        ),
        (
            "FAM_15",
            "equivalente_idraulica",
            (
                "Raccordo tubo mandata centralina idraulica trasuda olio",
                "Leggera perdita olio idraulico su raccordo tubazione mandata",
                "Trasudamento olio dal raccordo alta pressione centralina idraulica",
                "Giunzione tubo mandata centralina olio idraulico non stagna",
            ),
        ),
        (
            "FAM_16",
            "equivalente_elettrovalvole",
            (
                "Bobina elettrovalvola Y12 serraggio tavola difettosa a caldo",
                "Malfunzionamento bobina elettrovalvola Y12 dopo 30 minuti",
                "Elettrovalvola Y12 blocca commutazione serraggio a temperatura",
                "Interruzione bobina su elettrovalvola Y12 circuito tavola",
            ),
        ),
        (
            "FAM_17",
            "equivalente_magazzino",
            (
                "Braccio scambiatore magazzino utensili vibra in presa tasca 14",
                "Oscillazione braccio cambio utensile su posizione 14",
                "Vibrazione pinza scambiatore utensili al prelievo tasca 14",
                "Instabilita braccio cambio utensili nella stazione 14",
            ),
        ),
        (
            "FAM_18",
            "equivalente_ventose",
            (
                "Tenuta vuoto insufficiente su ventosa banco sinistro area B2",
                "Perdita aspirazione ventosa zona B2 banco sinistro",
                "Caduta depressione vuoto sulla ventosa settore B2 sinistro",
                "Guarnizione ventosa banco sinistro area B2 non tiene il vuoto",
            ),
        ),
        (
            "FAM_19",
            "equivalente_tastatore",
            (
                "Tastatore pezzo radio perde collegamento a centro tavola",
                "Interruzione segnale tastatore wireless al centro banco",
                "Ricevitore tastatore radio con caduta segnale in centro tavola",
                "Disconnessione intermittente tastatore pezzi zona centrale",
            ),
        ),
        (
            "FAM_20",
            "equivalente_allarme_cnc",
            (
                "Allarme CNC 700412 sovraccarico pompa refrigerante attiva",
                "Comparsa allarme 700412 sovracorrente pompa acqua refrigerante",
                "Blocco ciclo per allarme CNC 700412 su pompa refrigerazione",
                "Segnalazione errore 700412 sovraccarico motore pompa refrigerante",
            ),
        ),
        (
            "FAM_21",
            "equivalente_optional",
            (
                "Optional aspiratore fumi non abilitato nei parametri PLC",
                "Funzione opzionale aspirazione nebbie disabilitata su PLC",
                "Manca attivazione bit PLC per optional aspiratore fumi",
                "Optional estrazione fumi assente in configurazione PLC",
            ),
        ),
        (
            "FAM_22",
            "equivalente_sicurezza",
            (
                "Fungo emergenza pulpito operatore con contatto NC ossidato",
                "Pulsante emergenza consolle principale con contatto incerto",
                "Falso contatto su blocco contatti fungo emergenza pulpito",
                "Arresto emergenza pulpito presenta resistenza elevata su contatto",
            ),
        ),
        (
            "FAM_23",
            "equivalente_raffreddamento",
            (
                "Chiller raffreddamento elettromandrino segnala flusso basso",
                "Allarme portata ridotta circuito chiller elettromandrino",
                "Flussostato chiller mandrino rileva circolazione scarsa",
                "Scarsa portata acqua refrigerazione su chiller elettromandrino",
            ),
        ),
        (
            "FAM_24",
            "equivalente_elettrico",
            (
                "Ventola armadio inverter asse X rumorosa all avviamento",
                "Rumorosita anomala ventilatore modulo azionamento asse X",
                "Cuscinetto ventola raffreddamento azionamento asse X usurato",
                "Ventola di dissipazione driver asse X vibra allo spunto",
            ),
        ),
        (
            "FAM_25",
            "equivalente_lubrificazione",
            (
                "Pressostato linea lubrificazione guide segnala ritardo salita",
                "Pressione grasso guide ritarda a raggiungere soglia pressostato",
                "Mancato consenso rapido pressostato impianto lubrificazione guide",
                "Ciclo pompa lubrificazione guide lento nel chiudere pressostato",
            ),
        ),
        (
            "FAM_26",
            "equivalente_geometria",
            (
                "Ortogonalita testa mandrino su piano XY fuori specifica 0.02",
                "Squadro asse Z rispetto al piano tavolo XY richiede registro",
                "Perpendicolarita mandrino su XY supera tolleranza 0.02 mm",
                "Verifica geometrica squadro mandrino XY fuori limite 0.02",
            ),
        ),
        (
            "FAM_27",
            "equivalente_trasduttore",
            (
                "Cavo alimentazione servomotore asse Y pizzicato nella catenaria",
                "Guaina cavo potenza motore asse Y segnata in catena portacavi",
                "Schiacciamento isolante cavo potenza asse Y nella catenaria",
                "Cavo potenza servo asse Y danneggiato dentro catena mobile",
            ),
        ),
        (
            "FAM_28",
            "equivalente_aria",
            (
                "Soffio pulizia cono mandrino eroga aria debole per tubo strozzato",
                "Portata aria getto pulizia cono insufficiente da tubo piegato",
                "Strozzatura flessibile pneumatico soffiaggio cono utensile",
                "Bassa pressione getto aria pulizia sede cono mandrino",
            ),
        ),
        (
            "FAM_29",
            "equivalente_tavola",
            (
                "Piano scanalato tavola portapezzi presenta sbavatura su cava 4",
                "Bava metallica da fresatura lungo cava 4 della tavola",
                "Cava numero 4 tavola macchina richiede sbavatura manuale",
                "Spigolo tagliente su cava 4 piano di lavoro da riprendere",
            ),
        ),
        (
            "FAM_30",
            "equivalente_carter",
            (
                "Guarnizione tenuta portellone frontale cabina scollata in basso",
                "Distacco profilo gomma inferiore su porta cabina anteriore",
                "Guarnizione paraspruzzi porta cabina anteriore non aderisce",
                "Profilo tenuta acqua base portellone frontale staccato",
            ),
        ),
        (
            "FAM_31",
            "equivalente_evacuatore",
            (
                "Catena evacuatore trucioli slitta per frizione troppo lenta",
                "Limitatore coppia evacuatore trucioli interviene a vuoto",
                "Slittamento frizione motore nastro evacuatore trucioli",
                "Tappeto evacuatore trucioli si ferma per frizione starata",
            ),
        ),
        (
            "FAM_32",
            "equivalente_pompa",
            (
                "Tenuta meccanica pompa alta pressione emulsione gocciola",
                "Piccola perdita emulsione da tenuta albero pompa alta pressione",
                "Gocciolamento costante su tenuta pompa alta pressione refrigerante",
                "Premistoppa pompa alta pressione emulsione da sostituire",
            ),
        ),
        (
            "FAM_33",
            "equivalente_freno",
            (
                "Freno stazionamento asse verticale Z libera in leggero ritardo",
                "Tempi di sblocco freno motore asse Z superiori a 180 ms",
                "Ritardo disinserimento freno di stazionamento asse Z",
                "Freno elettromagnetico asse Z impiega troppo ad aprirsi",
            ),
        ),
        (
            "FAM_34",
            "equivalente_connettori",
            (
                "Morsettiera X21 cassetta bordo testa senza etichette identificative",
                "Siglatura cavi assente su morsettiera X21 bordo testa",
                "Mancano targhette numerazione fili in scatola X21 testa",
                "Identificazione conduttori incompleta nella cassetta X21 testa",
            ),
        ),
        (
            "FAM_35",
            "equivalente_hmi",
            (
                "Schermo touch pannello operatore scalibrato sul bordo destro",
                "Tocco touchscreen HMI disallineato nella fascia destra",
                "Calibrazione monitor operatore spostata sul lato destro",
                "Cursore touch pannello CNC non coincide a destra",
            ),
        ),
        (
            "FAM_36",
            "equivalente_rete",
            (
                "Porta ethernet scambio dati ufficio tecnico disconnette sotto carico",
                "Caduta pacchetti rete LAN macchina verso server DNC",
                "Interfaccia ethernet PLC perde link durante trasferimento file",
                "Connessione rete LAN controllo numerico instabile su switch",
            ),
        ),
        (
            "FAM_37",
            "equivalente_bilanciamento",
            (
                "Azoto accumulatore cilindri bilanciamento asse Z sotto 45 bar",
                "Pressione precarica accumulatore bilanciamento asse Z scarica",
                "Circuito azoto contrappeso idraulico asse Z richiede ricarica",
                "Calata pressione precarica azoto su bilanciamento asse Z",
            ),
        ),
        (
            "FAM_38",
            "equivalente_filtro",
            (
                "Elemento filtrante vasca carta refrigerante strappato su bordo",
                "Carta filtro vasca emulsione lesionata lascia passare limatura",
                "Rottura foglio filtrante nella vasca raccolta refrigerante",
                "Tessuto filtro vasca refrigerante lacerato vicino rullo",
            ),
        ),
        (
            "FAM_39",
            "equivalente_illuminazione",
            (
                "Plafoniera LED superiore zona lavoro sfarfalla a freddo",
                "Lampeggio lampada LED illuminazione cabina in avvio",
                "Barra luce LED interna zona lavorazione intermittente",
                "Alimentatore LED plafoniera interna cabina instabile",
            ),
        ),
        (
            "FAM_40",
            "equivalente_calibrazione",
            (
                "Zero macchina asse A richiede aggiornamento offset di 0.015 gradi",
                "Offset riferimento asse rotativo A fuori di 0.015 gradi",
                "Taratura quota zero encoder asse A da correggere di 0.015",
                "Azzeramento asse A presenta scostamento di 0.015 gradi",
            ),
        ),
    ]

    anomalies: list[str] = []
    cluster_labels: dict[str, str] = {}
    pairs: list[GroundTruthPair] = []
    p_idx = 0

    for fam_id, cat, variants in families:
        for v in variants:
            assert " ".join(v.casefold().split()) not in breton_evidences, f"Collisione con evidenze Breton: {v}"
            if v not in anomalies:
                anomalies.append(v)
            cluster_labels[v] = fam_id
        for a_i in range(len(variants)):
            for b_i in range(a_i + 1, len(variants)):
                p_idx += 1
                pairs.append(
                    GroundTruthPair(
                        id=f"IND_P_{p_idx:03d}",
                        text_a=variants[a_i],
                        text_b=variants[b_i],
                        expected_equivalent=True,
                        category=cat,
                        note=f"Parafrasi equivalente sintetica ({fam_id})",
                    )
                )

    # 120 coppie trappola negative esplicite (assi, posizioni, pressioni, giochi, stati, fluidi, allarmi, negazioni)
    trap_templates: list[tuple[str, str, str, str]] = [
        ("trappola_asse", "Asse X fuori tolleranza geometrica 0.04 mm", "Asse Y fuori tolleranza geometrica 0.04 mm", "Assi diversi X vs Y"),
        ("trappola_asse", "Asse Y presenta vibrazione in rapido G0", "Asse Z presenta vibrazione in rapido G0", "Assi diversi Y vs Z"),
        ("trappola_asse", "Asse A non completa azzeramento iniziale", "Asse C non completa azzeramento iniziale", "Assi diversi A vs C"),
        ("trappola_asse", "Deriva termica lineare rilevata su asse X", "Deriva termica lineare rilevata su asse Z", "Assi diversi X vs Z"),
        ("trappola_asse", "Finecorsa hardware asse X non interviene", "Finecorsa hardware asse Y non interviene", "Assi diversi X vs Y"),
        ("trappola_sensore", "Sensore alto magazzino utensili non funziona", "Sensore basso magazzino utensili non funziona", "Posizione opposta alto vs basso"),
        ("trappola_sensore", "Finecorsa superiore portellone non commuta", "Finecorsa inferiore portellone non commuta", "Posizione opposta superiore vs inferiore"),
        ("trappola_sensore", "Sensore anteriore tavola bloccato meccanicamente", "Sensore posteriore tavola bloccato meccanicamente", "Posizione opposta anteriore vs posteriore"),
        ("trappola_sensore", "Microinterruttore lato destro riparo danneggiato", "Microinterruttore lato sinistro riparo danneggiato", "Lato opposto destro vs sinistro"),
        ("trappola_soglia", "Pressione impianto idraulico troppo alta a riposo", "Pressione impianto idraulico troppo bassa a riposo", "Soglia opposta alta vs bassa"),
        ("trappola_soglia", "Pressione aria serraggio utensili eccessiva 8.5 bar", "Pressione aria serraggio utensili insufficiente 3.2 bar", "Soglia opposta eccessiva vs insufficiente"),
        ("trappola_soglia", "Gioco eccessivo su chiocciola vite asse Z", "Assenza di gioco su chiocciola vite asse Z", "Gioco eccessivo vs assenza di gioco"),
        ("trappola_soglia", "Livello olio centralina troppo alto in vasca", "Livello olio centralina troppo basso in vasca", "Livello alto vs basso"),
        ("trappola_stato", "Mandrino principale non si avvia al comando M3", "Mandrino principale non si arresta al comando M5", "Stato opposto avvio vs arresto"),
        ("trappola_stato", "Asse Z non sale in modalità manuale", "Asse Z non scende in modalità manuale", "Direzione opposta salita vs discesa"),
        ("trappola_stato", "Mancato intervento della protezione termica motore", "Intervento intempestivo della protezione termica motore", "Protezione mancata vs intempestiva"),
        ("trappola_stato", "Serraggio idraulico morsa rimane bloccato", "Serraggio idraulico morsa rimane sbloccato", "Stato bloccato vs sbloccato"),
        ("trappola_stato", "Portello cabina risulta aperto su segnale PLC", "Portello cabina risulta chiuso su segnale PLC", "Stato aperto vs chiuso"),
        ("trappola_stato", "Pompa vuoto in stato ON continuo fuori ciclo", "Pompa vuoto in stato OFF nonostante comando", "Stato ON vs OFF"),
        ("trappola_fluido", "Perdita acqua dal circuito raffreddamento mandrino", "Perdita olio dal circuito lubrificazione mandrino", "Fluido diverso acqua vs olio"),
        ("trappola_fluido", "Perdita aria su collettore superiore carro", "Perdita olio su collettore superiore carro", "Fluido diverso aria vs olio"),
        ("trappola_fluido", "Trafilamento emulsione vicino giunto rotante", "Trafilamento grasso vicino giunto rotante", "Fluido diverso emulsione vs grasso"),
        ("trappola_codice", "Allarme CNC 700656 timeout cambio utensile", "Allarme CNC 700657 collisione braccio magazzino", "Codici allarme diversi"),
        ("trappola_codice", "Elettrovalvola Y14 non eccita bobina", "Elettrovalvola Y18 non eccita bobina", "Codici componente diversi"),
        ("trappola_codice", "Sensore induttivo B03 segnale instabile", "Sensore induttivo B09 segnale instabile", "Codici sensore diversi"),
        ("trappola_negazione", "Ventola quadro elettrico principale funziona regolarmente", "Ventola quadro elettrico principale non funziona", "Negazione opposta"),
        ("trappola_negazione", "Tastatore laser misura utensili risponde al test", "Tastatore laser misura utensili non risponde al test", "Negazione opposta"),
        ("trappola_numerica", "Taratura soglia corrente mandrino a 12 ampere", "Taratura soglia corrente mandrino a 24 ampere", "Valore numerico diverso"),
        ("trappola_numerica", "Velocita rapido ridotta al 50 percento", "Velocita rapido ridotta al 80 percento", "Parametro percentuale diverso"),
        ("trappola_documento", "Completare scheda collaudo meccanica finale", "Completare scheda collaudo elettrica finale", "Dominio meccanico vs elettrico"),
    ]

    trap_idx = 0
    # Ripetiamo con varianti contestuali deterministiche (4 macchine/reparti) per coprire 120 coppie trappola distinte
    prefixes = ("", "Linea 2 - ", "Verifica banco: ", "Postazione collaudo - ")
    for pref in prefixes:
        for cat, ta, tb, note in trap_templates:
            trap_idx += 1
            a_txt = f"{pref}{ta}"
            b_txt = f"{pref}{tb}"
            for side_tag, txt in (("A", a_txt), ("B", b_txt)):
                assert " ".join(txt.casefold().split()) not in breton_evidences
                if txt not in anomalies:
                    anomalies.append(txt)
                cluster_labels[txt] = f"TRAP_{trap_idx:03d}_{side_tag}"
            p_idx += 1
            pairs.append(
                GroundTruthPair(
                    id=f"IND_N_{p_idx:03d}",
                    text_a=a_txt,
                    text_b=b_txt,
                    expected_equivalent=False,
                    category=cat,
                    note=note,
                )
            )

    # Aggiungi 180 coppie negative tra famiglie diverse (cross-family unrelated) -> totale = 240 + 120 + 180 = 540 coppie
    cross_count = 0
    n_fam = len(families)
    for i in range(n_fam):
        for step in (1, 3, 7, 11, 17):
            if cross_count >= 180:
                break
            j = (i + step) % n_fam
            if i == j:
                continue
            ta = families[i][2][0]
            tb = families[j][2][1]
            p_idx += 1
            cross_count += 1
            pairs.append(
                GroundTruthPair(
                    id=f"IND_U_{p_idx:03d}",
                    text_a=ta,
                    text_b=tb,
                    expected_equivalent=False,
                    category="non_correlata",
                    note=f"Famiglie distinte ({families[i][0]} vs {families[j][0]})",
                )
            )

    return anomalies, pairs, cluster_labels


def _compute_cluster_accuracy(
    predicted_groups: list[set[int]],
    texts: list[str],
    cluster_labels: dict[str, str],
) -> float:
    """Calcola Pairwise F1 sui cluster predetti rispetto alle etichette attese (o 0.0 se non etichettato)."""
    labeled_indices = [i for i, t in enumerate(texts) if t in cluster_labels]
    if len(labeled_indices) < 2:
        return 0.0

    owner: dict[int, int] = {}
    for gid, members in enumerate(predicted_groups):
        for idx in members:
            owner[idx] = gid
    next_gid = len(predicted_groups)
    for idx in labeled_indices:
        if idx not in owner:
            owner[idx] = next_gid
            next_gid += 1

    tp = fp = fn = tn = 0
    for pos_a in range(len(labeled_indices)):
        ia = labeled_indices[pos_a]
        la = cluster_labels[texts[ia]]
        ga = owner[ia]
        for pos_b in range(pos_a + 1, len(labeled_indices)):
            ib = labeled_indices[pos_b]
            same_true = la == cluster_labels[texts[ib]]
            same_pred = ga == owner[ib]
            if same_true and same_pred:
                tp += 1
            elif not same_true and same_pred:
                fp += 1
            elif same_true and not same_pred:
                fn += 1
            else:
                tn += 1

    if tp + fp + fn == 0:
        return round((tp + tn) / max(1, tp + tn + fp + fn), 4)
    if (tp + fp) == 0 or (tp + fn) == 0:
        return 0.0
    prec = tp / (tp + fp)
    rec = tp / (tp + fn)
    if prec + rec == 0:
        return 0.0
    return round(2 * prec * rec / (prec + rec), 4)


def _compute_metrics(
    *,
    engine_name: str,
    embedding_model: str,
    llm_model: str,
    device: str,
    predictions: list[bool],
    ground_truth: list[bool],
    total_time_sec: float,
    num_anomalies: int,
    peak_ram_mb: float,
    warnings: list[str],
    cluster_accuracy: float = 0.0,
    llm_calls: int = 0,
    dataset_origin: str = "",
) -> BenchmarkMetrics:
    tp = sum(1 for p, g in zip(predictions, ground_truth, strict=True) if p and g)
    fp = sum(1 for p, g in zip(predictions, ground_truth, strict=True) if p and not g)
    fn = sum(1 for p, g in zip(predictions, ground_truth, strict=True) if not p and g)
    tn = sum(1 for p, g in zip(predictions, ground_truth, strict=True) if not p and not g)
    precision = tp / (tp + fp) if (tp + fp) > 0 else 0.0
    recall = tp / (tp + fn) if (tp + fn) > 0 else 0.0
    f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) > 0 else 0.0
    return BenchmarkMetrics(
        engine_name=engine_name,
        embedding_model=embedding_model,
        llm_model=llm_model,
        device=device,
        available=True,
        precision=round(precision, 4),
        recall=round(recall, 4),
        f1=round(f1, 4),
        cluster_accuracy=round(cluster_accuracy, 4),
        false_positives=fp,
        false_negatives=fn,
        true_positives=tp,
        true_negatives=tn,
        total_time_sec=round(total_time_sec, 3),
        avg_ms_per_anomaly=round((total_time_sec * 1000.0) / max(num_anomalies, 1), 2),
        peak_ram_mb=round(peak_ram_mb, 1),
        llm_calls=int(llm_calls),
        dataset_origin=dataset_origin,
        warnings=warnings,
    )


def _evaluate_classic_engine(
    anomalies: list[str],
    gt_pairs: list[GroundTruthPair],
    cluster_labels: dict[str, str],
    *,
    threshold: float,
    dataset_origin: str,
) -> BenchmarkMetrics:
    proc = psutil.Process(os.getpid())
    t0 = time.perf_counter()
    normalizer = TextNormalizer(stemming=True, use_nltk=True)
    norm_cache: dict[str, Any] = {}
    for txt in anomalies + [p.text_a for p in gt_pairs] + [p.text_b for p in gt_pairs]:
        if txt not in norm_cache:
            norm_cache[txt] = normalizer.normalize(txt)

    preds: list[bool] = []
    for pair in gt_pairs:
        na = norm_cache[pair.text_a]
        nb = norm_cache[pair.text_b]
        if (
            not compatible_for_comparison(na.tokens, nb.tokens, na.normalized, nb.normalized)
            or not numerically_compatible(pair.text_a, pair.text_b)
            or not compatible(pair.text_a, pair.text_b)
        ):
            preds.append(False)
            continue
        sc = calculate_similarity(na.normalized, nb.normalized, na.tokens, nb.tokens, "combinato")
        preds.append(sc >= threshold)

    uf = UnionFind(len(anomalies))
    for i in range(len(anomalies)):
        na = norm_cache[anomalies[i]]
        for j in range(i + 1, len(anomalies)):
            nb = norm_cache[anomalies[j]]
            if (
                not compatible_for_comparison(na.tokens, nb.tokens, na.normalized, nb.normalized)
                or not numerically_compatible(anomalies[i], anomalies[j])
                or not compatible(anomalies[i], anomalies[j])
            ):
                continue
            if calculate_similarity(na.normalized, nb.normalized, na.tokens, nb.tokens, "combinato") >= threshold:
                uf.union(i, j)
    pred_clusters = [set(idxs) for idxs in uf.groups().values()]
    c_acc = _compute_cluster_accuracy(pred_clusters, anomalies, cluster_labels)
    elapsed = time.perf_counter() - t0
    peak_mb = proc.memory_info().rss / (1024 * 1024)
    return _compute_metrics(
        engine_name="Classico:combinato",
        embedding_model="N/A (Fuzzy+Jaccard)",
        llm_model="Disattivato",
        device="CPU",
        predictions=preds,
        ground_truth=[p.expected_equivalent for p in gt_pairs],
        total_time_sec=elapsed,
        num_anomalies=len(anomalies),
        peak_ram_mb=peak_mb,
        warnings=[],
        cluster_accuracy=c_acc,
        llm_calls=0,
        dataset_origin=dataset_origin,
    )


def run_benchmark_suite(
    config: AIConfig | None = None,
    *,
    use_cache: bool = False,
    dataset: str = "independent",
) -> dict[str, Any]:
    """Esegue benchmark comparativo reale su hardware locale (Classico, Embedding, Ibrido)."""
    cfg = config or load_ai_config()
    detector = HardwareDetector()
    snapshot = detector.detect(run_microbenchmark=True)
    dictionary = BretonDictionaryManager()

    ds_mode = (dataset or "independent").strip().lower()
    if ds_mode == "breton":
        anomalies, gt_pairs = load_breton_ground_truth_dataset()
        cluster_labels: dict[str, str] = {}
        dataset_origin = "breton_reference_cases"
    elif ds_mode == "both":
        ind_anom, ind_pairs, cluster_labels = build_independent_validation_dataset()
        br_anom, br_pairs = load_breton_ground_truth_dataset()
        anomalies = list(dict.fromkeys(ind_anom + br_anom))
        gt_pairs = ind_pairs + br_pairs
        dataset_origin = "synthetic_test+breton_reference_cases"
    else:
        anomalies, gt_pairs, cluster_labels = build_independent_validation_dataset()
        dataset_origin = "synthetic_test"

    ground_truth = [p.expected_equivalent for p in gt_pairs]
    results: list[BenchmarkMetrics] = []
    cache = AICacheManager(enabled=use_cache, max_mb=cfg.cache_max_mb)

    # 0. Motore Classico (Fuzzy + Jaccard + guardie tecniche)
    results.append(
        _evaluate_classic_engine(
            anomalies,
            gt_pairs,
            cluster_labels,
            threshold=float(cfg.similarity_threshold),
            dataset_origin=dataset_origin,
        )
    )

    # 1. Tutti i modelli embedding configurati sui dispositivi rilevati
    for emb_id, spec in cfg.embedding_models.items():
        local_cfg = AIConfig(
            active_mode=AIMode.VELOCE.value,
            embedding_model=emb_id,
            llm_model=cfg.llm_model,
            llm_enabled=False,
            device=cfg.device,
            similarity_threshold=spec.calibrated_threshold,
            classification_threshold=cfg.classification_threshold,
            threads=cfg.threads,
            batch_size=cfg.batch_size,
            max_ram_gb=cfg.max_ram_gb,
            fallback_to_cpu=cfg.fallback_to_cpu,
            enable_cache=use_cache,
            cache_max_mb=cfg.cache_max_mb,
            models_dir=cfg.models_dir,
            embedding_models=cfg.embedding_models,
            llm_models=cfg.llm_models,
        )
        engine = UnifiedEmbeddingEngine(
            local_cfg,
            cache=cache,
            detector=detector,
            snapshot=snapshot,
            dictionary_sha256=dictionary.combined_sha256,
        )
        ok, msg = engine.model_ready()
        if not ok:
            results.append(
                BenchmarkMetrics(
                    engine_name=f"Embedding:{emb_id}",
                    embedding_model=spec.display_name,
                    llm_model="Disattivato",
                    device=cfg.device,
                    available=False,
                    reason_unavailable=msg,
                    dataset_origin=dataset_origin,
                )
            )
            continue

        proc = psutil.Process(os.getpid())
        t0 = time.perf_counter()
        pair_texts = [p.text_a for p in gt_pairs] + [p.text_b for p in gt_pairs]
        norm_all = [dictionary.normalize_text(t) for t in anomalies + pair_texts]
        vecs, info = engine.encode(norm_all)

        offset = len(anomalies)
        n_pairs = len(gt_pairs)
        preds: list[bool] = []
        for idx, pair in enumerate(gt_pairs):
            va = vecs[offset + idx]
            vb = vecs[offset + n_pairs + idx]
            na = norm_all[offset + idx]
            nb = norm_all[offset + n_pairs + idx]
            if not compatible(pair.text_a, pair.text_b) or dictionary.check_technical_conflict(pair.text_a, pair.text_b):
                preds.append(False)
                continue
            sc = score(na, nb, float(np.dot(va, vb)))
            preds.append(sc >= spec.calibrated_threshold)

        refined_cls, _, _ = semantic_cluster(
            norm_all[:offset],
            vecs[:offset],
            spec.calibrated_threshold,
            minimum=1,
            originals=anomalies,
        )
        pred_clusters = [{row_idx for row_idx, _ in members} for _, members in refined_cls]
        c_acc = _compute_cluster_accuracy(pred_clusters, anomalies, cluster_labels)
        elapsed = time.perf_counter() - t0
        peak_mb = proc.memory_info().rss / (1024 * 1024)

        results.append(
            _compute_metrics(
                engine_name=f"Embedding:{emb_id}",
                embedding_model=spec.display_name,
                llm_model="Disattivato",
                device=info.device_used,
                predictions=preds,
                ground_truth=ground_truth,
                total_time_sec=elapsed,
                num_anomalies=len(norm_all),
                peak_ram_mb=peak_mb,
                warnings=info.warnings or [],
                cluster_accuracy=c_acc,
                llm_calls=0,
                dataset_origin=dataset_origin,
            )
        )

    # 2. Motore Ibrido completo (Embedding + Dizionario Breton + LLM locale)
    emb_spec = cfg.get_embedding_spec()
    llm_spec = cfg.get_llm_spec()
    hyb_emb = UnifiedEmbeddingEngine(
        cfg,
        cache=cache,
        detector=detector,
        snapshot=snapshot,
        dictionary_sha256=dictionary.combined_sha256,
    )
    ok_h_emb, msg_h_emb = hyb_emb.model_ready()
    hyb_llm = LocalLLMEngine(
        cfg,
        cache=cache,
        detector=detector,
        snapshot=snapshot,
        dictionary_sha256=dictionary.combined_sha256,
    )
    ok_h_llm, msg_h_llm = hyb_llm.model_ready() if cfg.llm_enabled else (True, "Disattivato")

    if not ok_h_emb or (cfg.llm_enabled and not ok_h_llm):
        reasons = [m for ok_flag, m in ((ok_h_emb, msg_h_emb), (ok_h_llm, msg_h_llm)) if not ok_flag]
        results.append(
            BenchmarkMetrics(
                engine_name=f"Ibrido:{cfg.embedding_model}+{cfg.llm_model}",
                embedding_model=emb_spec.display_name,
                llm_model=llm_spec.display_name if cfg.llm_enabled else "Disattivato",
                device=cfg.device,
                available=False,
                reason_unavailable=" | ".join(reasons),
                dataset_origin=dataset_origin,
            )
        )
    else:
        hyb_cfg = AIConfig(
            active_mode=cfg.active_mode,
            embedding_model=cfg.embedding_model,
            llm_model=cfg.llm_model,
            llm_enabled=cfg.llm_enabled,
            auto_download_models=False,
            device=cfg.device,
            similarity_threshold=emb_spec.calibrated_threshold,
            classification_threshold=cfg.classification_threshold,
            threads=cfg.threads,
            batch_size=cfg.batch_size,
            max_ram_gb=cfg.max_ram_gb,
            fallback_to_cpu=cfg.fallback_to_cpu,
            enable_cache=use_cache,
            cache_max_mb=cfg.cache_max_mb,
            max_llm_pairs_hybrid=cfg.max_llm_pairs_hybrid,
            max_llm_clusters_hybrid=cfg.max_llm_clusters_hybrid,
            llm_timeout_sec=cfg.llm_timeout_sec,
            uncertainty_margin_low=cfg.uncertainty_margin_low,
            uncertainty_margin_high=cfg.uncertainty_margin_high,
            models_dir=cfg.models_dir,
            embedding_models=cfg.embedding_models,
            llm_models=cfg.llm_models,
        )
        hyb_engine = HybridAIEngine(hyb_cfg, dictionary, detector=detector, cache=cache)
        t0_h = time.perf_counter()
        hres = hyb_engine.run_hybrid_clustering(
            anomalies,
            threshold=emb_spec.calibrated_threshold,
            min_occurrences=1,
            snapshot=snapshot,
        )
        elapsed_h = time.perf_counter() - t0_h

        row_group: dict[int, int] = {}
        pred_clusters_h: list[set[int]] = []
        for gid, (_rep_idx, members) in enumerate(hres.refined_groups):
            grp_set = {r_i for r_i, _ in members}
            pred_clusters_h.append(grp_set)
            for r_i in grp_set:
                row_group[r_i] = gid

        text_to_indices: dict[str, list[int]] = defaultdict(list)
        for idx, txt in enumerate(anomalies):
            text_to_indices[txt].append(idx)

        hyb_preds: list[bool] = []
        for pair in gt_pairs:
            ia_list = text_to_indices.get(pair.text_a, [])
            ib_list = text_to_indices.get(pair.text_b, [])
            if ia_list and ib_list:
                ga = row_group.get(ia_list[0])
                gb = row_group.get(ib_list[0])
                hyb_preds.append(ga is not None and ga == gb)
            else:
                hyb_preds.append(False)

        c_acc_h = _compute_cluster_accuracy(pred_clusters_h, anomalies, cluster_labels)
        results.append(
            _compute_metrics(
                engine_name=f"Ibrido:{cfg.embedding_model}+{cfg.llm_model}",
                embedding_model=emb_spec.display_name,
                llm_model=llm_spec.display_name if hres.llm_active else "Disattivato/Fallback",
                device=f"{hres.embedding_info.device_used}/{hres.llm_device_used}",
                predictions=hyb_preds,
                ground_truth=ground_truth,
                total_time_sec=elapsed_h,
                num_anomalies=len(anomalies),
                peak_ram_mb=hres.peak_ram_mb,
                warnings=hres.warnings,
                cluster_accuracy=c_acc_h,
                llm_calls=hres.llm_calls,
                dataset_origin=dataset_origin,
            )
        )

    return {
        "hardware": asdict(snapshot),
        "dataset": ds_mode,
        "dataset_origin": dataset_origin,
        "dataset_notes": (
            "Dataset di test sintetico indipendente dalle evidenze Breton seed "
            "(distinto da corpus reali operator_approved_real)."
            if dataset_origin == "synthetic_test"
            else "Casi di riferimento Breton + coppie trappola."
        ),
        "dataset_anomalies": len(anomalies),
        "ground_truth_pairs": len(gt_pairs),
        "results": [asdict(r) for r in results],
    }


def export_benchmark_json(report: dict[str, Any], out_path: str | Path) -> Path:
    target = Path(out_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return target
