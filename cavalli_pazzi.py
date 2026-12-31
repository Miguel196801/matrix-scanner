# -*- coding: utf-8 -*-
"""
================================================================================
STALLA VIRTUALE "🐎 CAVALLI PAZZI $ 6.000" — V5 SUPER-SPARK + STOP & GAIN DNA
================================================================================
Modulo autonomo e leggero (usabile sia da scanner.py in Streamlit sia da
monitor_telegram.py headless su GitHub Actions alle 21:37 IT).

Regole validate su backtest reale 2025 + 2026 (33 cavalli, 01/01/2025 -> 04/12/2026):
- Budget virtuale separato in USD (tarato su Fineco Multicurrency USD):
    * $ 6.000 iniziali (2 slot × $ 3.000 base, max 1 titolo per tema).
    * Auto-alimentazione 100% con tetto massimo prudenziale $ 3.000/slot:
      taglia_slot = min(tetto_max_slot, cassa_libera - comm, equity_attuale / 2).
      Fino a $ 8.000 di Stalla reinveste al 100%; oltre $ 8.000 il surplus resta in cassaforte.
    * Commissione parametrica ($ 12,95 Conto Corrente default / switch rapido $ 2,95 Conto Trading).
    * Zainetto Minusvalenze Fineco dinamico (editabile in UI): 0% tasse finché ha capienza,
      poi riattiva automaticamente il 26% appena si esaurisce.
    * Max 2 corse chiuse all'anno sullo stesso cavallo (evita 3ª/4ª entrata stanca).
- Ingresso V5 Super-Spark (invariato + conferma opzionale Opzioni/Short):
    1) Regime mercato SPY non ROSSO (VIX <= 32)
    2) Close > SMA 10
    3) Strappo giornaliero >= +0.55×DNA (+6.6% .. +11.0%)
    4) Volumi oggi >= 2.20x media ultimi 10 giorni precedenti
    5) RSI(14) tra 40 e 75, e in salita rispetto a 3 sedute fa
- Uscita Ibrida con 🧬 Stop & Gain DNA (calcolato a bocce ferme su 120 sedute):
    * DNA S = clamp(95° percentile escursione (High-Low)/Low ultimi 120gg + 2%, 12%, 20%)
    * Fase 1 (protezione capitale fino a +2.0×S):
        - Stop iniziale -1.0×S intraday (congelato al momento dell'ingresso)
        - A +1.2×S (High) -> Stop sale a Pareggio BE tarato sulle commissioni reali A/R:
          max(+1%, (2 × commissione + $5) / taglia)
    * Fase 2 (corsa libera dopo +2.0×S):
        - A +2.0×S (High) -> Incassa 50% (con comm. Fineco attiva e fiscalità dinamica zainetto/26%)
        - Sulla 2ª metà -> Trailing SOLO IN CHIUSURA (Close < SMA 20 oppure -1.1×S dal max Close)
- Check Doppio Semaforo & Nuova Pagella d'Ammissione 24 Mesi (valuta_semaforo_cavallo_12m / _24m):
    * Semaforo 1 (🐎 Cavalli Pazzi 24M): Cap < $250B (esenti ETF), liquidità ($Vol >= $10M/gg
      oppure Vol >= 500k e $Vol >= $5M/gg), Gain Netto 24M > $0 e Win Rate >= 50% (se >= 2 corse).
    * Semaforo 2 (📋 Watchlist Tom Nash): verifica a 0 ms se i fondamentali reggono anche
      per la Watchlist principale o se il titolo va tenuto SOLO nella Stalla Cavalli Pazzi.
"""

from datetime import datetime, timedelta
import html as _html_mod
import json
import math
import os
import urllib.parse
import urllib.request
import xml.etree.ElementTree as _ET
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

try:
    import yfinance as yf
except Exception:
    yf = None

try:
    import cluster_10_engine as _c10_cp
except Exception:
    _c10_cp = None

# File di stato persistente condiviso tra Streamlit Cloud e GitHub Actions
CAVALLI_TRACKER_FILE = "cavalli_pazzi_tracker.json"
CAPITALE_INIZIALE_STALLA = 6000.0   # $ 6.000 iniziali (A1_60_40_2S: 2 slot × $ 3.000 autoalimentati — Fineco USD)
TAGLIA_SLOT_USD = 3000.0            # Taglia iniziale di ciascuno dei 2 slot
TAGLIA_SLOT_EUR = TAGLIA_SLOT_USD   # Alias retrocompatibile
TETTO_MAX_SLOT_USD = 3000.0         # Tetto massimo prudenziale per slot (oltre $ 6.000 surplus in cassaforte)
MAX_SLOT_STALLA = 2                 # Max 2 slot simultanei (max 1 cavallo per tema)
COMMISSIONE_ORDINE_USD = 12.95      # Default Fineco Conto Corrente ($ 12,95) — switch rapido in UI a $ 2,95 (Trading)
COMMISSIONE_TR_EUR = COMMISSIONE_ORDINE_USD  # Alias retrocompatibile
ZAINETTO_MINUS_DEFAULT_USD = 10000.0  # Zainetto Minusvalenze iniziale editabile (0% tasse finché ha capienza)
ALIQUOTA_TASSE = 0.26
MAX_CORSE_ANNO_CAVALLO = 2          # Max 2 operazioni chiuse/anno sullo stesso cavallo (evita 3ª entrata stanca)

# Parametri strutturali 🧬 DNA Totale (120 sedute a bocce ferme — record backtest 2025+2026)
DNA_FINESTRA_GG = 120
DNA_MIN_GG = 40
DNA_QUANTILE = 0.95
DNA_CUSCINETTO = 0.02
DNA_MIN_S = 0.12
DNA_MAX_S = 0.20
DNA_DEFAULT_S = 0.15
DNA_MOLT_ENTRY = 0.55  # Strappo d'ingresso personalizzato = +0.55 × S (+6.6% .. +11.0%)
DNA_MOLT_BE = 1.20     # Pareggio a +1.2 × S
DNA_MOLT_TP50 = 2.00   # Incasso 50% a +2.0 × S
DNA_MOLT_TRAIL = 1.10  # Trailing in chiusura a -1.1 × S dal max Close
SOGLIA_GELO_TERMOMETRO_CP = 30.0  # Sotto 30% (MA10 Watchlist > SMA 50) sospende nuovi lanci momentum (ENTRATA in pausa)
SOGLIA_GELO_USCITA_CP = 35.0      # Isteresi 30/35: si riparte solo quando la MA10 sale OLTRE 35%
SOGLIA_DTC_BADGE = 4.0            # Badge informativo Days-To-Cover (shortRatio) da >= 4 giorni (nessun impatto sulle regole V5)
UPGRADE_2027_CHIAVE = "upgrade_2027_a1"  # Flag una-tantum: allocazione $ 6.000 (2 x $ 3.000) + swap MRVL -> HUT


# 5 Temi fissi (max 1 cavallo per tema in portafoglio virtuale)
TEMI_DISPONIBILI = [
    "Quantum",
    "Energia / Nucleare",
    "Droni / Spazio",
    "AI / Data Center",
    "Batterie / Next-Gen",
]

# Query Google News RSS per catturare eventuali catalizzatori corali di settore SOLO su BUY (0 ms gli altri giorni)
QUERY_NEWS_TEMI = {
    "Quantum": '"quantum computing" OR "post-quantum cryptography" stock',
    "Energia / Nucleare": 'nuclear SMR OR "fuel cell" OR "power grid" AI stock',
    "Droni / Spazio": 'drone defense OR "space satellite" stock',
    "AI / Data Center": '"AI data center" OR "optical networking" chip stock',
    "Batterie / Next-Gen": 'eVTOL OR "battery storage" OR fintech stock',
}

# Scuderia iniziale pulita (33 cavalli validati 2025-2026: 100% verdi, senza SMCI/NBIS/UUUU!)
SCUDERIA_DEFAULT = {
    "LAES": "Quantum",
    "IONQ": "Quantum",
    "RGTI": "Quantum",
    "QBTS": "Quantum",
    "BE":   "Energia / Nucleare",
    "PLUG": "Energia / Nucleare",
    "OKLO": "Energia / Nucleare",
    "AGX":  "Energia / Nucleare",
    "RKLB": "Droni / Spazio",
    "ONDS": "Droni / Spazio",
    "ASTS": "Droni / Spazio",
    "RDW":  "Droni / Spazio",
    "MRCY": "Droni / Spazio",
    "SPCX": "Droni / Spazio",
    "HUT":  "AI / Data Center",   # Revisione Semestrale: HUT subentra a MRVL (stesso tema)
    "AAOI": "AI / Data Center",
    "SMTC": "AI / Data Center",
    "SYM":  "AI / Data Center",
    "APLD": "AI / Data Center",
    "CRDO": "AI / Data Center",
    "SOUN": "AI / Data Center",
    "BBAI": "AI / Data Center",
    "MSFT": "AI / Data Center",
    "ORCL": "AI / Data Center",
    "ALAB": "AI / Data Center",
    "EOSE": "Batterie / Next-Gen",
    "PAYS": "Batterie / Next-Gen",
    "HIMS": "Batterie / Next-Gen",
    "JOBY": "Batterie / Next-Gen",
    "ZS":   "Batterie / Next-Gen",
    # Nuovi cavalli promossi Ufficio Collocamento 2027 (BE, SOUN, BBAI già presenti sopra)
    "HNGE": "Batterie / Next-Gen",
    "NVTS": "AI / Data Center",
    "IREN": "AI / Data Center",
}


def _now_italia():
    try:
        return datetime.now(ZoneInfo("Europe/Rome"))
    except Exception:
        return datetime.now()


def _calcola_prezzo_pareggio_be(entry_price, taglia_usd, comm_usd=None):
    """
    Calcola il prezzo di Pareggio (BE) tarato sulle commissioni reali Fineco A/R:
      be_pct = max(+1.0%, (2 × commissione + $5 cuscinetto) / taglia)
    Restituisce (prezzo_be, be_pct_100) così anche con $12,95 A/R il pareggio chiude sempre in verde netto.
    """
    ep = max(0.0001, float(entry_price or 0.0))
    tg = max(100.0, float(taglia_usd or TAGLIA_SLOT_USD))
    cm = float(COMMISSIONE_ORDINE_USD if comm_usd is None else comm_usd)
    be_pct = max(0.01, (2.0 * max(0.0, cm) + 5.0) / tg)
    return round(ep * (1.0 + be_pct), 4), round(be_pct * 100.0, 2)


def _calcola_prossima_taglia_slot(stato):
    """
    Calcola la prossima taglia slot dinamica con auto-alimentazione 100% e tetto prudenziale:
      taglia = min(tetto_max_slot, cassa_libera - commissione, equity_attuale / MAX_SLOT_STALLA)
    Restituisce (taglia_usd, equity_totale, cassaforte_protetta).
    """
    comm_ord = float(stato.get("commissione_ordine_usd") if stato.get("commissione_ordine_usd") is not None else COMMISSIONE_ORDINE_USD)
    tetto_slot = float(stato.get("tetto_max_slot_usd") if stato.get("tetto_max_slot_usd") is not None else TETTO_MAX_SLOT_USD)
    cassa = float(stato.get("cassa_eur") or 0.0)
    val_ap = 0.0
    for p in (stato.get("posizioni_aperte") or {}).values():
        pr = float(p.get("prezzo_attuale") or p.get("entry_price") or 0.0)
        val_ap += float(p.get("qty") or 0.0) * pr
    equity = round(cassa + val_ap, 2)
    target = min(tetto_slot, equity / float(MAX_SLOT_STALLA))
    taglia = round(max(0.0, min(cassa - comm_ord, target)), 2)
    cassaforte = round(max(0.0, equity - (tetto_slot * float(MAX_SLOT_STALLA))), 2)
    return taglia, equity, cassaforte


def _calcola_calore_tema_10g(tema, scuderia, ohlc_map):
    """
    Calcola a 0 ms (usando solo gli OHLC già in memoria) la variazione percentuale media
    degli ultimi 10 giorni di borsa di tutti i cavalli appartenenti allo stesso Tema.
    Valore puramente informativo: non altera le regole tecniche V5 Super-Spark.
    """
    if not tema or not isinstance(scuderia, dict) or not isinstance(ohlc_map, dict):
        return None
    variazioni = []
    for tk_t, tm_t in scuderia.items():
        if tm_t != tema:
            continue
        df_t = ohlc_map.get(tk_t)
        if df_t is None or len(df_t) < 11:
            continue
        try:
            c_now = float(df_t["Close"].iloc[-1])
            c_10 = float(df_t["Close"].iloc[-11])
            if c_10 > 0:
                variazioni.append(((c_now / c_10) - 1.0) * 100.0)
        except Exception:
            continue
    if not variazioni:
        return None
    return round(float(sum(variazioni) / len(variazioni)), 1)


def _tronca_titolo_news(testo, max_len=115):
    """Pulisce spazi/entità HTML e accorcia in modo leggibile un titolo di notizia."""
    s = _html_mod.unescape(str(testo or "")).replace("\n", " ").replace("\r", " ").strip()
    s = " ".join(s.split())
    if len(s) > max_len:
        return s[: max_len - 1].rstrip() + "…"
    return s


def _scarica_news_contesto_buy(ticker, tema, timeout_sec=4.0):
    """
    Recupera in modo non bloccante (chiamata eseguita SOLO quando scatta un BUY reale):
      1) 1 notizia diretta sul titolo da Yahoo Finance (supporta sia schema legacy sia yfinance >= 0.2.50)
      2) 1 notizia recente di settore (ultimi 7gg) da Google News RSS gratuito (zero API key)
    Restituisce {'news_titolo': dict|None, 'news_tema': dict|None}.
    """
    tk_u = str(ticker or "").strip().upper()
    out = {"news_titolo": None, "news_tema": None}

    # 1) News diretta del titolo da Yahoo Finance
    if yf is not None and tk_u:
        try:
            raw_news = yf.Ticker(tk_u).news or []
            for item in raw_news:
                if not isinstance(item, dict):
                    continue
                # Schema recente yfinance (>=0.2.50): item['content']
                cnt = item.get("content") if isinstance(item.get("content"), dict) else item
                titolo = _tronca_titolo_news(cnt.get("title") or item.get("title") or "")
                if not titolo:
                    continue
                url = ""
                for k_u in ("canonicalUrl", "clickThroughUrl"):
                    sub_u = cnt.get(k_u)
                    if isinstance(sub_u, dict) and sub_u.get("url"):
                        url = str(sub_u["url"]).strip()
                        break
                if not url:
                    url = str(item.get("link") or cnt.get("link") or "").strip()
                pub = ""
                prov = cnt.get("provider")
                if isinstance(prov, dict) and prov.get("displayName"):
                    pub = str(prov["displayName"]).strip()
                elif item.get("publisher"):
                    pub = str(item.get("publisher")).strip()
                out["news_titolo"] = {"titolo": titolo, "url": url, "fonte": pub}
                break
        except Exception:
            pass

    # 1B) Fallback gratuito Google News RSS sul ticker se Yahoo .news è vuoto (tipico su small-cap!)
    if out["news_titolo"] is None and tk_u:
        try:
            q_tk = urllib.parse.quote(f'"{tk_u}" stock when:7d')
            rss_tk = f"https://news.google.com/rss/search?q={q_tk}&hl=en-US&gl=US&ceid=US:en"
            req_tk = urllib.request.Request(rss_tk, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req_tk, timeout=float(timeout_sec)) as resp_tk:
                root_tk = _ET.fromstring(resp_tk.read())
            for it in root_tk.findall("./channel/item"):
                tit_el = it.find("title")
                lnk_el = it.find("link")
                src_el = it.find("source")
                titolo = _tronca_titolo_news(tit_el.text if tit_el is not None else "")
                if not titolo:
                    continue
                url = str(lnk_el.text or "").strip() if lnk_el is not None else ""
                fonte = str(src_el.text or "").strip() if src_el is not None else ""
                out["news_titolo"] = {"titolo": titolo, "url": url, "fonte": fonte}
                break
        except Exception:
            pass

    # 2) News di settore (ultimi 7 giorni) via Google News RSS gratuito
    q_tema = QUERY_NEWS_TEMI.get(str(tema or "").strip(), "")
    if q_tema:
        try:
            q_enc = urllib.parse.quote(f"{q_tema} when:7d")
            rss_url = f"https://news.google.com/rss/search?q={q_enc}&hl=en-US&gl=US&ceid=US:en"
            req = urllib.request.Request(rss_url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=float(timeout_sec)) as resp:
                xml_bytes = resp.read()
            root = _ET.fromstring(xml_bytes)
            for it in root.findall("./channel/item"):
                tit_el = it.find("title")
                lnk_el = it.find("link")
                src_el = it.find("source")
                titolo = _tronca_titolo_news(tit_el.text if tit_el is not None else "")
                if not titolo:
                    continue
                url = str(lnk_el.text or "").strip() if lnk_el is not None else ""
                fonte = str(src_el.text or "").strip() if src_el is not None else ""
                out["news_tema"] = {"titolo": titolo, "url": url, "fonte": fonte}
                break
        except Exception:
            pass

    return out


def _mercato_usa_intraday_aperto(now_dt=None):
    """
    Ritorna True se Wall Street è nella seduta regolare aperta (Lun–Ven, 15:30–21:59 ora italiana).
    Usato come lucchetto intraday sul tasto 'Scansiona Stalla Ora' per non prendere decisioni su candela aperta.
    """
    dt = now_dt if now_dt is not None else _now_italia()
    if dt.weekday() >= 5:
        return False
    hm = dt.hour * 60 + dt.minute
    return (15 * 60 + 30) <= hm < (22 * 60)


def _verifica_finestra_revisione_semestrale(stato, now_dt=None):
    """
    Promemoria leggero a 0 ms (0 chiamate API): attivo solo 1–15 Gennaio (S1) e 1–15 Luglio (S2),
    fuso Europe/Rome, finché il semestre corrente non viene marcato completato nello stato JSON.
    """
    dt = now_dt if now_dt is not None else _now_italia()
    if dt.month == 1 and 1 <= dt.day <= 15:
        cod, lbl = f"{dt.year}-S1", f"1° Semestre {dt.year} (1–15 Gennaio)"
    elif dt.month == 7 and 1 <= dt.day <= 15:
        cod, lbl = f"{dt.year}-S2", f"2° Semestre {dt.year} (1–15 Luglio)"
    else:
        return False, "", ""
    gia_fatta = str((stato or {}).get("ultima_revisione_semestre") or "").strip() == cod
    return (not gia_fatta), cod, lbl


def stato_iniziale_stalla(
    capitale=CAPITALE_INIZIALE_STALLA,
    commissione_usd=COMMISSIONE_ORDINE_USD,
    zainetto_minus_usd=ZAINETTO_MINUS_DEFAULT_USD,
    tetto_max_slot_usd=TETTO_MAX_SLOT_USD,
):
    """Restituisce lo stato JSON pulito della Stalla Cavalli Pazzi $ 6.000 (2 Slot Autoalimentati • Fineco USD)."""
    return {
        "versione": 3,
        "valuta": "USD",
        "capitale_iniziale": round(float(capitale), 2),
        "cassa_eur": round(float(capitale), 2),
        "pool_minusvalenze": round(max(0.0, float(zainetto_minus_usd)), 2),
        "commissione_ordine_usd": round(max(0.0, float(commissione_usd)), 2),
        "tetto_max_slot_usd": round(max(500.0, float(tetto_max_slot_usd)), 2),
        "tasse_pagate_tot": 0.0,
        "commissioni_tot": 0.0,
        "posizioni_aperte": {},  # ticker -> dict
        "storico_chiusi": [],
        "scuderia": dict(SCUDERIA_DEFAULT),
        "ultima_data_eod": "",
        "ultima_revisione_semestre": "",
        "aggiornato_il": _now_italia().strftime("%d/%m/%Y %H:%M"),
        "radar_eod": {
            "spy_stato": "N/D",
            "rampa_lancio": [],
            "aggiornato_il": "",
        },
    }


def normalizza_stato_stalla(raw):
    """
    Garantisce che tutte le chiavi attese esistano nel dizionario della Stalla.
    Migra automaticamente lo stato v1 (€ 1.500) o v2 ($ 3.000) se ancora vuoto/intatto (0 aperte, 0 chiusi)
    a v3 ($ 6.000 • 2 Slot Autoalimentati con tetto $ 3.000/slot, Zainetto Minus e comm. $ 12,95).
    """
    base = stato_iniziale_stalla()
    if not isinstance(raw, dict):
        return base
    # Migrazione automatica pulita se la vecchia Stalla v1/v2 è ancora intatta (0 aperte, 0 chiusi)
    if (
        int(raw.get("versione") or 1) < 3
        and not raw.get("posizioni_aperte")
        and not raw.get("storico_chiusi")
    ):
        migrato = dict(base)
        if isinstance(raw.get("scuderia"), dict) and raw.get("scuderia"):
            migrato["scuderia"] = dict(raw["scuderia"])
        if isinstance(raw.get("radar_eod"), dict):
            migrato["radar_eod"] = dict(raw["radar_eod"])
        return migrato
    out = dict(base)
    out.update(raw)
    if out.get("commissione_ordine_usd") is None:
        out["commissione_ordine_usd"] = float(COMMISSIONE_ORDINE_USD)
    if out.get("tetto_max_slot_usd") is None:
        out["tetto_max_slot_usd"] = float(TETTO_MAX_SLOT_USD)
    if not isinstance(out.get("posizioni_aperte"), dict):
        out["posizioni_aperte"] = {}
    if not isinstance(out.get("storico_chiusi"), list):
        out["storico_chiusi"] = []
    if not isinstance(out.get("scuderia"), dict) or not out["scuderia"]:
        out["scuderia"] = dict(SCUDERIA_DEFAULT)
    if not isinstance(out.get("radar_eod"), dict):
        out["radar_eod"] = dict(base["radar_eod"])

    # Swap semestrale MRVL -> HUT (stesso tema AI / Data Center): MAI con trade aperto su MRVL
    # (se MRVL è in corsa resta in scuderia e lo scambio viene ritentato al giro successivo)
    scud = dict(out["scuderia"])
    # Zavorre rimosse dalla scuderia (30 titoli): escono solo se NON hanno un trade aperto (una-tantum, poi flag)
    if not out.get("zavorre_2027_rimosse"):
        for _zav in ("AMSC", "KTOS", "SAIL"):
            if _zav in scud and _zav not in out["posizioni_aperte"]:
                scud.pop(_zav)
                out["scuderia"] = scud
        if not any(_z in scud for _z in ("AMSC", "KTOS", "SAIL")):
            out["zavorre_2027_rimosse"] = True
    if "MRVL" in scud and "MRVL" not in out["posizioni_aperte"]:
        tema_mrvl = scud.pop("MRVL")
        if "HUT" not in scud:
            scud["HUT"] = tema_mrvl
        out["scuderia"] = scud
    elif "HUT" not in scud and "MRVL" not in scud:
        scud["HUT"] = "AI / Data Center"
        out["scuderia"] = scud

    # Allocazione A1_60_40_2S una-tantum (NON distruttiva): capitale virtuale $ 6.000 (2 x $ 3.000),
    # storico e posizioni aperte intatti; il versamento virtuale extra entra in cassa e in capitale_iniziale
    if not out.get(UPGRADE_2027_CHIAVE):
        cap_old = float(out.get("capitale_iniziale") or 0.0)
        if cap_old < CAPITALE_INIZIALE_STALLA:
            extra = round(CAPITALE_INIZIALE_STALLA - cap_old, 2)
            out["capitale_iniziale"] = round(CAPITALE_INIZIALE_STALLA, 2)
            out["cassa_eur"] = round(float(out.get("cassa_eur") or 0.0) + extra, 2)
        if float(out.get("tetto_max_slot_usd") or 0.0) < TETTO_MAX_SLOT_USD:
            out["tetto_max_slot_usd"] = float(TETTO_MAX_SLOT_USD)
        out[UPGRADE_2027_CHIAVE] = True
    return out


def _calcola_indicatori_cavallo(df_in):
    """Calcola SMA 10, SMA 20, Vol Ratio 10gg precedenti, Chg %, RSI 14, RSI 3gg fa e DNA 120gg."""
    if df_in is None or df_in.empty or len(df_in) < 20:
        return None
    df = df_in.dropna(subset=["Open", "High", "Low", "Close", "Volume"]).copy()
    if len(df) < 20:
        return None
    if getattr(df.index, "tz", None) is not None:
        df.index = df.index.tz_localize(None)
    df["SMA10"] = df["Close"].rolling(10).mean()
    df["SMA20"] = df["Close"].rolling(20).mean()
    # Media volumi dei 10 giorni PRECEDENTI (shift 1) per misurare il vero picco del giorno stesso
    df["VOL10_PREV"] = df["Volume"].shift(1).rolling(10).mean()
    df["VOL_RATIO"] = df["Volume"] / df["VOL10_PREV"].replace(0, np.nan)
    df["CHG_PCT"] = df["Close"].pct_change() * 100.0
    delta = df["Close"].diff()
    gain = delta.where(delta > 0, 0.0).rolling(14).mean()
    loss = (-delta.where(delta < 0, 0.0)).rolling(14).mean()
    rs = gain / loss.replace(0, np.nan)
    df["RSI14"] = 100.0 - (100.0 / (1.0 + rs))
    df["RSI_3G_FA"] = df["RSI14"].shift(3)
    # 🧬 DNA strutturale 120 sedute "a bocce ferme": 95° percentile di (High-Low)/Low + 2%, clamp [12%, 20%]
    df["RANGE_PCT"] = (df["High"] - df["Low"]) / df["Low"].replace(0, np.nan)
    df["DNA_S"] = (
        df["RANGE_PCT"].shift(1).rolling(DNA_FINESTRA_GG, min_periods=DNA_MIN_GG).quantile(DNA_QUANTILE)
        + DNA_CUSCINETTO
    ).clip(lower=DNA_MIN_S, upper=DNA_MAX_S)
    return df


def _estrai_dna_riga(row):
    """
    Estrae da una riga OHLCV i 4 parametri personalizzati 🧬 Stop & Gain DNA:
      (s_dna, be_trig, tp50_trig, trail_pct) in forma decimale (es. 0.15 = 15%).
    Se lo storico è corto (< 40 sedute), usa il fallback prudente 15%.
    """
    try:
        val = row.get("DNA_S") if hasattr(row, "get") else row["DNA_S"]
        s = float(val) if pd.notna(val) else DNA_DEFAULT_S
    except Exception:
        s = DNA_DEFAULT_S
    s = max(DNA_MIN_S, min(DNA_MAX_S, s))
    return (
        round(s, 4),
        round(s * DNA_MOLT_BE, 4),
        round(s * DNA_MOLT_TP50, 4),
        round(s * DNA_MOLT_TRAIL, 4),
    )


def _soglia_entrata_dna_pct(row):
    """Restituisce lo strappo giornaliero minimo personalizzato 🧬 (+0.55 × DNA_S, range +6.6%..+11.0%)."""
    s_dna, _, _, _ = _estrai_dna_riga(row)
    return round(s_dna * DNA_MOLT_ENTRY * 100.0, 2)


def _verifica_trigger_riga(row):
    """
    Regola V5 Super-Spark + 🧬 Entrata DNA (validata 2025 + 2026):
      Close > SMA10  AND  Oggi >= +0.55×DNA (+6.6%..+11.0%)  AND  Vol >= 2.20x (10gg)
      AND  40 <= RSI14 <= 75  AND  RSI14 > RSI_3G_FA
    """
    try:
        if (
            pd.isna(row["SMA10"])
            or pd.isna(row["VOL_RATIO"])
            or pd.isna(row["RSI14"])
            or pd.isna(row["RSI_3G_FA"])
            or pd.isna(row["CHG_PCT"])
        ):
            return False
        soglia_in = _soglia_entrata_dna_pct(row)
        return (
            float(row["Close"]) > float(row["SMA10"])
            and float(row["CHG_PCT"]) >= soglia_in
            and float(row["VOL_RATIO"]) >= 2.20
            and 40.0 <= float(row["RSI14"]) <= 75.0
            and float(row["RSI14"]) > float(row["RSI_3G_FA"])
        )
    except Exception:
        return False


def _ripara_close_nan_da_1m(df, ticker, max_ultime=3):
    """
    Ripara eventuali candele daily recenti con Close = NaN (bug Yahoo Finance)
    recuperando l'ultimo Close intraday a 1 minuto dello stesso giorno.
    A costo zero (0 ms, nessuna chiamata di rete) se non ci sono NaN nelle ultime righe.
    """
    if df is None or not isinstance(df, pd.DataFrame) or df.empty or "Close" not in df.columns or yf is None:
        return df
    try:
        coda = df.tail(max_ultime)
        righe_nan = [idx for idx, val in coda["Close"].items() if pd.isna(val)]
        if not righe_nan:
            return df
        tk_u = str(ticker or "").strip().upper()
        if not tk_u:
            return df
        df_1m = yf.Ticker(tk_u).history(period="5d", interval="1m", prepost=False)
        if df_1m is None or df_1m.empty or "Close" not in df_1m.columns:
            return df
        out = df.copy()
        idx_1m_dates = df_1m.index.date
        for idx in righe_nan:
            data_rif = idx.date() if hasattr(idx, "date") else pd.Timestamp(idx).date()
            barre_giorno = df_1m[idx_1m_dates == data_rif]
            if barre_giorno.empty:
                continue
            closes_1m = barre_giorno["Close"].dropna()
            if closes_1m.empty:
                continue
            c_fix = float(closes_1m.iloc[-1])
            if "Low" in out.columns and pd.notna(out.at[idx, "Low"]):
                c_fix = max(c_fix, float(out.at[idx, "Low"]))
            if "High" in out.columns and pd.notna(out.at[idx, "High"]):
                c_fix = min(c_fix, float(out.at[idx, "High"]))
            out.at[idx, "Close"] = c_fix
            if "Open" in out.columns and pd.isna(out.at[idx, "Open"]) and "Open" in barre_giorno.columns:
                opens_1m = barre_giorno["Open"].dropna()
                if not opens_1m.empty:
                    out.at[idx, "Open"] = float(opens_1m.iloc[0])
            if "Volume" in out.columns and (pd.isna(out.at[idx, "Volume"]) or float(out.at[idx, "Volume"] or 0) <= 0):
                if "Volume" in barre_giorno.columns:
                    vol_sum = float(barre_giorno["Volume"].fillna(0).sum())
                    if vol_sum > 0:
                        out.at[idx, "Volume"] = vol_sum
        return out
    except Exception:
        return df


def _scarica_ohlc_singolo(ticker, period="14mo"):
    """Scarica storico giornaliero pulito da Yahoo Finance per un singolo ticker."""
    if yf is None:
        return None
    try:
        tk_u = str(ticker).strip().upper()
        df = yf.Ticker(tk_u).history(period=period, interval="1d")
        df = _ripara_close_nan_da_1m(df, tk_u)
        return _calcola_indicatori_cavallo(df)
    except Exception:
        return None


def _giorni_utili_cp(ticker, info_fn=None):
    """Giorni alla prossima trimestrale (solo informativo, mai bloccante). None se non disponibile."""
    try:
        import staffetta_tom_nash as _stn_u
        tk_u = str(ticker or "").strip().upper()
        inf = info_fn(tk_u) if callable(info_fn) else (yf.Ticker(tk_u).info if yf is not None else {})
        gg = _stn_u._estrai_giorni_utili_info(inf or {})
        return int(gg) if gg is not None else None
    except Exception:
        return None


def _scarica_short_e_opzioni_light(ticker, info_fn=None, opt_fn=None, return_info=False):
    """
    Recupera in modo non bloccante Short % of Float e Call/Put OI opzioni (se disponibili).
    Restituisce (short_pct_float_0_100, opt_ratio_oi, opt_stato) oppure, se return_info=True,
    anche il dizionario Yahoo .info già scaricato (zero chiamate extra per il 2° semaforo).
    """
    tk_u = str(ticker or "").strip().upper()
    short_pct = None
    opt_ratio = None
    opt_stato = "N/D"
    inf_out = {}
    try:
        inf = info_fn(tk_u) if callable(info_fn) else (yf.Ticker(tk_u).info if yf is not None else {})
        if isinstance(inf, dict):
            inf_out = inf
            sp = inf.get("shortPercentOfFloat")
            if sp is not None:
                sp_f = float(sp)
                short_pct = round(sp_f * 100.0 if sp_f <= 1.5 else sp_f, 1)
    except Exception:
        short_pct = None
    try:
        if callable(opt_fn):
            opt = opt_fn(tk_u)
            if isinstance(opt, dict):
                opt_ratio = float(opt.get("ratio_oi") or 0.0)
                opt_stato = str(opt.get("stato") or "NEUTRO").upper()
    except Exception:
        pass
    if return_info:
        return short_pct, opt_ratio, opt_stato, inf_out
    return short_pct, opt_ratio, opt_stato


def valuta_semaforo_watchlist_tom_nash(inf):
    """
    2° Semaforo a 0 ms (usa il dizionario .info già scaricato): valuta se il titolo ha
    fondamentali sufficienti per entrare anche nella Watchlist principale Tom Nash oppure
    se va tenuto esclusivamente nella Stalla Cavalli Pazzi.
    """
    if not isinstance(inf, dict) or not inf:
        return {
            "semaforo": "GIALLO",
            "badge": "🟡 WATCHLIST TOM NASH — Dati Fondamentali N/D",
            "motivo": "Dati di bilancio Yahoo non disponibili al momento: impossibile certificare i fondamentali.",
        }

    def _num(k):
        v = inf.get(k)
        if v is None:
            return None
        try:
            f = float(v)
            return None if (math.isnan(f) or math.isinf(f)) else f
        except Exception:
            return None

    mcap = _num("marketCap") or 0.0
    cap_b = mcap / 1e9
    rev_g = _num("revenueGrowth")
    op_m = _num("operatingMargins")
    prof_m = _num("profitMargins")
    fcf = _num("freeCashflow")
    cash = _num("totalCash")
    debt = _num("totalDebt")
    curr_r = _num("currentRatio")
    f_pe = _num("forwardPE")

    # Sintesi numeri leggibile in 1 riga
    pezzi = []
    if cap_b >= 0.05:
        pezzi.append(f"Cap ${cap_b:.1f}B" if cap_b >= 1.0 else f"Cap ${mcap/1e6:.0f}M")
    if rev_g is not None:
        pezzi.append(f"Ricavi {rev_g*100:+.0f}%")
    if op_m is not None:
        pezzi.append(f"Marg.Op {op_m*100:+.0f}%")
    if fcf is not None:
        pezzi.append(f"FCF {'+' if fcf >= 0 else ''}${fcf/1e6:.0f}M")
    if f_pe is not None and f_pe > 0:
        pezzi.append(f"Fwd P/E {f_pe:.1f}x")
    sintesi = " • ".join(pezzi) if pezzi else "Bilancio parziale"

    # Eccezione banche/fintech (Financial Services): i depositi clienti appaiono nel debito Yahoo
    settore_l = str(inf.get("sector") or "").lower()
    ind_l = str(inf.get("industry") or "").lower()
    is_finanziario = ("financial" in settore_l) or ("bank" in ind_l) or ("credit" in ind_l)

    fcf_pos = (fcf is not None and fcf > 0)
    profittevole_gaap = (
        (op_m is not None and op_m >= 0.05)
        or (prof_m is not None and prof_m >= 0.05)
    )
    cassa_sana = (
        (cash is not None and debt is not None and cash >= debt)
        or (curr_r is not None and curr_r >= 1.2)
        or (is_finanziario and profittevole_gaap and cap_b >= 2.0)
    )
    crescita_ok = (rev_g is not None and rev_g >= 0.05)
    pe_sano = (f_pe is not None and 0.0 < f_pe < 55.0)

    if cap_b >= 2.0 and crescita_ok and profittevole_gaap and cassa_sana and pe_sano:
        return {
            "semaforo": "VERDE",
            "badge": "🟢 WATCHLIST TOM NASH — Compatibile",
            "motivo": f"Azienda solida e profittevole con multiplo sano ({sintesi}): può stare anche nella Watchlist principale.",
        }
    if cap_b >= 1.0 and (crescita_ok or fcf_pos) and (cassa_sana or fcf_pos):
        difetti = []
        if op_m is not None and op_m < 0.05:
            difetti.append("margine operativo GAAP ancora negativo/basso")
        if f_pe is None or f_pe <= 0 or f_pe >= 55.0:
            difetti.append("multiplo P/E elevato o non ancora compresso")
        if cap_b < 2.0:
            difetti.append("capitalizzazione medio-piccola")
        nota_dif = f" (attenzione: {', '.join(difetti)})" if difetti else ""
        return {
            "semaforo": "GIALLO",
            "badge": "🟡 WATCHLIST TOM NASH — Osservata Speciale",
            "motivo": f"Azienda reale con ricavi/cassa veri ({sintesi}){nota_dif}: ottima come Cavallo, prudenza per il portafoglio lungo.",
        }
    return {
        "semaforo": "ROSSO",
        "badge": "🔴 SOLO CAVALLI PAZZI — NO Watchlist",
        "motivo": f"Profilo puramente speculativo/in perdita ({sintesi}): VIETATA nel portafoglio Tom Nash, usabile solo a slot controllati in Stalla.",
    }


def calcola_punteggio_cavallo(vol_ratio, chg_pct, short_pct=None, opt_stato="N/D"):
    """Calcola punteggio di classifica (0..100) per ordinare i cavalli scattati nello stesso giorno."""
    pts_vol = min(35.0, max(0.0, float(vol_ratio or 0.0) * 8.0))
    pts_chg = min(30.0, max(0.0, float(chg_pct or 0.0) * 1.5))
    pts_short = 0.0
    if short_pct is not None:
        if float(short_pct) >= 20.0:
            pts_short = 18.0
        elif float(short_pct) >= 15.0:
            pts_short = 10.0
    pts_opt = 15.0 if str(opt_stato or "").upper() == "RIALZISTA" else 0.0
    return int(round(min(100.0, pts_vol + pts_chg + pts_short + pts_opt)))


def valuta_semaforo_cavallo_12m(
    ticker,
    info_fn=None,
    opt_fn=None,
    budget_sim=None,
    commissione_sim=None,
    aliquota_tasse_sim=None,
    salta_fondamentali=False,
    giorni_finestra=730,
):
    """
    Check Doppio Semaforo & Nuova Pagella d'Ammissione 24 Mesi (alias valuta_semaforo_cavallo_24m).
    Simula fedelmente la regola V5 Super-Spark + 🧬 Stop & Gain DNA (120gg a bocce ferme,
    slot configurabile default $ 2.000, comm. configurabile default $ 12,95 Fineco,
    Pareggio BE tarato sulle commissioni A/R, tasse configurabili + minusvalenze, max 2 corse/anno)
    sugli ultimi 24 mesi reali (730 giorni di calendario):
      - semaforo: 'VERDE' | 'GIALLO' | 'ROSSO' (Nuova Pagella d'Ammissione 24M)
      - pagella_24m: dettaglio strutturato dei 4 controlli (Cap/ETF, Liquidità, Gain 24M, Win Rate)
      - watchlist_tn: dict del 2° semaforo (📋 Watchlist Tom Nash, calcolato a 0 ms)
      - dna: dict con soglie personalizzate odierne (Stop, BE, TP50, Trail)
      - badge, motivo, metriche, trades, stato_oggi, short_pct, opt_ratio, opt_stato.
    """
    tk_u = str(ticker or "").strip().upper()
    if not tk_u:
        return {"ok": False, "errore": "Inserisci un ticker valido."}
    cap_slot = float(budget_sim) if (budget_sim is not None and float(budget_sim) > 0) else float(TAGLIA_SLOT_USD)
    comm_ord = float(commissione_sim) if (commissione_sim is not None and float(commissione_sim) >= 0) else float(COMMISSIONE_ORDINE_USD)
    aliq_tax = float(aliquota_tasse_sim) if (aliquota_tasse_sim is not None and float(aliquota_tasse_sim) >= 0) else float(ALIQUOTA_TASSE)
    n_gg = int(giorni_finestra or 730)
    mesi_lbl = 24 if n_gg >= 500 else 12
    # Scarichiamo 3 anni così anche i segnali di 24 mesi fa hanno già 120 sedute pregresse per il DNA!
    df = _scarica_ohlc_singolo(tk_u, period="3y")
    if df is None or len(df) < 40:
        return {"ok": False, "errore": f"Dati storici insufficienti per {tk_u} (servono almeno 40 sedute)."}

    # Liquidità media ultimi 20 giorni (volume pezzi + controvalore USD)
    vol_20 = float(df["Volume"].tail(20).mean())
    dv_20 = float((df["Close"] * df["Volume"]).tail(20).mean())
    cut = df.index[-1] - pd.Timedelta(days=n_gg)
    sub = df[df.index >= cut].copy()

    pos = None
    trades = []
    eventi_grafico = []  # Lista eventi virtuali (BUY / TP50 / SELL) per il grafico isolato 24m
    pool_mv = 0.0
    colpi_35 = 0
    corse_per_anno = {}  # Regola anti-cavallo spremuto: max 2 corse/anno sullo stesso titolo

    for dt, row in sub.iterrows():
        c, hi, lo = float(row["Close"]), float(row["High"]), float(row["Low"])
        sma10 = float(row["SMA10"]) if pd.notna(row["SMA10"]) else c
        sma20 = float(row["SMA20"]) if ("SMA20" in row and pd.notna(row["SMA20"])) else sma10
        dt_iso = dt.strftime("%Y-%m-%d")
        anno_dt = dt.year
        if pos is None:
            if _verifica_trigger_riga(row) and corse_per_anno.get(anno_dt, 0) < MAX_CORSE_ANNO_CAVALLO:
                s_dna, be_trig, tp50_trig, trail_pct = _estrai_dna_riga(row)
                be_price, be_pct_eff = _calcola_prezzo_pareggio_be(c, cap_slot, comm_ord)
                pos = {
                    "entry_dt": dt, "entry_p": c, "max_close": c,
                    "stop_p": c * (1.0 - s_dna), "be_price": be_price, "be_pct_eff": be_pct_eff,
                    "be_done": False, "half_done": False,
                    "half_netto": 0.0, "qty": cap_slot / c, "inv": cap_slot,
                    "dna_s": s_dna, "be_trig": be_trig, "tp50_trig": tp50_trig, "trail_pct": trail_pct,
                }
                eventi_grafico.append({
                    "data": dt_iso,
                    "prezzo": round(c, 3),
                    "tipo": "BUY",
                    "testo": (
                        f"BUY ${c:.2f} ({dt.strftime('%d/%m/%y')}) • Vol {float(row['VOL_RATIO']):.1f}x • "
                        f"+{float(row['CHG_PCT']):.1f}% • DNA -{s_dna*100:.1f}%"
                    ),
                })
        else:
            if c > pos["max_close"]:
                pos["max_close"] = c
            chiusa = False
            exit_p = c
            motivo = ""
            if not pos["half_done"]:
                if lo <= pos["stop_p"]:
                    exit_p = pos["stop_p"]
                    motivo = f"Pareggio +{pos['be_pct_eff']:.2f}%" if pos["be_done"] else f"Stop DNA -{pos['dna_s']*100:.1f}%"
                    chiusa = True
                else:
                    if (not pos["be_done"]) and hi >= pos["entry_p"] * (1.0 + pos["be_trig"]):
                        pos["be_done"] = True
                        pos["stop_p"] = max(pos["stop_p"], pos["be_price"])
                    if hi >= pos["entry_p"] * (1.0 + pos["tp50_trig"]):
                        tp_p = pos["entry_p"] * (1.0 + pos["tp50_trig"])
                        q_h = pos["qty"] * 0.5
                        gain_l = (q_h * tp_p) - (pos["inv"] * 0.5) - comm_ord
                        tasse = 0.0
                        if gain_l > 0:
                            usa_mv = min(pool_mv, gain_l)
                            pool_mv -= usa_mv
                            tasse = (gain_l - usa_mv) * aliq_tax
                        pos["half_netto"] = gain_l - tasse
                        pos["qty"] -= q_h
                        pos["inv"] *= 0.5
                        pos["half_done"] = True
                        pos["be_done"] = True
                        colpi_35 += 1
                        eventi_grafico.append({
                            "data": dt_iso,
                            "prezzo": round(tp_p, 3),
                            "tipo": "TP50",
                            "testo": f"TP 50% (+{pos['tp50_trig']*100:.1f}% DNA) ${tp_p:.2f} • Incassati $ {pos['half_netto']:+.2f}",
                        })
            else:
                # 2ª metà libera: Trailing SOLO IN CHIUSURA su SMA 20 oppure -1.1×S dal max Close (Salva-ALAB!)
                trail_c = max(pos["be_price"], pos["max_close"] * (1.0 - pos["trail_pct"]))
                if c < sma20 or c <= trail_c:
                    exit_p = c
                    motivo = "TP+SMA20" if c < sma20 else f"TP+Trail -{pos['trail_pct']*100:.1f}%"
                    chiusa = True

            if chiusa:
                # Contabilizza sempre 2 commissioni A/R (BUY + SELL finale); la comm. dell'eventuale TP50 è già in half_netto
                gain_l = (pos["qty"] * exit_p) - pos["inv"] - (comm_ord * 2.0)
                tasse = 0.0
                if gain_l > 0:
                    usa_mv = min(pool_mv, gain_l)
                    pool_mv -= usa_mv
                    tasse = (gain_l - usa_mv) * aliq_tax
                elif gain_l < 0:
                    pool_mv += abs(gain_l)
                pnl_tot = round(pos["half_netto"] + (gain_l - tasse), 2)
                corse_per_anno[anno_dt] = corse_per_anno.get(anno_dt, 0) + 1
                trades.append({
                    "Entrata": pos["entry_dt"].strftime("%Y-%m-%d"),
                    "Prezzo In $": round(pos["entry_p"], 2),
                    "Uscita": dt_iso,
                    "Prezzo Out $": round(exit_p, 2),
                    "Esito": motivo,
                    "Netto $": pnl_tot,
                })
                eventi_grafico.append({
                    "data": dt_iso,
                    "prezzo": round(exit_p, 3),
                    "tipo": "BE" if "Pareggio" in motivo else ("SELL_WIN" if pnl_tot > 0 else "SELL_LOSS"),
                    "testo": f"{motivo} ${exit_p:.2f} • Netto $ {pnl_tot:+.2f}",
                })
                pos = None

    if pos is not None:
        last_c = float(sub["Close"].iloc[-1])
        pnl_op = round(pos["half_netto"] + ((pos["qty"] * last_c) - pos["inv"] - comm_ord), 2)
        trades.append({
            "Entrata": pos["entry_dt"].strftime("%Y-%m-%d"),
            "Prezzo In $": round(pos["entry_p"], 2),
            "Uscita": "APERTO",
            "Prezzo Out $": round(last_c, 2),
            "Esito": "In corsa (TP 50%)" if pos["half_done"] else "In corsa",
            "Netto $": pnl_op,
        })

    pnl_24m = round(sum(t["Netto $"] for t in trades), 2)
    n_tr = len(trades)
    n_win = sum(1 for t in trades if t["Netto $"] > 0)
    win_rate = round((n_win / n_tr) * 100.0, 0) if n_tr > 0 else 0.0
    best_tr = max((t["Netto $"] for t in trades), default=0.0)

    # Stato tecnico odierno + DNA attuale (calcolato a bocce ferme sugli ultimi 120gg)
    last_r = df.iloc[-1]
    trig_oggi = _verifica_trigger_riga(last_r)
    s_cur, be_cur, tp50_cur, trail_cur = _estrai_dna_riga(last_r)
    dna_cur = {
        "entry_pct": round(s_cur * DNA_MOLT_ENTRY * 100.0, 1),
        "s_pct": round(s_cur * 100.0, 1),
        "be_pct": round(be_cur * 100.0, 1),
        "tp50_pct": round(tp50_cur * 100.0, 1),
        "trail_pct": round(trail_cur * 100.0, 1),
    }

    cap_b = 0.0
    quote_type = ""
    if salta_fondamentali:
        short_pct, opt_ratio, opt_stato, inf_dict = None, None, "N/D", {}
        watchlist_tn = {}
    else:
        short_pct, opt_ratio, opt_stato, inf_dict = _scarica_short_e_opzioni_light(
            tk_u, info_fn=info_fn, opt_fn=opt_fn, return_info=True
        )
        watchlist_tn = valuta_semaforo_watchlist_tom_nash(inf_dict)
        if isinstance(inf_dict, dict):
            quote_type = str(inf_dict.get("quoteType") or "").upper()
            try:
                mc_v = inf_dict.get("marketCap")
                if mc_v is not None and float(mc_v) > 0:
                    cap_b = float(mc_v) / 1e9
            except Exception:
                cap_b = 0.0
        # Fallback leggero su fast_info se marketCap o quoteType mancavano dal dict .info
        if (cap_b <= 0.0 or not quote_type) and yf is not None:
            try:
                fi = yf.Ticker(tk_u).fast_info
                if not quote_type:
                    quote_type = str(getattr(fi, "quote_type", "") or "").upper()
                if cap_b <= 0.0:
                    mc_f = getattr(fi, "market_cap", None)
                    if mc_f and float(mc_f) > 0:
                        cap_b = float(mc_f) / 1e9
            except Exception:
                pass

    # Nuova Pagella d'Ammissione 24 Mesi (esenzione Market Cap per ETF e SPCX)
    is_etf = (quote_type in ("ETF", "MUTUALFUND", "INDEX")) or (tk_u == "SPCX")
    ok_cap = True if is_etf else ((cap_b < 250.0) if cap_b > 0 else True)
    ok_liq = (dv_20 >= 10_000_000) or (vol_20 >= 500_000 and dv_20 >= 5_000_000)
    ok_gain = (pnl_24m > 0.0)
    ok_wr = (n_tr < 2) or (win_rate >= 50.0)

    cap_lbl = (
        "ETF / Esente Cap"
        if is_etf
        else (f"${cap_b:,.1f}B (< $250B)" if (cap_b > 0 and ok_cap) else (f"${cap_b:,.1f}B (>= $250B MegaCap)" if cap_b > 0 else "N/D"))
    )
    liq_lbl = f"${dv_20/1e6:.1f}M/gg • Vol {vol_20/1e3:.0f}k"
    pagella_24m = {
        "cap_b": round(cap_b, 2),
        "is_etf": is_etf,
        "vol_20": round(vol_20, 0),
        "dv_20": round(dv_20, 0),
        "ok_cap": ok_cap,
        "ok_liq": ok_liq,
        "ok_gain": ok_gain,
        "ok_wr": ok_wr,
        "checks": [
            {"nome": "Taglia / Cap", "stato": "OK" if ok_cap else "KO", "dettaglio": cap_lbl},
            {"nome": "Liquidità 20gg", "stato": "OK" if ok_liq else "KO", "dettaglio": liq_lbl},
            {
                "nome": f"Gain Netto {mesi_lbl}M",
                "stato": "OK" if (n_tr >= 1 and ok_gain) else ("WARN" if n_tr == 0 else "KO"),
                "dettaglio": f"$ {pnl_24m:+,.2f} ({n_tr} corse)" if n_tr > 0 else "0 corse",
            },
            {
                "nome": "Win Rate",
                "stato": "OK" if (n_tr >= 1 and ok_wr) else ("WARN" if (n_tr == 0 or ok_gain) else "KO"),
                "dettaglio": f"{win_rate:.0f}% ({n_win}/{n_tr})" if n_tr > 0 else "N/D (0 corse)",
            },
        ],
    }

    # Verdetto Semaforo 1 — Nuova Pagella d'Ammissione 24M
    if not ok_cap:
        sem = "ROSSO"
        badge = "🔴 SEMAFORO ROSSO — MegaCap Lenta (>= $250B)"
        motivo = (
            f"Capitalizzazione troppo grande (${cap_b:,.1f}B >= $250B): titolo da Palestra/Core, "
            f"non da Cavalli Pazzi (su {mesi_lbl}M: {n_tr} corse, P&L $ {pnl_24m:+,.2f})."
        )
    elif not ok_liq:
        sem = "ROSSO"
        badge = "🔴 SEMAFORO ROSSO — Liquidità Insufficiente"
        motivo = (
            f"Scambi medi 20gg sotto soglia ({liq_lbl}; richiesti >= $10M/gg oppure Vol >= 500k e >= $5M/gg): "
            f"alto rischio di spread e manipolazione."
        )
    elif n_tr >= 1 and not ok_gain:
        sem = "ROSSO"
        badge = f"🔴 SEMAFORO ROSSO — Storico {mesi_lbl}M Negativo"
        motivo = (
            f"Negli ultimi {mesi_lbl} mesi (comm. $ {comm_ord:.2f}) il bilancio è negativo: "
            f"{n_tr} corse, Win Rate {win_rate:.0f}%, P&L netto $ {pnl_24m:+,.2f}. Meglio scartarlo!"
        )
    elif n_tr == 0:
        sem = "GIALLO"
        badge = f"🟡 SEMAFORO GIALLO — Nessun Super-Spark ({mesi_lbl}M)"
        motivo = (
            f"Cap e liquidità regolari ({liq_lbl}), ma negli ultimi {mesi_lbl} mesi non ha mai acceso "
            f"il trigger DNA (+{dna_cur['entry_pct']:.1f}% e Vol >= 2.2x): titolo dormiente o troppo calmo."
        )
    elif not ok_wr:
        sem = "GIALLO"
        badge = f"🟡 SEMAFORO GIALLO — Gain Positivo ma Win Rate Basso"
        motivo = (
            f"Cap e liquidità OK, P&L {mesi_lbl}M positivo ($ {pnl_24m:+,.2f} su {n_tr} corse), "
            f"ma Win Rate {win_rate:.0f}% < 50%: dipende da 1 singolo colpo, valutare con cautela."
        )
    else:
        sem = "VERDE"
        badge = f"🟢 SEMAFORO VERDE — Promosso Pagella {mesi_lbl}M"
        motivo = (
            f"Supera tutti i 4 controlli ({cap_lbl} • {liq_lbl}): negli ultimi {mesi_lbl} mesi "
            f"{n_tr} corse, Win Rate {win_rate:.0f}%, P&L netto $ {pnl_24m:+,.2f} (miglior colpo $ {best_tr:+,.2f})."
        )

    # Serie leggera per il grafico simulazione isolato (zero chiamate API extra)
    serie_grafico = {
        "date": [d.strftime("%Y-%m-%d") for d in sub.index],
        "close": [round(float(x), 3) for x in sub["Close"]],
        "sma10": [round(float(x), 3) if pd.notna(x) else None for x in sub["SMA10"]],
        "sma20": [round(float(x), 3) if pd.notna(x) else None for x in sub["SMA20"]],
    }
    capitale_finale_sim = round(cap_slot + pnl_24m, 2)
    rendimento_sim_pct = round((pnl_24m / cap_slot) * 100.0, 1) if cap_slot > 0 else 0.0

    return {
        "ok": True,
        "ticker": tk_u,
        "mesi_sim": mesi_lbl,
        "semaforo": sem,
        "badge": badge,
        "motivo": motivo,
        "pagella_24m": pagella_24m,
        "dna": dna_cur,
        "watchlist_tn": watchlist_tn,
        "n_trades": n_tr,
        "n_win": n_win,
        "win_rate": win_rate,
        "pnl_12m_eur": pnl_24m,   # Alias retrocompatibile
        "pnl_24m_usd": pnl_24m,
        "capitale_iniziale_sim": cap_slot,
        "capitale_finale_sim": capitale_finale_sim,
        "rendimento_sim_pct": rendimento_sim_pct,
        "commissione_sim": comm_ord,
        "best_trade_eur": round(best_tr, 2),
        "colpi_35": colpi_35,
        "vol_20g": round(vol_20, 0),
        "dollar_vol_20g": round(dv_20, 0),
        "trades": trades,
        "eventi_grafico": eventi_grafico,
        "serie_grafico": serie_grafico,
        "short_pct": short_pct,
        "opt_ratio": opt_ratio,
        "opt_stato": opt_stato,
        "oggi": {
            "data": df.index[-1].strftime("%Y-%m-%d"),
            "close": round(float(last_r["Close"]), 2),
            "sma10": round(float(last_r["SMA10"]), 2) if pd.notna(last_r["SMA10"]) else None,
            "chg_pct": round(float(last_r["CHG_PCT"]), 2) if pd.notna(last_r["CHG_PCT"]) else 0.0,
            "vol_ratio": round(float(last_r["VOL_RATIO"]), 2) if pd.notna(last_r["VOL_RATIO"]) else 0.0,
            "rsi": round(float(last_r["RSI14"]), 1) if pd.notna(last_r["RSI14"]) else 50.0,
            "trigger_oggi": bool(trig_oggi),
        },
    }


# Alias esplicito 24M per chiarezza e retrocompatibilità totale
valuta_semaforo_cavallo_24m = valuta_semaforo_cavallo_12m


def _scarica_batch_scuderia(tickers_list, period="8mo"):
    """Scarica in blocco tutti i titoli della Scuderia (+ SPY e ^VIX) con una singola chiamata batch veloce."""
    if yf is None or not tickers_list:
        return {}
    tks = list(dict.fromkeys([str(t).strip().upper() for t in tickers_list if str(t).strip()]))
    out = {}
    try:
        raw = yf.download(
            tickers=tks,
            period=period,
            interval="1d",
            group_by="ticker",
            auto_adjust=False,
            progress=False,
            threads=True,
        )
        if raw is None or raw.empty:
            return out
        if len(tks) == 1:
            df_c = _calcola_indicatori_cavallo(_ripara_close_nan_da_1m(raw, tks[0]))
            if df_c is not None:
                out[tks[0]] = df_c
        else:
            lvl0 = set(raw.columns.get_level_values(0)) if isinstance(raw.columns, pd.MultiIndex) else set()
            for tk in tks:
                if tk in lvl0:
                    df_c = _calcola_indicatori_cavallo(_ripara_close_nan_da_1m(raw[tk], tk))
                    if df_c is not None:
                        out[tk] = df_c
    except Exception:
        pass
    # Fallback singolo solo per eventuali ticker mancanti
    for tk in tks:
        if tk not in out:
            df_s = _scarica_ohlc_singolo(tk, period=period)
            if df_s is not None:
                out[tk] = df_s
    return out


def _valuta_spy_non_rosso(ohlc_map):
    """Restituisce (consentito: bool, spy_stato: str) verificando SPY e VIX."""
    try:
        df_spy = ohlc_map.get("SPY")
        df_vix = ohlc_map.get("^VIX")
        vix_val = float(df_vix["Close"].iloc[-1]) if (df_vix is not None and not df_vix.empty) else 18.0
        if df_spy is None or df_spy.empty or len(df_spy) < 20:
            return (vix_val <= 32.0), "GIALLO"
        c = float(df_spy["Close"].iloc[-1])
        s10 = float(df_spy["Close"].rolling(10).mean().iloc[-1])
        s20 = float(df_spy["Close"].rolling(20).mean().iloc[-1])
        if vix_val > 32.0 or (c < s10 and c < s20 and vix_val >= 25.0):
            return False, f"ROSSO (VIX {vix_val:.1f})"
        if c >= s10 and c >= s20 and vix_val < 22.0:
            return True, f"VERDE (VIX {vix_val:.1f})"
        return True, f"GIALLO (VIX {vix_val:.1f})"
    except Exception:
        return True, "GIALLO"


def _risolvi_termometro_watchlist_cp(ohlc_map, termometro_wl=None):
    """
    Recupera a 0 ms il Termometro Interno della Watchlist (% titoli > SMA 50 e media 10gg MA10):
    1) Usa termometro_wl se passato direttamente;
    2) Altrimenti legge lo snapshot fresco da staffetta_tracker.json (se disponibile su disco);
    3) Fallback finale a 0 ms sugli OHLC già presenti in memoria.
    """
    if isinstance(termometro_wl, dict) and termometro_wl.get("disponibile"):
        return dict(termometro_wl)
    try:
        base_dir = os.path.dirname(os.path.abspath(__file__))
        st_fp = os.path.join(base_dir, "staffetta_tracker.json")
        if os.path.exists(st_fp):
            with open(st_fp, "r", encoding="utf-8") as fp:
                trk_d = json.load(fp)
            tw_rad = ((trk_d or {}).get("radar_eod") or {}).get("termometro_watchlist")
            if isinstance(tw_rad, dict) and tw_rad.get("disponibile"):
                return dict(tw_rad)
    except Exception:
        pass
    try:
        import staffetta_tom_nash as _stn_cp
        if hasattr(_stn_cp, "calcola_termometro_interno_watchlist"):
            return _stn_cp.calcola_termometro_interno_watchlist(ohlc_map, soglia_gelo=SOGLIA_GELO_TERMOMETRO_CP)
    except Exception:
        pass
    return {
        "disponibile": False,
        "pct_oggi": 50.0,
        "pct_ma10": 50.0,
        "soglia_gelo": SOGLIA_GELO_TERMOMETRO_CP,
        "in_gelo": False,
        "zona": "neutro",
        "badge": "⚪ Termometro N/D",
    }


def esegui_giro_stalla_eod(stato_raw, data_rif_iso=None, forza=False, info_fn=None, opt_fn=None, ohlc_precaricati=None, solo_radar=False, termometro_wl=None):
    """
    Esegue un giro EOD completo della Stalla Cavalli Pazzi $ 6.000 (2 Slot Autoalimentati • Tetto $ 3.000/slot):
    1) Scarica in batch tutti i cavalli della Scuderia + posizioni aperte + SPY + ^VIX;
    2) Aggiorna Stop / Pareggio BE (tarato sulle commissioni A/R) / TP 50% (+2.0×DNA) / Trailing in chiusura (SMA20 o -1.1×DNA);
       applica 0% tasse finché lo Zainetto Minusvalenze ha capienza, poi 26% automatico;
    3) Se SPY non è ROSSO e ci sono slot liberi (< 2), calcola la taglia autoalimentata
       min(tetto_max_slot, cassa_libera - comm, equity_attuale / 2) e apre lo slot sul miglior cavallo (max 1 per tema);
    4) Aggiorna la Rampa di Lancio live e ritorna (nuovo_stato, eventi, modificato).
    Se solo_radar=True (lucchetto intraday 15:30–22:00 IT), aggiorna SOLO la Rampa live senza aprire/chiudere ordini.
    """
    stato = normalizza_stato_stalla(stato_raw)
    scuderia = dict(stato["scuderia"])
    aperte = dict(stato["posizioni_aperte"])
    oggi_iso = data_rif_iso or _now_italia().strftime("%Y-%m-%d")
    comm_ord = float(stato.get("commissione_ordine_usd") if stato.get("commissione_ordine_usd") is not None else COMMISSIONE_ORDINE_USD)
    tetto_slot = float(stato.get("tetto_max_slot_usd") if stato.get("tetto_max_slot_usd") is not None else TETTO_MAX_SLOT_USD)

    tks_tutti = sorted(set(list(scuderia.keys()) + list(aperte.keys()) + ["SPY", "^VIX"]))
    ohlc_map = dict(ohlc_precaricati) if isinstance(ohlc_precaricati, dict) else {}
    mancanti = [t for t in tks_tutti if t not in ohlc_map]
    if mancanti:
        # 8 mesi (~165 sedute) per avere sempre la finestra completa 120gg del DNA a bocce ferme
        ohlc_map.update(_scarica_batch_scuderia(mancanti, period="8mo"))

    spy_ok, spy_stato = _valuta_spy_non_rosso(ohlc_map)
    termo_info = _risolvi_termometro_watchlist_cp(ohlc_map, termometro_wl=termometro_wl)
    # Isteresi 30/35: entra in GELO sotto 30%, ne esce solo sopra 35% (stato persistito nel tracker)
    ma10_cp = float(termo_info.get("pct_ma10", 50.0))
    gelo_prec = bool(stato.get("gelo_attivo", False))
    if not termo_info.get("disponibile"):
        gelo_attivo = gelo_prec
    elif gelo_prec:
        gelo_attivo = bool(ma10_cp <= SOGLIA_GELO_USCITA_CP)
    else:
        gelo_attivo = bool(ma10_cp < SOGLIA_GELO_TERMOMETRO_CP)
    termo_info = dict(termo_info)
    termo_info["in_gelo"] = gelo_attivo
    termo_info["soglia_gelo"] = SOGLIA_GELO_TERMOMETRO_CP
    termo_info["soglia_uscita"] = SOGLIA_GELO_USCITA_CP
    if (not solo_radar) and bool(stato.get("gelo_attivo", False)) != gelo_attivo:
        stato["gelo_attivo"] = gelo_attivo
        modificato_gelo = True
    else:
        modificato_gelo = False
    eventi = []
    modificato = bool(modificato_gelo)

    # Ancora la data della seduta all'ultima candela realmente chiusa di SPY:
    # così cliccare 'Scansiona Stalla Ora' nel weekend, nei festivi USA o al mattino prima dell'apertura
    # aggiorna Rampa e Termometro in totale sicurezza senza MAI ri-processare gli ordini dell'ultima seduta!
    seduta_spy_iso = None
    try:
        df_spy_chk = ohlc_map.get("SPY")
        if df_spy_chk is not None and not df_spy_chk.empty:
            seduta_spy_iso = pd.Timestamp(df_spy_chk.index[-1]).strftime("%Y-%m-%d")
    except Exception:
        seduta_spy_iso = None
    if data_rif_iso:
        oggi_iso = str(data_rif_iso)[:10]
    elif seduta_spy_iso:
        oggi_iso = seduta_spy_iso

    # Se la seduta effettiva è già stata processata (o siamo in modalità solo_radar intraday), aggiorna SOLO Rampa e Termometro
    ult_eod_reg = str(stato.get("ultima_data_eod") or "")[:10]
    gia_eseguito_oggi = bool(solo_radar) or (bool(ult_eod_reg) and (ult_eod_reg >= oggi_iso) and (not forza))

    # 1) Gestione uscite / trailing sulle posizioni aperte
    for tk in list(aperte.keys()):
        p = dict(aperte[tk])
        df = ohlc_map.get(tk)
        if df is None or df.empty:
            continue
        last_r = df.iloc[-1]
        c = float(last_r["Close"])
        hi = float(last_r["High"])
        lo = float(last_r["Low"])
        sma10 = float(last_r["SMA10"]) if pd.notna(last_r["SMA10"]) else c
        sma20 = float(last_r["SMA20"]) if ("SMA20" in last_r and pd.notna(last_r["SMA20"])) else sma10
        p["prezzo_attuale"] = round(c, 2)
        p["sma10_attuale"] = round(sma10, 2)
        p["sma20_attuale"] = round(sma20, 2)
        if c > float(p.get("max_close") or 0.0):
            p["max_close"] = round(c, 4)

        if not gia_eseguito_oggi:
            chiusa = False
            exit_p = c
            motivo = ""
            entry_p = float(p["entry_price"])
            # Parametri DNA congelati all'ingresso (fallback retrocompatibile per posizioni precedenti)
            dna_s = float(p.get("dna_s") or 0.12)
            be_trig = float(p.get("be_trig_pct") or 0.20)
            tp50_trig = float(p.get("tp50_trig_pct") or 0.35)
            trail_pct = float(p.get("trail_pct") or 0.20)
            inv_init_p = float(p.get("investito_iniziale") or p.get("investito_eur") or TAGLIA_SLOT_USD)
            if p.get("be_price"):
                be_price = float(p["be_price"])
                be_pct_eff = float(p.get("be_pct_eff") or round(((be_price / entry_p) - 1.0) * 100.0, 2))
            else:
                be_price, be_pct_eff = _calcola_prezzo_pareggio_be(entry_p, inv_init_p, comm_ord)
                p["be_price"] = be_price
                p["be_pct_eff"] = be_pct_eff

            if not bool(p.get("half_done")):
                # Fase 1: Stop iniziale DNA (-S) o Pareggio BE tarato sulle commissioni reali A/R
                if lo <= float(p["stop_price"]):
                    exit_p = float(p["stop_price"])
                    motivo = f"Pareggio +{be_pct_eff:.2f}%" if p.get("be_done") else f"Stop DNA -{dna_s*100:.1f}%"
                    chiusa = True
                else:
                    if (not p.get("be_done")) and hi >= entry_p * (1.0 + be_trig):
                        p["be_done"] = True
                        p["stop_price"] = round(max(float(p["stop_price"]), be_price), 4)
                        eventi.append({
                            "tipo": "BE",
                            "ticker": tk,
                            "tema": p.get("tema", ""),
                            "prezzo": round(c, 2),
                            "stop": round(p["stop_price"], 2),
                            "motivo": f"Raggiunto +{be_trig*100:.1f}% (DNA) → Stop alzato a Pareggio (+{be_pct_eff:.2f}%, copre comm. A/R)",
                        })
                        modificato = True
                    if hi >= entry_p * (1.0 + tp50_trig):
                        # Fase 2 attivata: incassa 50% subito a +2.0×S (DNA)
                        tp_p = round(entry_p * (1.0 + tp50_trig), 4)
                        q_h = float(p["qty"]) * 0.5
                        inv_h = float(p["investito_eur"]) * 0.5
                        incasso_lordo = q_h * tp_p
                        gain_lordo = incasso_lordo - inv_h - comm_ord
                        stato["commissioni_tot"] = round(float(stato["commissioni_tot"]) + comm_ord, 2)
                        tasse = 0.0
                        if gain_lordo > 0:
                            usa_mv = min(float(stato["pool_minusvalenze"]), gain_lordo)
                            stato["pool_minusvalenze"] = round(float(stato["pool_minusvalenze"]) - usa_mv, 2)
                            tasse = round((gain_lordo - usa_mv) * ALIQUOTA_TASSE, 2)
                            stato["tasse_pagate_tot"] = round(float(stato["tasse_pagate_tot"]) + tasse, 2)
                        stato["cassa_eur"] = round(float(stato["cassa_eur"]) + incasso_lordo - comm_ord - tasse, 2)
                        p["qty"] = round(float(p["qty"]) - q_h, 6)
                        p["investito_eur"] = round(float(p["investito_eur"]) - inv_h, 2)
                        p["half_done"] = True
                        p["be_done"] = True
                        p["half_netto_eur"] = round(gain_lordo - tasse, 2)
                        p["stop_price"] = round(max(be_price, float(p["max_close"]) * (1.0 - trail_pct)), 4)
                        eventi.append({
                            "tipo": "TP50",
                            "ticker": tk,
                            "tema": p.get("tema", ""),
                            "prezzo": round(tp_p, 2),
                            "netto_eur": p["half_netto_eur"],
                            "motivo": f"Raggiunto +{tp50_trig*100:.1f}% (DNA) → Incassata metà posizione, 2ª metà libera in Trailing Chiusura",
                        })
                        modificato = True
            else:
                # Fase 2 (2ª metà): Trailing SOLO IN CHIUSURA (Close < SMA 20 oppure -1.1×S dal max Close)
                trail_c = round(max(be_price, float(p["max_close"]) * (1.0 - trail_pct)), 4)
                p["stop_price"] = trail_c
                if c < sma20 or c <= trail_c:
                    exit_p = c
                    motivo = "Trailing Chiusura (< SMA 20)" if c < sma20 else f"Trailing Chiusura (-{trail_pct*100:.1f}% DNA)"
                    chiusa = True

            if chiusa:
                incasso_lordo = float(p["qty"]) * exit_p
                gain_lordo = incasso_lordo - float(p["investito_eur"]) - comm_ord
                stato["commissioni_tot"] = round(float(stato["commissioni_tot"]) + comm_ord, 2)
                tasse = 0.0
                if gain_lordo > 0:
                    usa_mv = min(float(stato["pool_minusvalenze"]), gain_lordo)
                    stato["pool_minusvalenze"] = round(float(stato["pool_minusvalenze"]) - usa_mv, 2)
                    tasse = round((gain_lordo - usa_mv) * ALIQUOTA_TASSE, 2)
                    stato["tasse_pagate_tot"] = round(float(stato["tasse_pagate_tot"]) + tasse, 2)
                elif gain_lordo < 0:
                    stato["pool_minusvalenze"] = round(float(stato["pool_minusvalenze"]) + abs(gain_lordo), 2)
                stato["cassa_eur"] = round(float(stato["cassa_eur"]) + incasso_lordo - comm_ord - tasse, 2)
                comm_in_p = float(p.get("comm_ingresso") if p.get("comm_ingresso") is not None else comm_ord)
                pnl_tot_netto = round(float(p.get("half_netto_eur") or 0.0) + (gain_lordo - tasse) - comm_in_p, 2)
                stato["storico_chiusi"].insert(0, {
                    "ticker": tk,
                    "tema": p.get("tema", ""),
                    "data_ingresso": p.get("data_ingresso", ""),
                    "data_uscita": oggi_iso,
                    "entry_price": round(entry_p, 2),
                    "exit_price": round(exit_p, 2),
                    "motivo": motivo,
                    "pnl_netto_eur": pnl_tot_netto,
                    "half_tp": bool(p.get("half_done")),
                    **({"vision_ingresso": p["vision_ingresso"]} if isinstance(p.get("vision_ingresso"), dict) else {}),
                    **({"insider_ingresso": p["insider_ingresso"]} if isinstance(p.get("insider_ingresso"), dict) else {}),
                })
                eventi.append({
                    "tipo": "SELL",
                    "ticker": tk,
                    "tema": p.get("tema", ""),
                    "prezzo": round(exit_p, 2),
                    "netto_eur": pnl_tot_netto,
                    "motivo": motivo,
                })
                del aperte[tk]
                modificato = True
                continue

        aperte[tk] = p

    # 2) Scansione Rampa di Lancio su tutta la Scuderia + eventuali nuovi ingressi EOD
    rampa = []
    candidati_buy = []
    # 10 Cluster Operativi 2027 (C2_10CLUSTER_PRIORITA_RS): semaforo EMA20 >= 40%, max 1/Cluster, priorità RS20
    stato_clusters_cp = _c10_cp.calcola_semaforo_10_cluster(ohlc_map) if _c10_cp is not None else {}
    cluster_attivi = {
        _c10_cp.risolvi_cluster_10(tk_ap)
        for tk_ap in aperte.keys()
        if _c10_cp is not None and _c10_cp.risolvi_cluster_10(tk_ap)
    }
    temi_attivi = {str(v.get("tema") or "") for v in aperte.values()}
    # Conta quante corse ha già chiuso ogni cavallo nell'anno solare corrente (regola max 2/anno)
    anno_corr = str(oggi_iso)[:4]
    corse_anno_map = {}
    for ch in stato.get("storico_chiusi") or []:
        if str(ch.get("data_uscita") or ch.get("data_ingresso") or "").startswith(anno_corr):
            tk_ch = str(ch.get("ticker") or "").upper()
            if tk_ch:
                corse_anno_map[tk_ch] = corse_anno_map.get(tk_ch, 0) + 1

    for tk, tema in sorted(scuderia.items()):
        df = ohlc_map.get(tk)
        if df is None or df.empty:
            continue
        r = df.iloc[-1]
        c = float(r["Close"])
        sma10 = float(r["SMA10"]) if pd.notna(r["SMA10"]) else c
        dist_sma10 = round(((c / sma10) - 1.0) * 100.0, 1) if sma10 > 0 else 0.0
        chg = round(float(r["CHG_PCT"]), 2) if pd.notna(r["CHG_PCT"]) else 0.0
        vol_r = round(float(r["VOL_RATIO"]), 2) if pd.notna(r["VOL_RATIO"]) else 0.0
        rsi = round(float(r["RSI14"]), 1) if pd.notna(r["RSI14"]) else 50.0
        rsi_3g = round(float(r["RSI_3G_FA"]), 1) if pd.notna(r["RSI_3G_FA"]) else 50.0
        s_dna_r, be_r, tp50_r, trail_r = _estrai_dna_riga(r)
        entry_dna_r = round(s_dna_r * DNA_MOLT_ENTRY * 100.0, 1)
        trig = _verifica_trigger_riga(r)
        pausa_anno = corse_anno_map.get(tk, 0) >= MAX_CORSE_ANNO_CAVALLO

        short_p = None
        opt_st = "N/D"
        opt_rat = None
        dtc_v = None
        # Scarica Short/Opzioni solo per chi è in posizione o vicino/sopra il trigger (zero spreco Yahoo!)
        if trig or (tk in aperte) or (c > sma10 and vol_r >= 1.4 and chg >= 3.0):
            short_p, opt_rat, opt_st, _inf_dtc = _scarica_short_e_opzioni_light(tk, info_fn=info_fn, opt_fn=opt_fn, return_info=True)
            try:
                _sr = (_inf_dtc or {}).get("shortRatio")
                dtc_v = round(float(_sr), 1) if _sr is not None else None
            except Exception:
                dtc_v = None
        dtc_lbl = f"⏳ {dtc_v:.1f}gg" if (dtc_v is not None and dtc_v >= SOGLIA_DTC_BADGE) else "—"

        score_c = calcola_punteggio_cavallo(vol_r, chg, short_pct=short_p, opt_stato=opt_st)

        if tk in aperte:
            stato_lbl = "🐎 IN CORSA"
        elif pausa_anno:
            stato_lbl = f"⏸️ Pausa ({corse_anno_map.get(tk, 0)}/{MAX_CORSE_ANNO_CAVALLO} anno)"
        elif trig and (tema in temi_attivi):
            stato_lbl = "🔒 Tema Occupato"
        cl_tk = _c10_cp.risolvi_cluster_10(tk) if _c10_cp is not None else None
        cl_info = stato_clusters_cp.get(cl_tk) if cl_tk else None
        pausa_cluster = bool(cl_info and int(cl_info.get("n_titoli") or 0) >= 2 and not bool(cl_info.get("attivo", True)))
        rs20_cluster = float(cl_info.get("rs20") or 0.0) if cl_info else 0.0
        cluster_occupato = bool(cl_tk and cl_tk in cluster_attivi)

        if trig and pausa_cluster:
            stato_lbl = "⏸️ Pausa Cluster"
        elif trig and gelo_attivo:
            stato_lbl = "🧊 Pausa Gelo"
        elif trig:
            stato_lbl = "🟢 SUPER-SPARK!"
        elif c > sma10 and chg >= 3.0 and vol_r >= 1.3 and 40.0 <= rsi <= 75.0:
            stato_lbl = "🟡 Si scalda"
        elif c > sma10:
            stato_lbl = "⚪ Sopra SMA10"
        else:
            stato_lbl = "💤 Riposo"

        rampa.append({
            "Ticker": tk,
            "Tema": tema,
            "Prezzo $": round(c, 2),
            "Oggi %": chg,
            "Trigger DNA": f"+{entry_dna_r:.1f}%",
            "vs SMA10 %": dist_sma10,
            "Vol 10gg": vol_r,
            "RSI": rsi,
            "DNA Stop": f"-{s_dna_r*100:.1f}%",
            "Short %": short_p,
            "DTC": dtc_lbl,
            "Opzioni": f"🟢 {opt_rat:.1f}×" if (opt_st == "RIALZISTA" and opt_rat) else (f"🔴 {opt_rat:.1f}×" if (opt_st == "DIFESA" and opt_rat) else "—"),
            "Score": score_c,
            "Stato": stato_lbl,
            "_trig": bool(trig and not pausa_anno),
        })

        if trig and (not pausa_anno) and (not pausa_cluster) and (tk not in aperte) and (tema not in temi_attivi) and (not cluster_occupato):
            candidati_buy.append((rs20_cluster, score_c, tk, tema, cl_tk, c, chg, vol_r, rsi, short_p, opt_st, s_dna_r, be_r, tp50_r, trail_r))

    # 3) Apertura nuovi slot virtuali autoalimentati (SPY non ROSSO, Termometro NON in Gelo <30%, slot < MAX_SLOT_STALLA)
    if (not gia_eseguito_oggi) and spy_ok and (not gelo_attivo) and candidati_buy:
        candidati_buy.sort(reverse=True)
        for rs20_cluster, score_c, tk, tema, cl_tk, entry_p, chg, vol_r, rsi, short_p, opt_st, s_dna_r, be_r, tp50_r, trail_r in candidati_buy:
            if len(aperte) >= MAX_SLOT_STALLA:
                break
            if tema in temi_attivi or (cl_tk and cl_tk in cluster_attivi):
                continue
            # Auto-alimentazione 100% con tetto prudenziale: taglia = min(tetto_slot, cassa - comm, equity / 2)
            val_ap_now = sum(float(v.get("qty") or 0.0) * float(v.get("prezzo_attuale") or v.get("entry_price") or 0.0) for v in aperte.values())
            equity_now = float(stato["cassa_eur"]) + val_ap_now
            target_slot = min(tetto_slot, equity_now / float(MAX_SLOT_STALLA))
            taglia = round(min(float(stato["cassa_eur"]) - comm_ord, target_slot), 2)
            if taglia < 800.0:
                break
            stato["cassa_eur"] = round(float(stato["cassa_eur"]) - taglia - comm_ord, 2)
            stato["commissioni_tot"] = round(float(stato["commissioni_tot"]) + comm_ord, 2)
            stop_init = round(entry_p * (1.0 - s_dna_r), 4)
            be_price_init, be_pct_init = _calcola_prezzo_pareggio_be(entry_p, taglia, comm_ord)
            # Contesto informativo SOLO su ingresso BUY reale (0 ms e 0 chiamate gli altri giorni)
            calore_tema_10g = _calcola_calore_tema_10g(tema, scuderia, ohlc_map)
            news_ctx = _scarica_news_contesto_buy(tk, tema)
            aperte[tk] = {
                "ticker": tk,
                "tema": tema,
                "data_ingresso": oggi_iso,
                "entry_price": round(entry_p, 4),
                "prezzo_attuale": round(entry_p, 2),
                "max_close": round(entry_p, 4),
                "stop_price": stop_init,
                "be_price": be_price_init,
                "be_pct_eff": be_pct_init,
                "comm_ingresso": comm_ord,
                "dna_s": s_dna_r,
                "be_trig_pct": be_r,
                "tp50_trig_pct": tp50_r,
                "trail_pct": trail_r,
                "be_done": False,
                "half_done": False,
                "half_netto_eur": 0.0,
                "qty": round(taglia / entry_p, 6),
                "investito_eur": taglia,
                "investito_iniziale": taglia,
                "score": score_c,
                "short_pct": short_p,
                "opt_stato": opt_st,
                "calore_tema_10g": calore_tema_10g,
                "news_titolo": news_ctx.get("news_titolo"),
                "news_tema": news_ctx.get("news_tema"),
            }
            temi_attivi.add(tema)
            if cl_tk:
                cluster_attivi.add(cl_tk)
            eventi.append({
                "tipo": "BUY",
                "ticker": tk,
                "tema": tema,
                "prezzo": round(entry_p, 2),
                "stop": round(stop_init, 2),
                "dna_s_pct": round(s_dna_r * 100.0, 1),
                "taglia": taglia,
                "chg_pct": chg,
                "vol_ratio": vol_r,
                "rsi": rsi,
                "short_pct": short_p,
                "opt_stato": opt_st,
                "score": score_c,
                "calore_tema_10g": calore_tema_10g,
                "news_titolo": news_ctx.get("news_titolo"),
                "news_tema": news_ctx.get("news_tema"),
                "giorni_utili": _giorni_utili_cp(tk, info_fn),
            })
            modificato = True

    rampa.sort(key=lambda x: (x["_trig"], x["Stato"] == "🐎 IN CORSA", x["Score"], x["Oggi %"]), reverse=True)
    for r_i in rampa:
        r_i.pop("_trig", None)

    stato["posizioni_aperte"] = aperte
    if not gia_eseguito_oggi:
        stato["ultima_data_eod"] = oggi_iso
        modificato = True
    now_str = _now_italia().strftime("%d/%m/%Y %H:%M")
    stato["aggiornato_il"] = now_str
    stato["radar_eod"] = {
        "spy_stato": spy_stato,
        "termometro_watchlist": termo_info,
        "rampa_lancio": rampa,
        "aggiornato_il": now_str,
    }
    return stato, eventi, modificato


def calcola_valore_totale_stalla(stato):
    """Calcola (valore_totale, valore_aperte, gain_netto_eur, gain_netto_pct, win_rate_pct)."""
    st_n = normalizza_stato_stalla(stato)
    val_ap = 0.0
    for p in st_n["posizioni_aperte"].values():
        pr = float(p.get("prezzo_attuale") or p.get("entry_price") or 0.0)
        val_ap += float(p.get("qty") or 0.0) * pr
    val_ap = round(val_ap, 2)
    val_tot = round(float(st_n["cassa_eur"]) + val_ap, 2)
    cap_in = float(st_n.get("capitale_iniziale") or CAPITALE_INIZIALE_STALLA)
    gain_e = round(val_tot - cap_in, 2)
    gain_p = round((gain_e / cap_in) * 100.0, 2) if cap_in > 0 else 0.0
    chiusi = st_n["storico_chiusi"]
    n_c = len(chiusi)
    n_w = sum(1 for x in chiusi if float(x.get("pnl_netto_eur") or 0.0) > 0)
    wr = round((n_w / n_c) * 100.0, 0) if n_c > 0 else 0.0
    return val_tot, val_ap, gain_e, gain_p, wr


# ==============================================================================
# INTERFACCIA STREAMLIT STILE PALESTRA BLU-NOTTE ("🐎 CAVALLI PAZZI € 1.500")
# ==============================================================================

def _costruisci_tabella_cavalli_con_totale(trades):
    """Costruisce DataFrame delle corse con riga finale '🏁 TOTALE GAIN' sotto Netto $."""
    righe = []
    tot_netto = 0.0
    _demo_t = _is_demo_cp()
    for t in (trades or []):
        net_val = float(t.get("Netto $", t.get("Netto €", 0.0)) or 0.0)
        tot_netto += net_val
        p_in = t.get("Prezzo In $")
        p_out = t.get("Prezzo Out $")
        es_raw = str(t.get("Esito", ""))
        if _demo_t:
            if "Stop" in es_raw:
                es_raw = "🛑 Stop Protettivo"
            elif "Pareggio" in es_raw:
                es_raw = "🛡️ Pareggio"
            elif "TP" in es_raw or "SMA" in es_raw or "Trail" in es_raw:
                es_raw = "✅ Chiusura Gain"
        righe.append({
            "Entrata": str(t.get("Entrata", "")),
            "Prezzo In $": f"{float(p_in):.2f}" if p_in is not None else "",
            "Uscita": str(t.get("Uscita", "")),
            "Prezzo Out $": f"{float(p_out):.2f}" if p_out is not None else "",
            "Esito": es_raw,
            "Netto $": f"$ {net_val:+,.2f}",
        })
    if righe:
        righe.append({
            "Entrata": "🏁 TOTALE GAIN",
            "Prezzo In $": "",
            "Uscita": f"{len(trades)} corse",
            "Prezzo Out $": "",
            "Esito": "✅ Gain Netto" if tot_netto >= 0 else "🔻 Perdita Netta",
            "Netto $": f"$ {tot_netto:+,.2f}",
        })
    return pd.DataFrame(righe)


def _is_demo_cp():
    """Ritorna True se è attiva la Modalità Demo / Ospite in Streamlit (nasconde formule e regole segrete)."""
    try:
        import streamlit as _st_d
        return bool(_st_d.session_state.get("demo_mode", False))
    except Exception:
        return False


def _genera_grafico_simulazione_12m(res_chk, height=490):
    """
    Crea un grafico Plotly interattivo isolato (allineato allo stile e allo zoom di MATRIX):
    Prezzo Close + SMA 10 + SMA 20 + marker BUY / TP50 / Uscite, pan fluido, selettori 1M/3M/6M/1A/Tutto.
    In Modalità Demo maschera le formule in titolo, legenda e tooltip.
    """
    try:
        import plotly.graph_objects as go
    except Exception:
        return None
    _demo_g = _is_demo_cp()
    sg = res_chk.get("serie_grafico") or {}
    dates = sg.get("date") or []
    closes = sg.get("close") or []
    sma10 = sg.get("sma10") or []
    sma20 = sg.get("sma20") or []
    if not dates or not closes:
        return None

    fig = go.Figure()
    fig.add_trace(
        go.Scatter(
            x=dates,
            y=closes,
            mode="lines",
            name=f"{res_chk['ticker']} Close ($)",
            line=dict(color="#38BDF8", width=2.2),
            hovertemplate="<b>%{x}</b><br>Close: $%{y:.2f}<extra></extra>",
        )
    )
    fig.add_trace(
        go.Scatter(
            x=dates,
            y=sma10,
            mode="lines",
            name=("Media Veloce" if _demo_g else "SMA 10 (Ingresso)"),
            line=dict(color="#F59E0B", width=1.2, dash="dot"),
            hovertemplate=("Media Veloce: $%{y:.2f}<extra></extra>" if _demo_g else "SMA 10: $%{y:.2f}<extra></extra>"),
        )
    )
    if sma20:
        fig.add_trace(
            go.Scatter(
                x=dates,
                y=sma20,
                mode="lines",
                name=("Media Trend" if _demo_g else "SMA 20 (Trailing 2ª metà)"),
                line=dict(color="#A78BFA", width=1.5, dash="dash"),
                hovertemplate=("Media Trend: $%{y:.2f}<extra></extra>" if _demo_g else "SMA 20: $%{y:.2f}<extra></extra>"),
            )
        )

    evs = res_chk.get("eventi_grafico") or []
    if _demo_g:
        gruppi = [
            ("BUY", "🟢 Ingresso", "triangle-up", "#22C55E", "#052E16", 13),
            ("TP50", "💎 Incasso Parziale", "diamond", "#FACC15", "#422006", 11),
            ("BE", "🛡️ Pareggio", "triangle-down", "#38BDF8", "#082F49", 12),
            ("SELL_WIN", "✅ Chiusura Gain", "triangle-down", "#4ADE80", "#052E16", 13),
            ("SELL_LOSS", "🛑 Stop Protettivo", "triangle-down", "#EF4444", "#450A0A", 13),
        ]
    else:
        gruppi = [
            ("BUY", "🟢 Entrata Virtuale (BUY)", "triangle-up", "#22C55E", "#052E16", 13),
            ("TP50", "💎 Incasso 50% (TP DNA)", "diamond", "#FACC15", "#422006", 11),
            ("BE", "🛡️ Uscita Pareggio (+1%)", "triangle-down", "#38BDF8", "#082F49", 12),
            ("SELL_WIN", "✅ Uscita Gain (Trailing)", "triangle-down", "#4ADE80", "#052E16", 13),
            ("SELL_LOSS", "🛑 Stop Loss (DNA)", "triangle-down", "#EF4444", "#450A0A", 13),
        ]
    for tp_code, nome_tr, sym, col_fill, col_line, sz in gruppi:
        sub_e = [e for e in evs if e.get("tipo") == tp_code]
        if not sub_e:
            continue
        fig.add_trace(
            go.Scatter(
                x=[e["data"] for e in sub_e],
                y=[e["prezzo"] for e in sub_e],
                mode="markers",
                name=nome_tr,
                text=[(f"{nome_tr} @ ${e['prezzo']:.2f}" if _demo_g else e["testo"]) for e in sub_e],
                marker=dict(symbol=sym, size=sz, color=col_fill, line=dict(color=col_line, width=1.5)),
                hovertemplate="<b>%{text}</b><br>Data: %{x}<extra></extra>",
            )
        )

    cap_in = float(res_chk.get("capitale_iniziale_sim") or TAGLIA_SLOT_USD)
    cap_f = float(res_chk.get("capitale_finale_sim") or (cap_in + float(res_chk.get("pnl_12m_eur") or 0.0)))
    pnl_f = float(res_chk.get("pnl_12m_eur") or 0.0)
    pct_f = float(res_chk.get("rendimento_sim_pct") or 0.0)
    mesi_s = int(res_chk.get("mesi_sim") or 24)
    dna_d = res_chk.get("dna") or {}
    dna_tit = "" if _demo_g else (f" • 🧬 DNA -{dna_d['s_pct']:.1f}%" if dna_d.get("s_pct") else "")
    fig.update_layout(
        title=dict(
            text=f"🧪 Simulazione {mesi_s} Mesi — {res_chk['ticker']}{dna_tit} ($ {cap_in:,.0f} → $ {cap_f:,.2f} | {pnl_f:+.2f}$ / {pct_f:+.1f}%)",
            font=dict(size=13, color="#F8FAFC"),
            y=0.97,
        ),
        height=int(height or 490),
        template="plotly_dark",
        paper_bgcolor="#131722",
        plot_bgcolor="#0B0E11",
        dragmode="pan",
        hovermode="x unified",
        margin=dict(l=14, r=14, t=72, b=95),
        legend=dict(orientation="h", yanchor="top", y=-0.15, xanchor="center", x=0.5, font=dict(size=11)),
    )
    fig.update_xaxes(
        gridcolor="#1E222D",
        zerolinecolor="#2A2E39",
        rangebreaks=[dict(bounds=["sat", "mon"])],
        fixedrange=False,
        rangeselector=dict(
            bgcolor="#1E293B",
            activecolor="#2962FF",
            font=dict(color="#F8FAFC", size=10),
            x=0.0,
            y=1.015,
            xanchor="left",
            yanchor="bottom",
            buttons=[
                dict(count=1, label="1M", step="month", stepmode="backward"),
                dict(count=3, label="3M", step="month", stepmode="backward"),
                dict(count=6, label="6M", step="month", stepmode="backward"),
                dict(count=1, label="1A", step="year", stepmode="backward"),
                dict(step="all", label="Tutto"),
            ],
        ),
    )
    fig.update_yaxes(gridcolor="#1E222D", zerolinecolor="#2A2E39", side="right", fixedrange=False, title="Prezzo ($)")
    return fig


def render_pagina_cavalli_pazzi(
    st,
    carica_fn,
    salva_fn,
    pull_github_fn=None,
    info_fn=None,
    opt_fn=None,
    palestra_tickers=None,
):
    """Renderizza la pagina completa della Stalla Virtuale 🐎 Cavalli Pazzi € 1.500."""
    # CSS coerente con la Palestra € 1.000 e la Terza Casa V7.0
    st.markdown(
        """<style>
        .cp-kpi { background:#131722; border:1px solid #334155; border-radius:12px; padding:0.95rem 1.15rem; margin-bottom:0.65rem; }
        .cp-lbl { font-size:0.78rem; font-weight:700; color:#CBD5E1; text-transform:uppercase; letter-spacing:0.03em; }
        .cp-val { font-family:'JetBrains Mono', monospace; font-size:1.65rem; font-weight:800; color:#F8FAFC; margin-top:4px; }
        .cp-sub { font-size:0.80rem; color:#94A3B8; margin-top:3px; }
        div[data-testid="stExpander"] {
            background-color: #131722 !important;
            border: 1px solid #334155 !important;
            border-left: 4px solid #F59E0B !important;
            border-radius: 10px !important;
            margin-bottom: 0.55rem !important;
        }
        div[data-testid="stExpander"] summary,
        div[data-testid="stExpander"] summary p {
            color: #F8FAFC !important;
            font-weight: 700 !important;
        }
        </style>""",
        unsafe_allow_html=True,
    )

    # Carica stato persistente (da disco / GitHub)
    if "cavalli_pazzi_stato" not in st.session_state or not isinstance(st.session_state["cavalli_pazzi_stato"], dict):
        raw_s = carica_fn(CAVALLI_TRACKER_FILE, default=stato_iniziale_stalla())
        st.session_state["cavalli_pazzi_stato"] = normalizza_stato_stalla(raw_s)
    stato = normalizza_stato_stalla(st.session_state["cavalli_pazzi_stato"])

    # Barra comandi superiore stile Palestra
    b1, b2, b3, b4, b5 = st.columns([1.0, 1.1, 1.1, 1.1, 1.2])
    with b1:
        if st.button("🏠 Home", use_container_width=True, key="btn_cp_home"):
            st.session_state["vista_attiva"] = "home"
            st.rerun()
    with b2:
        if st.button("🔬 Terminale", use_container_width=True, key="btn_cp_term"):
            st.session_state["vista_attiva"] = "terminale"
            st.rerun()
    with b3:
        if st.button("🧪 Palestra $ 3.000", use_container_width=True, key="btn_cp_pal"):
            st.session_state["vista_attiva"] = "palestra_staffetta"
            st.rerun()
    with b4:
        if st.button("🔄 Aggiorna (0,3s)", use_container_width=True, key="btn_cp_pull"):
            if callable(pull_github_fn):
                pulled = pull_github_fn(CAVALLI_TRACKER_FILE)
                if isinstance(pulled, dict):
                    st.session_state["cavalli_pazzi_stato"] = normalizza_stato_stalla(pulled)
                    st.toast("🔄 Stato Cavalli Pazzi aggiornato da GitHub!", icon="🐎")
                    st.rerun()
            raw_f = carica_fn(CAVALLI_TRACKER_FILE, default=stato_iniziale_stalla())
            st.session_state["cavalli_pazzi_stato"] = normalizza_stato_stalla(raw_f)
            st.rerun()
    with b5:
        _usa_aperta = _mercato_usa_intraday_aperto()
        _demo_cp_top = _is_demo_cp()
        _lbl_scan_cp = "🔒 Aggiorna Rampa Live" if _usa_aperta else "⚡ Scansiona Stalla Ora"
        _hlp_scan_cp = (
            "Wall Street è aperta (15:30–22:00 IT): lucchetto intraday attivo, aggiorna solo la Rampa in sola lettura senza aprire/chiudere ordini."
            if _usa_aperta
            else (
                "Aggiorna la scansione della Scuderia con il motore proprietario MATRIX PRO."
                if _demo_cp_top
                else "Scansiona tutti i cavalli della Scuderia a candela chiusa (V5 Super-Spark + DNA) e salva su GitHub."
            )
        )
        if st.button(_lbl_scan_cp, type="primary", use_container_width=True, key="btn_cp_run_now", help=_hlp_scan_cp):
            _spn_cp_scan = (
                "Scansiono la Scuderia MATRIX PRO..."
                if _demo_cp_top
                else "Scansiono la Scuderia Cavalli Pazzi (V5 Super-Spark)..."
            )
            with st.spinner(_spn_cp_scan):
                nuovo_s, evs, _ = esegui_giro_stalla_eod(
                    stato,
                    forza=False,
                    info_fn=info_fn,
                    opt_fn=opt_fn,
                    solo_radar=_usa_aperta,
                )
                st.session_state["cavalli_pazzi_stato"] = nuovo_s
                if not _usa_aperta:
                    salva_fn(CAVALLI_TRACKER_FILE, nuovo_s)
            if _usa_aperta:
                st.toast("🔒 Borsa USA aperta (15:30–22:00): aggiornata solo la Rampa live (nessun ordine su candela aperta)!", icon="🛡️")
            elif evs:
                st.toast(f"🐎 {len(evs)} nuovi eventi registrati nella Stalla!", icon="🔥")
            else:
                st.toast("🐎 Rampa di Lancio aggiornata!", icon="✅")
            st.rerun()

    # Intestazione Stalla
    _demo_cp = _is_demo_cp()
    agg_s = stato.get("aggiornato_il") or "Mai"
    spy_s = (stato.get("radar_eod") or {}).get("spy_stato") or "N/D"
    _termo_cp = (stato.get("radar_eod") or {}).get("termometro_watchlist")
    if not isinstance(_termo_cp, dict) or not _termo_cp.get("disponibile"):
        _termo_cp = _risolvi_termometro_watchlist_cp({})
    _termo_lbl_cp = (
        ("🧊 Regime Difensivo" if _termo_cp.get("in_gelo") else ("🟡 Selettivo" if _termo_cp.get("zona") == "selettivo" else "🟢 Favorevole"))
        if _demo_cp
        else (
            f"🧊 CAVALLI IN PAUSA — Media 10gg {float(_termo_cp.get('pct_ma10', 0) or 0):.0f}% (riparte sopra {SOGLIA_GELO_USCITA_CP:.0f}% • oggi {float(_termo_cp.get('pct_oggi', 0) or 0):.0f}%)"
            if _termo_cp.get("in_gelo")
            else f"🟢 CAVALLI OPERATIVI — Media 10gg {float(_termo_cp.get('pct_ma10', 0) or 0):.0f}% (pausa sotto {SOGLIA_GELO_TERMOMETRO_CP:.0f}% • oggi {float(_termo_cp.get('pct_oggi', 0) or 0):.0f}%)"
        )
    )
    comm_attiva = float(stato.get("commissione_ordine_usd") if stato.get("commissione_ordine_usd") is not None else COMMISSIONE_ORDINE_USD)
    tetto_attivo = float(stato.get("tetto_max_slot_usd") if stato.get("tetto_max_slot_usd") is not None else TETTO_MAX_SLOT_USD)
    zainetto_attivo = float(stato.get("pool_minusvalenze") or 0.0)
    prossima_taglia, _, cassaforte_usd = _calcola_prossima_taglia_slot(stato)
    fisc_lbl = f"0% tasse (Zainetto Minus $ {zainetto_attivo:,.0f})" if zainetto_attivo > 0 else "Tasse 26% attive"
    _cp_tit_h = "🐎 Stalla Virtuale — Cavalli Pazzi $ 6.000" if _demo_cp else "🐎 Stalla Virtuale — Cavalli Pazzi $ 6.000 (2 Slot Autoalimentati • Fineco USD) • 🎯 Benchmark 22–26: WR 54,8% • PF 1,70 • ~23 op/anno"
    _cp_sub_h = (
        f"🔒 Motore Proprietario MATRIX PRO — Regole e parametri operativi riservati &nbsp;|&nbsp; SPY: <b>{spy_s}</b> &nbsp;|&nbsp; 🌡️ <b>{_termo_lbl_cp}</b> &nbsp;|&nbsp; 🕒 <b>{agg_s}</b>"
        if _demo_cp
        else (
            f"Regola <b>V5 Super-Spark + 🧬 DNA Totale (120gg)</b> (2 Slot Autoalimentati • tetto max <b>$ {tetto_attivo:,.0f}/slot</b> • Fineco <b>$ {comm_attiva:.2f}</b> • <b>{fisc_lbl}</b> • max 1/tema • max 2 corse/anno) "
            f"&nbsp;|&nbsp; SPY: <b>{spy_s}</b> &nbsp;|&nbsp; 🌡️ Watchlist: <b>{_termo_lbl_cp}</b> &nbsp;|&nbsp; 🕒 <b>{agg_s}</b>"
        )
    )
    st.markdown(
        f"<div style='background:#131722; border:1px solid #334155; border-left:5px solid #F59E0B; "
        f"border-radius:12px; padding:1.0rem 1.25rem; margin:0.55rem 0 0.85rem 0;'>"
        f"<div style='font-size:1.30rem; font-weight:800; color:#F8FAFC;'>{_cp_tit_h}</div>"
        f"<div style='font-size:0.84rem; color:#CBD5E1; margin-top:4px;'>{_cp_sub_h}</div></div>",
        unsafe_allow_html=True,
    )
    if _termo_cp.get("in_gelo"):
        _ma10_cp = float(_termo_cp.get('pct_ma10', 0) or 0)
        _oggi_cp = float(_termo_cp.get('pct_oggi', 0) or 0)
        _s_in = float(SOGLIA_GELO_TERMOMETRO_CP)
        _s_out = float(SOGLIA_GELO_USCITA_CP)
        _msg_gelo_cp = (
            "🧊 <b>Scudo Macro Interno Attivo:</b> nuovi ingressi momentum temporaneamente sospesi per protezione capitale; gestione normale sulle posizioni già aperte."
            if _demo_cp
            else (
                f"🧊 <b>CAVALLI IN PAUSA — Media 10gg: {_ma10_cp:.0f}%</b> (riparte sopra {_s_out:.0f}% • oggi {_oggi_cp:.0f}%). "
                f"Niente nuovi ingressi finché la media non supera {_s_out:.0f}%; stop e target restano attivi sui cavalli già in corsa."
            )
        )
        st.markdown(
            f"<div style='background:#0F2436; border:1px solid #38BDF8; border-left:5px solid #38BDF8; "
            f"border-radius:10px; padding:0.65rem 1.0rem; margin:0 0 0.75rem 0; color:#E0F2FE; font-size:0.86rem;'>{_msg_gelo_cp}</div>",
            unsafe_allow_html=True,
        )

    # Banner promemoria leggero Revisione Semestrale (solo 1–15 Gen / 1–15 Lug, 0 ms, 0 chiamate API)
    _mostra_rev, _cod_sem, _lbl_sem = _verifica_finestra_revisione_semestrale(stato)
    if _mostra_rev:
        br1, br2 = st.columns([3.8, 1.1])
        with br1:
            st.markdown(
                f"<div style='background:#422006; border:1px solid #F59E0B; border-left:5px solid #F59E0B; "
                f"border-radius:10px; padding:0.70rem 1.0rem; margin:0 0 0.70rem 0;'>"
                f"<div style='font-size:0.95rem; font-weight:800; color:#FDE68A;'>📅 Promemoria Revisione Semestrale Scuderia — {_lbl_sem}</div>"
                f"<div style='font-size:0.82rem; color:#FEF3C7; margin-top:3px;'>"
                f"Regola Fondi Quantitativi: finestra mobile <b>24M</b> (<b>≥ 2 corse</b>) • <b>Max 2–3 cambi a parità di tema</b> • "
                f"<b>Sostituto Necessario 🟢 VERDE ≥ +$150</b> • <b>Mai con trade aperto</b>.</div></div>",
                unsafe_allow_html=True,
            )
        with br2:
            st.markdown("<div style='height:8px;'></div>", unsafe_allow_html=True)
            if st.button("✅ Revisione completata", type="primary", use_container_width=True, key=f"btn_cp_rev_done_{_cod_sem}"):
                stato["ultima_revisione_semestre"] = _cod_sem
                stato["aggiornato_il"] = _now_italia().strftime("%d/%m/%Y %H:%M")
                st.session_state["cavalli_pazzi_stato"] = stato
                salva_fn(CAVALLI_TRACKER_FILE, stato)
                st.toast(f"✅ Revisione {_cod_sem} completata: ci rivediamo il prossimo semestre!", icon="📅")
                st.rerun()

    # 4 KPI card grandi
    val_tot, val_ap, gain_e, gain_p, wr = calcola_valore_totale_stalla(stato)
    col_g = "#4ADE80" if gain_e >= 0 else "#F87171"
    n_ap = len(stato["posizioni_aperte"])
    n_ch = len(stato["storico_chiusi"])
    cassa_extra_txt = f" • 🏦 Cassaforte: $ {cassaforte_usd:,.0f}" if cassaforte_usd > 0 else f" • Prossimo slot: $ {prossima_taglia:,.0f}"
    k1, k2, k3, k4 = st.columns(4)
    with k1:
        st.markdown(
            f"<div class='cp-kpi' style='border-top:4px solid #F59E0B;'>"
            f"<div class='cp-lbl'>🐎 Valore Totale Stalla</div>"
            f"<div class='cp-val'>$ {val_tot:,.2f}</div>"
            f"<div class='cp-sub'>Partenza: $ {stato['capitale_iniziale']:,.2f}{cassa_extra_txt}</div></div>",
            unsafe_allow_html=True,
        )
    with k2:
        _sub_k2_cp = f"Investiti: $ {val_ap:,.2f}" if _demo_cp else f"Investiti: $ {val_ap:,.2f} • Comm. $ {comm_attiva:.2f}"
        st.markdown(
            f"<div class='cp-kpi' style='border-top:4px solid #38BDF8;'>"
            f"<div class='cp-lbl'>💵 Cassa Libera USD</div>"
            f"<div class='cp-val' style='color:#38BDF8;'>$ {stato['cassa_eur']:,.2f}</div>"
            f"<div class='cp-sub'>{_sub_k2_cp}</div></div>",
            unsafe_allow_html=True,
        )
    with k3:
        _sub_k3_cp = f"{len(stato['scuderia'])} titoli monitorati" if _demo_cp else f"{len(stato['scuderia'])} cavalli • Tetto $ {tetto_attivo:,.0f}/slot"
        st.markdown(
            f"<div class='cp-kpi' style='border-top:4px solid #A78BFA;'>"
            f"<div class='cp-lbl'>🔥 Slot Occupati (Max {MAX_SLOT_STALLA})</div>"
            f"<div class='cp-val'>{n_ap} / {MAX_SLOT_STALLA}</div>"
            f"<div class='cp-sub'>{_sub_k3_cp}</div></div>",
            unsafe_allow_html=True,
        )
    with k4:
        _lbl_k4_cp = "💵 Gain Netto &amp; Win Rate" if _demo_cp else "💵 Gain Netto &amp; Zainetto Minus"
        _sub_k4_cp = (
            f"{n_ch} operazioni chiuse (WR {wr:.0f}%)"
            if _demo_cp
            else f"{n_ch} chiusi (WR {wr:.0f}%) • Minus $ {zainetto_attivo:,.0f} • Tasse $ {stato['tasse_pagate_tot']:.0f}"
        )
        st.markdown(
            f"<div class='cp-kpi' style='border-top:4px solid {col_g};'>"
            f"<div class='cp-lbl'>{_lbl_k4_cp}</div>"
            f"<div class='cp-val' style='color:{col_g};'>$ {gain_e:+,.2f} ({gain_p:+.1f}%)</div>"
            f"<div class='cp-sub'>{_sub_k4_cp}</div></div>",
            unsafe_allow_html=True,
        )

    # ==========================================================================
    # BOX 0: ⚙️ PARAMETRI LIVE FINECO (COMMISSIONE $12,95/$2,95 + ZAINETTO MINUS + TETTO SLOT)
    # ==========================================================================
    if not _demo_cp:
      with st.expander(
        f"⚙️ Parametri Fineco Live — Comm. $ {comm_attiva:.2f} • Zainetto Minus $ {zainetto_attivo:,.0f} • Tetto Slot $ {tetto_attivo:,.0f}",
        expanded=False,
      ):
        st.caption(
            "Taratura reale del tuo conto Fineco USD: cambia commissione con 1 clic appena passi al Conto Trading ($ 2,95), "
            "aggiorna lo **Zainetto Minusvalenze** (0% tasse finché ha capienza, poi 26% automatico) o il **Tetto Max per Slot**."
        )
        pf1, pf2, pf3, pf4 = st.columns([1.3, 1.1, 1.0, 0.9])
        with pf1:
            opz_comm = [12.95, 2.95]
            idx_c = 0 if comm_attiva >= 5.0 else 1
            nuova_comm = st.selectbox(
                "Commissione Fineco ($/ordine):",
                options=opz_comm,
                index=idx_c,
                format_func=lambda x: "$ 12,95 (Conto Corrente)" if x >= 5.0 else "$ 2,95 (Conto Trading)",
                key="sel_cp_live_comm",
            )
        with pf2:
            nuovo_zainetto = st.number_input(
                "Zainetto Minusvalenze ($):",
                min_value=0.0,
                max_value=500000.0,
                value=float(round(zainetto_attivo, 2)),
                step=500.0,
                key="inp_cp_live_zainetto",
            )
        with pf3:
            nuovo_tetto = st.number_input(
                "Tetto Max Slot ($):",
                min_value=1000.0,
                max_value=50000.0,
                value=float(round(tetto_attivo, 2)),
                step=500.0,
                key="inp_cp_live_tetto",
            )
        with pf4:
            st.markdown("<div style='height:28px;'></div>", unsafe_allow_html=True)
            if st.button("💾 Salva Parametri", type="primary", use_container_width=True, key="btn_cp_save_fineco_cfg"):
                stato["commissione_ordine_usd"] = round(float(nuova_comm), 2)
                stato["pool_minusvalenze"] = round(max(0.0, float(nuovo_zainetto)), 2)
                stato["tetto_max_slot_usd"] = round(max(1000.0, float(nuovo_tetto)), 2)
                stato["aggiornato_il"] = _now_italia().strftime("%d/%m/%Y %H:%M")
                st.session_state["cavalli_pazzi_stato"] = stato
                salva_fn(CAVALLI_TRACKER_FILE, stato)
                st.toast(
                    f"✅ Salvati: Comm. $ {nuova_comm:.2f} • Zainetto $ {nuovo_zainetto:,.0f} • Tetto $ {nuovo_tetto:,.0f}",
                    icon="⚙️",
                )
                st.rerun()

    # ==========================================================================
    # BOX 1: 🧪 CHECK CAVALLO PAZZO — NUOVA PAGELLA D'AMMISSIONE 24 MESI + DNA (120GG)
    # ==========================================================================
    _tit_exp_pagella = (
        "🧪 Verifica Titolo — Analisi Storica 24 Mesi"
        if _demo_cp
        else "🧪 Check Cavallo Pazzo — Nuova Pagella d'Ammissione 24 Mesi & DNA (prima di aggiungerlo)"
    )
    with st.expander(_tit_exp_pagella, expanded=True):
        if _demo_cp:
            st.caption("Digita qualsiasi ticker USA per verificare lo storico a 24 Mesi e il punteggio del motore proprietario MATRIX PRO.")
        else:
            st.caption(
                f"Digita qualsiasi ticker USA per l'**Esame di Ammissione 24 Mesi** (regola **V5 Super-Spark + 🧬 DNA**, "
                f"comm. attiva **$ {comm_attiva:.2f}**, Cap < $250B salvo ETF, Liquidità ≥ $10M/gg, Gain 24M > $0 e WR ≥ 50% su ≥ 2 corse)."
            )
        cc1, cc2, cc3 = st.columns([1.4, 1.3, 1.1])
        with cc1:
            tk_chk = st.text_input("Ticker da verificare (es. AVAV, RCAT, LAES, QBTS):", key="inp_cp_check_tk").strip().upper()
        with cc2:
            tema_chk = st.selectbox("Tema di destinazione:", TEMI_DISPONIBILI, key="sel_cp_check_tema")
        with cc3:
            st.markdown("<div style='height:28px;'></div>", unsafe_allow_html=True)
            avvia_chk = st.button(
                "🔍 Verifica Storico (24M)" if _demo_cp else "🔍 Esame Pagella (24M)",
                type="primary",
                use_container_width=True,
                key="btn_cp_run_check",
            )

        if avvia_chk and tk_chk:
            _spn_pag = (
                f"Analisi storica 24 mesi MATRIX PRO su {tk_chk}..."
                if _demo_cp
                else f"Esame Pagella d'Ammissione 24 mesi V5 Super-Spark su {tk_chk} (comm. $ {comm_attiva:.2f})..."
            )
            with st.spinner(_spn_pag):
                st.session_state["_cp_last_check"] = valuta_semaforo_cavallo_24m(
                    tk_chk,
                    info_fn=info_fn,
                    opt_fn=opt_fn,
                    budget_sim=TAGLIA_SLOT_USD,
                    commissione_sim=comm_attiva,
                    aliquota_tasse_sim=(0.0 if zainetto_attivo > 0 else ALIQUOTA_TASSE),
                    giorni_finestra=730,
                )

        res_chk = st.session_state.get("_cp_last_check")
        if isinstance(res_chk, dict):
            if not res_chk.get("ok"):
                st.error(f"⚠️ {res_chk.get('errore')}")
            else:
                sem_c = res_chk["semaforo"]
                bg_s = "#052E16" if sem_c == "VERDE" else ("#422006" if sem_c == "GIALLO" else "#450A0A")
                bd_s = "#22C55E" if sem_c == "VERDE" else ("#F59E0B" if sem_c == "GIALLO" else "#EF4444")
                tx_s = "#86EFAC" if sem_c == "VERDE" else ("#FDE68A" if sem_c == "GIALLO" else "#FCA5A5")
                og = res_chk["oggi"]
                sh_txt = f"{res_chk['short_pct']:.1f}%" if res_chk.get("short_pct") is not None else "N/D"
                opt_txt = f"{res_chk['opt_stato']} ({res_chk['opt_ratio']:.2f}×)" if res_chk.get("opt_ratio") else "N/D"
                cap_in_s = float(res_chk.get("capitale_iniziale_sim") or TAGLIA_SLOT_USD)
                pnl_s = float(res_chk.get("pnl_12m_eur") or 0.0)
                cap_fin_s = float(res_chk.get("capitale_finale_sim") or (cap_in_s + pnl_s))
                pct_s = float(res_chk.get("rendimento_sim_pct") or ((pnl_s / cap_in_s) * 100.0))
                mesi_c = int(res_chk.get("mesi_sim") or 24)
                comm_r_s = float(res_chk.get("commissione_sim") if res_chk.get("commissione_sim") is not None else comm_attiva)
                col_cap_s = "#4ADE80" if pnl_s > 0 else ("#F87171" if pnl_s < 0 else "#E2E8F0")
                esito_tasca_lbl = "in tasca" if pnl_s >= 0 else "rimasti"
                dna_i = res_chk.get("dna") or {"entry_pct": 8.2, "s_pct": 15.0, "be_pct": 18.0, "tp50_pct": 30.0, "trail_pct": 16.5}
                en_dna_p = float(dna_i.get("entry_pct") or round(float(dna_i.get("s_pct") or 15.0) * DNA_MOLT_ENTRY, 1))
                # Costruisce i 4 badge compatti della Pagella d'Ammissione 24M
                pag_checks = (res_chk.get("pagella_24m") or {}).get("checks") or []
                pag_html_items = []
                for ck in pag_checks:
                    st_k = ck.get("stato", "WARN")
                    ico_k = "✅" if st_k == "OK" else ("🟡" if st_k == "WARN" else "❌")
                    col_k = "#86EFAC" if st_k == "OK" else ("#FDE68A" if st_k == "WARN" else "#FCA5A5")
                    pag_html_items.append(
                        f"<span style='background:rgba(15,23,42,0.65); border:1px solid #334155; border-radius:6px; "
                        f"padding:3px 8px; margin-right:6px; display:inline-block; color:{col_k}; font-size:0.79rem;'>"
                        f"{ico_k} <b>{ck.get('nome','')}</b>: {ck.get('dettaglio','')}</span>"
                    )
                pag_bar_html = (
                    f"<div style='margin-top:7px; line-height:1.9;'>{''.join(pag_html_items)}</div>"
                    if pag_html_items else ""
                )
                wtn = res_chk.get("watchlist_tn") or {}
                w_sem = str(wtn.get("semaforo") or "GIALLO").upper()
                w_bg = "#052E16" if w_sem == "VERDE" else ("#422006" if w_sem == "GIALLO" else "#450A0A")
                w_bd = "#22C55E" if w_sem == "VERDE" else ("#F59E0B" if w_sem == "GIALLO" else "#EF4444")
                w_tx = "#86EFAC" if w_sem == "VERDE" else ("#FDE68A" if w_sem == "GIALLO" else "#FCA5A5")
                _dna_row_chk = (
                    ""
                    if _demo_cp
                    else (
                        f"<div style='font-size:0.83rem; color:#E0F2FE; margin-top:7px; background:rgba(15,23,42,0.50); "
                        f"padding:5px 10px; border-radius:8px; border:1px solid #334155;'>"
                        f"🧬 <b>DNA Totale 120gg</b>: Entrata <b>+{en_dna_p:.1f}%</b> &nbsp;•&nbsp; Stop <b>-{dna_i['s_pct']:.1f}%</b> &nbsp;•&nbsp; "
                        f"Pareggio <b>+{dna_i['be_pct']:.1f}%</b> &nbsp;•&nbsp; "
                        f"Incasso 50% <b>+{dna_i['tp50_pct']:.1f}%</b> &nbsp;•&nbsp; "
                        f"Trail <b>SMA20 / -{dna_i['trail_pct']:.1f}%</b></div>"
                    )
                )
                _oggi_row_chk = (
                    f"<div style='font-size:0.82rem; color:#CBD5E1; margin-top:5px;'>Oggi ({og['data']}): <b>${og['close']:.2f}</b> ({og['chg_pct']:+.1f}%)</div>"
                    if _demo_cp
                    else (
                        f"<div style='font-size:0.82rem; color:#CBD5E1; margin-top:5px;'>"
                        f"Oggi ({og['data']}): <b>${og['close']:.2f}</b> ({og['chg_pct']:+.1f}%) • SMA10: <b>${og['sma10'] or 0:.2f}</b> • "
                        f"Vol 10gg: <b>{og['vol_ratio']:.2f}×</b> • RSI: <b>{og['rsi']:.1f}</b> • "
                        f"🩳 Short: <b>{sh_txt}</b> • Opzioni: <b>{opt_txt}</b></div>"
                    )
                )
                _wtn_badge_s = str(wtn.get("badge", "Analisi Fondamentale"))
                _wtn_mot_s = str(wtn.get("motivo", ""))
                _cp_badge_s = str(res_chk.get("badge", ""))
                _cp_mot_s = str(res_chk.get("motivo", ""))
                if _demo_cp:
                    _wtn_badge_s = _wtn_badge_s.replace("WATCHLIST TOM NASH", "ANALISI FONDAMENTALE").replace("Watchlist Tom Nash", "Analisi Fondamentale").replace("Tom Nash", "Fondamentale")
                    _wtn_mot_s = _wtn_mot_s.replace("portafoglio Tom Nash", "portafoglio principale").replace("Watchlist Tom Nash", "Watchlist Fondamentale").replace("Tom Nash", "Fondamentale")
                    _cp_badge_s = _cp_badge_s.replace("Super-Spark", "Segnale")
                    _cp_mot_s = f"Esito simulazione {mesi_c}M: {res_chk['n_trades']} operazioni • Win Rate {res_chk['win_rate']:.0f}%."
                _pag_bar_eff = "" if _demo_cp else pag_bar_html
                st.markdown(
                    f"<div style='background:{bg_s}; border:1px solid {bd_s}; border-left:5px solid {bd_s}; "
                    f"border-radius:10px; padding:0.85rem 1.0rem; margin:0.5rem 0 0.45rem 0;'>"
                    f"<div style='font-size:1.05rem; font-weight:800; color:{tx_s};'>🐎 {res_chk['ticker']} — {_cp_badge_s}</div>"
                    f"<div style='font-family:JetBrains Mono,monospace; font-size:0.98rem; font-weight:800; color:{col_cap_s}; "
                    f"margin-top:6px; background:rgba(15,23,42,0.55); display:inline-block; padding:4px 10px; border-radius:8px; border:1px solid {bd_s};'>"
                    f"💵 Simulazione {mesi_c}M ($ {cap_in_s:,.0f}): $ {cap_in_s:,.2f} → $ {cap_fin_s:,.2f} {esito_tasca_lbl} "
                    f"(Netto $ {pnl_s:+,.2f} | {pct_s:+.1f}%)</div>"
                    f"{_pag_bar_eff}"
                    f"{_dna_row_chk}"
                    f"<div style='font-size:0.86rem; color:#F8FAFC; margin-top:6px;'>{_cp_mot_s}</div>"
                    f"{_oggi_row_chk}</div>"
                    f"<div style='background:{w_bg}; border:1px solid {w_bd}; border-left:5px solid {w_bd}; "
                    f"border-radius:10px; padding:0.65rem 1.0rem; margin:0 0 0.55rem 0;'>"
                    f"<div style='font-size:0.93rem; font-weight:800; color:{w_tx};'>📋 {_wtn_badge_s}</div>"
                    f"<div style='font-size:0.83rem; color:#F1F5F9; margin-top:3px;'>{_wtn_mot_s}</div></div>",
                    unsafe_allow_html=True,
                )
                if res_chk["trades"]:
                    st.dataframe(
                        _costruisci_tabella_cavalli_con_totale(res_chk["trades"]),
                        use_container_width=True,
                        hide_index=True,
                    )
                # Grafico interattivo isolato della simulazione sulla carta (zoom e schermo intero allineati a MATRIX)
                _esp_cp_chk = bool(st.session_state.get("_keep_cp_sim_open") and (st.session_state.get("sim_full_cfg") or {}).get("sorgente") == "cp_chk")
                with st.expander(f"📈 Grafico Simulazione {mesi_c} Mesi — {res_chk['ticker']} (Acquisti & Vendite sulla carta)", expanded=_esp_cp_chk):
                    if _esp_cp_chk:
                        st.session_state.pop("_keep_cp_sim_open", None)
                    fig_sim = _genera_grafico_simulazione_12m(res_chk)
                    if fig_sim is not None:
                        if st.button("⛶ Schermo Intero", key=f"btn_cp_chk_full_{res_chk['ticker']}"):
                            st.session_state["sim_full_cfg"] = {
                                "tipo": "cavalli",
                                "sorgente": "cp_chk",
                                "res": res_chk,
                                "titolo": f"🐎 Simulazione {mesi_c} Mesi — {res_chk['ticker']}",
                                "ritorno": "cavalli_pazzi",
                            }
                            st.session_state["vista_attiva"] = "sim_full"
                            st.rerun()
                        st.plotly_chart(
                            fig_sim,
                            use_container_width=True,
                            config={"scrollZoom": True, "displaylogo": False, "responsive": True, "displayModeBar": False},
                            key=f"chart_cp_chk_sim_{res_chk['ticker']}",
                        )
                        st.caption("🧪 Scorri con 1 dito, pinch-to-zoom con 2 dita, doppio tap per ripristinare. Usa i tasti 1M / 3M / 6M / 1A / Tutto o Schermo Intero.")
                    else:
                        st.info("Grafico simulazione non disponibile per questo titolo.")
                tk_r = res_chk["ticker"]
                gia_in_sc = tk_r in stato["scuderia"]
                ac1, ac2 = st.columns([1.4, 1.6])
                with ac1:
                    if not gia_in_sc:
                        lbl_add = f"➕ Promuovi {tk_r} in Scuderia ({tema_chk})" if sem_c == "VERDE" else f"⚠️ Aggiungi comunque {tk_r} ({tema_chk})"
                        if st.button(lbl_add, use_container_width=True, key=f"btn_cp_add_{tk_r}"):
                            stato["scuderia"][tk_r] = tema_chk
                            st.session_state["cavalli_pazzi_stato"] = stato
                            salva_fn(CAVALLI_TRACKER_FILE, stato)
                            st.toast(f"🐎 {tk_r} aggiunto alla Scuderia ({tema_chk})!", icon="✅")
                            st.rerun()
                    else:
                        st.info(f"✅ **{tk_r}** è già presente nella Scuderia ({stato['scuderia'][tk_r]}).")

    # Mappa Termica 10 Cluster Operativi COMPLETA (Palestra + Cavalli) a PAGINA INTERA (height=780)
    _st_cl_cp_ui = st.session_state.get("stato_clusters_10_live") or {}
    if _c10_cp is not None and not _st_cl_cp_ui:
        try:
            _st_cl_cp_ui = _c10_cp.scarica_stato_10_cluster_veloce() or {}
            if _st_cl_cp_ui:
                st.session_state["stato_clusters_10_live"] = _st_cl_cp_ui
        except Exception as _e_tm_dl:
            st.warning(f"⚠️ Errore caricamento dati Mappa Termica: {_e_tm_dl}")
    if not _st_cl_cp_ui:
        _st_cl_cp_ui = ((st.session_state.get("staffetta_tom_nash") or {}).get("stato_clusters_10")) or {}
    if _c10_cp is not None and _st_cl_cp_ui:
        try:
            _k_tm_cp = "mappa_10cl_aperta_cavalli"
            if st.session_state.get("_ultima_vista_mappa_10cl") != "cavalli":
                st.session_state[_k_tm_cp] = True
                st.session_state["_ultima_vista_mappa_10cl"] = "cavalli"
            if st.session_state.get(_k_tm_cp, True):
                st.markdown("### 🗺️ Mappa Termica 10 Cluster Operativi (EMA 20 & RS 20gg vs SPY)")
                if st.button("✖ Chiudi Mappa e Vai ai Portafogli", type="primary", use_container_width=True, key="btn_chiudi_tm_cavalli"):
                    st.session_state[_k_tm_cp] = False
                    st.rerun()
                _fig_tm_cp = _c10_cp.genera_treemap_10_cluster(_st_cl_cp_ui, height=780)
                if _fig_tm_cp is not None:
                    st.plotly_chart(_fig_tm_cp, use_container_width=True, config={"displayModeBar": False, "responsive": True})
                    st.caption("Rosso: <40% > EMA20 (pausa) • Verde scuro/tenue: 40–60% (attivo) • Verde brillante: >60% (leader). Clicca un Cluster per esplodere i titoli; clicca la barra in alto per tornare ai 10 Cluster.")
                return
            else:
                if st.button("🗺️ Apri Mappa Termica 10 Cluster", use_container_width=True, key="btn_apri_tm_cavalli"):
                    st.session_state[_k_tm_cp] = True
                    st.rerun()
        except Exception as _e_tm_cp:
            st.warning(f"⚠️ Errore visualizzazione Mappa Termica: {_e_tm_cp}")

    # ==========================================================================
    # BOX 2: 🐎 POSIZIONI APERTE NELLA STALLA (MAX 2 SLOT AUTOALIMENTATI)
    # ==========================================================================
    st.markdown("#### 🐎 Cavalli in Corsa (Posizioni Aperte)")
    aperte_map = stato["posizioni_aperte"]
    if aperte_map:
        cols_ap = st.columns(min(MAX_SLOT_STALLA, len(aperte_map)))
        for idx_a, (tk_a, pa) in enumerate(aperte_map.items()):
            with cols_ap[idx_a % len(cols_ap)]:
                en_p = float(pa["entry_price"])
                pr_a = float(pa.get("prezzo_attuale") or en_p)
                dna_s_a = float(pa.get("dna_s") or 0.12)
                be_a = float(pa.get("be_trig_pct") or 0.20)
                tp50_a = float(pa.get("tp50_trig_pct") or 0.35)
                be_pct_eff_a = float(pa.get("be_pct_eff") or 1.0)
                st_p = float(pa.get("stop_price") or (en_p * (1.0 - dna_s_a)))
                pnl_pct_a = ((pr_a / en_p) - 1.0) * 100.0 if en_p > 0 else 0.0
                qty_int_a = max(1, int(round(float(pa.get("qty") or 0.0))))
                val_a = float(pa["qty"]) * pr_a
                pnl_lordo_a = val_a - float(pa["investito_eur"])
                comm_in_a = float(pa.get("comm_ingresso") if pa.get("comm_ingresso") is not None else comm_attiva)
                pnl_eur_a = round(float(pa.get("half_netto_eur") or 0.0) + pnl_lordo_a - comm_in_a - comm_attiva, 2)
                col_pct_a = "#4ADE80" if pnl_pct_a >= 0 else "#F87171"
                col_net_a = "#4ADE80" if pnl_eur_a >= 0 else "#F87171"
                col_brd_a = "#22C55E" if pnl_eur_a >= 0 else "#EF4444"
                be_trig_p_a = round(en_p * (1.0 + be_a), 2)
                tp50_p_a = round(en_p * (1.0 + tp50_a), 2)
                if _demo_cp:
                    livelli_html_a = (
                        f"🚀 <b>Protezione dinamica attiva</b> • Stop: <b style='color:#38BDF8;'>${st_p:.2f}</b>"
                        if pa.get("half_done")
                        else (
                            f"🛡️ <b>Stop a Pareggio:</b> <b style='color:#4ADE80;'>${st_p:.2f}</b> • Target: <b style='color:#4ADE80;'>${tp50_p_a:.2f}</b>"
                            if pa.get("be_done")
                            else f"🛑 <b>Stop attivo:</b> <b style='color:#38BDF8;'>${st_p:.2f}</b> • Target: <b style='color:#4ADE80;'>${tp50_p_a:.2f}</b>"
                        )
                    )
                else:
                    livelli_html_a = (
                        f"🚀 <b>50% incassato</b> ($ {float(pa.get('half_netto_eur') or 0):+.2f}) • Trail SMA 20 • Stop: <b style='color:#38BDF8;'>${st_p:.2f}</b>"
                        if pa.get("half_done")
                        else (
                            f"🛡️ <b>Stop a Pareggio:</b> <b style='color:#4ADE80;'>${st_p:.2f}</b> (+{be_pct_eff_a:.2f}%) • Vendi 50% a: <b style='color:#4ADE80;'>${tp50_p_a:.2f}</b>"
                            if pa.get("be_done")
                            else f"🛑 <b>Stop:</b> <b style='color:#38BDF8;'>${st_p:.2f}</b> • Pareggio a: <b>${be_trig_p_a:.2f}</b> • Vendi 50% a: <b style='color:#4ADE80;'>${tp50_p_a:.2f}</b>"
                        )
                    )
                # Blocco informativo opzionale salvato al momento del BUY (0 ms, nessuna chiamata API)
                ctx_lines = []
                nt_d = pa.get("news_titolo")
                if isinstance(nt_d, dict) and nt_d.get("titolo"):
                    t_esc = _html_mod.escape(str(nt_d["titolo"]))
                    u_n = str(nt_d.get("url") or "").strip()
                    ctx_lines.append(
                        f"📰 <a href='{_html_mod.escape(u_n)}' target='_blank' style='color:#7DD3FC; text-decoration:none;'>{t_esc}</a>"
                        if u_n else f"📰 {t_esc}"
                    )
                ctx_html = (
                    f"<div style='font-size:0.76rem; color:#CBD5E1; margin-top:6px; padding-top:5px; border-top:1px solid #1E293B; line-height:1.4;'>"
                    + "<br>".join(ctx_lines) + "</div>"
                    if ctx_lines else ""
                )
                st.markdown(
                    f"<div style='background:#0B0E11; border:1px solid {col_brd_a}; border-left:5px solid {col_brd_a}; "
                    f"border-radius:10px; padding:0.9rem 1.05rem; margin-bottom:0.55rem;'>"
                    f"<div style='display:flex; justify-content:space-between; align-items:center;'>"
                    f"<div><b style='font-size:1.15rem; color:#F8FAFC;'>{tk_a}</b> "
                    f"<span style='font-size:0.84rem; color:#94A3B8;'>• <b>{qty_int_a} azioni</b></span></div>"
                    f"<span style='font-size:0.78rem; background:#1E293B; color:#FDE68A; padding:2px 8px; border-radius:999px;'>{pa.get('tema','')}</span></div>"
                    f"<div style='font-family:JetBrains Mono,monospace; font-size:1.10rem; font-weight:800; margin-top:5px;'>"
                    f"<span style='color:{col_pct_a};'>{pnl_pct_a:+.2f}%</span> "
                    f"<span style='color:#64748B;'>|</span> "
                    f"<span style='color:{col_net_a};'>$ {pnl_eur_a:+.2f} netti</span></div>"
                    f"<div style='font-size:0.84rem; color:#CBD5E1; margin-top:4px;'>"
                    f"Entrata <b>${en_p:.2f}</b> ({pa.get('data_ingresso','')}) • Live <b>${pr_a:.2f}</b> • Valore <b>$ {val_a:,.2f}</b></div>"
                    f"<div style='background:#131722; border:1px solid #334155; border-radius:8px; padding:0.5rem 0.75rem; font-size:0.83rem; color:#E2E8F0; margin-top:6px;'>"
                    f"{livelli_html_a}</div>{ctx_html}</div>",
                    unsafe_allow_html=True,
                )
    else:
        st.info(
            "🐴 Nessun titolo in corsa oggi: cassa al 100% pronta per il prossimo segnale MATRIX PRO!"
            if _demo_cp
            else "🐴 Nessun cavallo in corsa oggi: cassa al 100% pronta ad agganciare il prossimo Super-Spark DNA (+0.55×DNA e Vol ≥ 2.2×)!"
        )

    # ==========================================================================
    # BOX 3: 🚀 RAMPA DI LANCIO SCUDERIA (IN EXPANDER APRIBILE/CHIUDIBILE)
    # ==========================================================================
    rampa_list = (stato.get("radar_eod") or {}).get("rampa_lancio") or []
    _n_spark_r = sum(1 for _x in rampa_list if "SUPER-SPARK" in str(_x.get("Stato") or "").upper())
    _n_caldi_r = sum(1 for _x in rampa_list if "SCALDA" in str(_x.get("Stato") or "").upper())
    _lbl_rampa_exp = (
        f"🚀 Rampa di Lancio Scuderia ({len(rampa_list)} titoli"
        + (f" • 🟢 {_n_spark_r} Segnali" if (_n_spark_r > 0 and _demo_cp) else (f" • 🟢 {_n_spark_r} Super-Spark" if _n_spark_r > 0 else ""))
        + (f" • 🟡 {_n_caldi_r} si scaldano" if _n_caldi_r > 0 else "")
        + ")"
    )
    with st.expander(_lbl_rampa_exp, expanded=False):
        if rampa_list:
            df_r = pd.DataFrame(rampa_list)
            if not _demo_cp and "Ticker" in df_r.columns:
                _ins_col_cp = []
                try:
                    import scanner as _sc_ins_cp
                    _fn_ins_cp = getattr(_sc_ins_cp, "get_sec_insider_buys_90gg", None)
                except Exception:
                    _fn_ins_cp = None
                for _idx_cp, _row_cp in df_r.iterrows():
                    _lbl_ins_cp = "—"
                    if _fn_ins_cp is not None and _idx_cp < 10:
                        try:
                            _d_icp = _fn_ins_cp(str(_row_cp["Ticker"]).upper().strip(), max_docs=8) or {}
                            _nb_icp = int(_d_icp.get("buys") or 0)
                            _vl_icp = float(_d_icp.get("valore_usd") or 0.0)
                            if _nb_icp >= 1 and _vl_icp >= 50000.0:
                                _lbl_ins_cp = f"🕵️ ${_vl_icp/1e6:.1f}M" if _vl_icp >= 1e6 else f"🕵️ ${_vl_icp/1e3:.0f}K"
                        except Exception:
                            _lbl_ins_cp = "—"
                    _ins_col_cp.append(_lbl_ins_cp)
                df_r["Insider 90gg"] = _ins_col_cp
            if _demo_cp:
                _cols_demo = [c for c in ("Ticker", "Tema", "Prezzo $", "Oggi %", "Score", "Stato") if c in df_r.columns]
                if _cols_demo:
                    df_r = df_r[_cols_demo].copy()
                if "Stato" in df_r.columns:
                    df_r["Stato"] = df_r["Stato"].astype(str).str.replace("Sopra SMA10", "Attivo", regex=False).str.replace("SUPER-SPARK!", "SEGNALE BUY", regex=False)
            st.dataframe(
                df_r,
                use_container_width=True,
                hide_index=True,
                height=min(460, max(180, 42 + 35 * len(df_r))),
            )
        else:
            st.info("Clicca **⚡ Scansiona Stalla Ora** in alto a destra per popolare subito la Rampa di Lancio live!")

    # ==========================================================================
    # BOX 3B: 📈 SIMULATORE 24 MESI SINGOLO CAVALLO (STILE PALESTRA — SEMPLICE!)
    # ==========================================================================
    _esp_cp_sim = bool(
        (st.session_state.get("_keep_cp_sim_open") and (st.session_state.get("sim_full_cfg") or {}).get("sorgente") != "cp_chk")
        or st.session_state.get("_cp_last_sim_singolo")
    )
    _tit_exp_cp_sim = "📈 Simulatore 24 Mesi Singolo Titolo" if _demo_cp else "📈 Simulatore 24 Mesi Singolo Cavallo (Grafico Entrata DNA / TP 50% / Trail SMA 20)"
    with st.expander(_tit_exp_cp_sim, expanded=_esp_cp_sim):
        if st.session_state.get("_keep_cp_sim_open") and (st.session_state.get("sim_full_cfg") or {}).get("sorgente") != "cp_chk":
            st.session_state.pop("_keep_cp_sim_open", None)
        scuderia_map = stato.get("scuderia") or SCUDERIA_DEFAULT
        set_palestra_cp = {str(x).strip().upper() for x in (palestra_tickers or []) if str(x).strip()}
        if not set_palestra_cp:
            try:
                _trk_pal_cp = carica_fn("staffetta_tracker.json", default={})
                _fv_cp = ((_trk_pal_cp or {}).get("radar_eod") or {}).get("fortezze_valide")
                if isinstance(_fv_cp, list):
                    set_palestra_cp = {str(x).strip().upper() for x in _fv_cp if str(x).strip()}
            except Exception:
                set_palestra_cp = set()

        solo_cavalli_puri = st.checkbox(
            "🐎 Mostra solo Cavalli puri (nasconde i titoli presenti anche in Palestra)",
            value=False,
            key="chk_cp_sim_solo_puri",
        )

        def _etichetta_cavallo(tk_c):
            tema_c = str(scuderia_map.get(tk_c) or "").strip()
            tema_txt = f" • {tema_c}" if tema_c else ""
            if tk_c in set_palestra_cp:
                return 1, f"{tk_c} — 🐎 Cavallo{tema_txt} • anche 🧪 Palestra"
            return 0, f"{tk_c} — 🐎 Solo Cavallo{tema_txt}"

        tutti_cavalli = sorted(scuderia_map.keys())
        if solo_cavalli_puri and set_palestra_cp:
            cavalli_filtrati = [t for t in tutti_cavalli if t not in set_palestra_cp]
        else:
            cavalli_filtrati = list(tutti_cavalli)
        scuderia_ordinata = sorted(cavalli_filtrati, key=lambda t: (_etichetta_cavallo(t)[0], t))
        if not scuderia_ordinata:
            scuderia_ordinata = tutti_cavalli

        if _demo_cp:
            sc_c1, sc_c2 = st.columns([1.9, 1.0])
            with sc_c1:
                tk_sim_cp = st.selectbox(
                    f"Scegli un Titolo ({len(scuderia_ordinata)} titoli):",
                    scuderia_ordinata,
                    format_func=lambda t: _etichetta_cavallo(t)[1],
                    key="sel_cp_sim_singolo_tk",
                )
            with sc_c2:
                bud_sim_cp = st.number_input(
                    "Budget simulazione ($):",
                    min_value=200.0,
                    max_value=50000.0,
                    value=float(TAGLIA_SLOT_USD),
                    step=250.0,
                    key="inp_cp_sim_singolo_budget",
                )
            comm_sim_cp = comm_attiva
        else:
            sc_c1, sc_c2, sc_c3 = st.columns([1.7, 0.9, 1.1])
            with sc_c1:
                tk_sim_cp = st.selectbox(
                    f"Scegli un Cavallo ({len(scuderia_ordinata)} titoli):",
                    scuderia_ordinata,
                    format_func=lambda t: _etichetta_cavallo(t)[1],
                    key="sel_cp_sim_singolo_tk",
                )
            with sc_c2:
                bud_sim_cp = st.number_input(
                    "Budget simulazione ($):",
                    min_value=200.0,
                    max_value=50000.0,
                    value=float(TAGLIA_SLOT_USD),
                    step=250.0,
                    key="inp_cp_sim_singolo_budget",
                )
            with sc_c3:
                comm_sim_cp = st.selectbox(
                    "Commissione Fineco ($):",
                    options=[12.95, 2.95],
                    index=(0 if comm_attiva >= 5.0 else 1),
                    format_func=lambda x: "$ 12,95 (Conto Corrente)" if x >= 5.0 else "$ 2,95 (Conto Trading)",
                    key="sel_cp_sim_singolo_comm",
                )
        if st.button("🚀 Calcola Simulazione 24 Mesi", type="primary", key="btn_cp_sim_singolo_run"):
            _spn_sim_cp = (
                f"Simulo gli ultimi 24 mesi di {tk_sim_cp} (MATRIX PRO)..."
                if _demo_cp
                else f"Simulo gli ultimi 24 mesi di {tk_sim_cp} (V5 Super-Spark + 🧬 DNA)..."
            )
            with st.spinner(_spn_sim_cp):
                st.session_state["_cp_last_sim_singolo"] = valuta_semaforo_cavallo_24m(
                    tk_sim_cp,
                    budget_sim=bud_sim_cp,
                    commissione_sim=comm_sim_cp,
                    aliquota_tasse_sim=(0.0 if zainetto_attivo > 0 else ALIQUOTA_TASSE),
                    salta_fondamentali=True,
                    giorni_finestra=730,
                )

        sim_c = st.session_state.get("_cp_last_sim_singolo")
        if isinstance(sim_c, dict):
            if not sim_c.get("ok"):
                st.error(f"⚠️ {sim_c.get('errore')}")
            else:
                cap_in_c = float(sim_c.get("capitale_iniziale_sim") or TAGLIA_SLOT_USD)
                cap_fin_c = float(sim_c.get("capitale_finale_sim") or cap_in_c)
                pnl_c = float(sim_c.get("pnl_12m_eur") or 0.0)
                pct_c = float(sim_c.get("rendimento_sim_pct") or 0.0)
                mesi_sc = int(sim_c.get("mesi_sim") or 24)
                dna_c = sim_c.get("dna") or {}
                s_c = float(dna_c.get("s_pct") or 15.0)
                en_c = float(dna_c.get("entry_pct") or round(s_c * DNA_MOLT_ENTRY, 1))
                comm_c = float(sim_c.get("commissione_sim") if sim_c.get("commissione_sim") is not None else comm_attiva)
                c_hd1, c_hd2 = st.columns([3.2, 1.0])
                with c_hd1:
                    if _demo_cp:
                        st.markdown(
                            f"**{sim_c['ticker']}** ({mesi_sc}M): "
                            f"`$ {cap_in_c:,.0f} → $ {cap_fin_c:,.2f}` (**$ {pnl_c:+,.2f} / {pct_c:+.1f}%**) • "
                            f"Operazioni: **{sim_c['n_trades']}** • Win Rate: **{sim_c['win_rate']:.0f}%**"
                        )
                    else:
                        st.markdown(
                            f"**{sim_c['ticker']}** ({mesi_sc}M • 🧬 **DNA attuale {s_c:.1f}%** • Entrata `+{en_c:.1f}%` • Comm. `${comm_c:.2f}`): "
                            f"`$ {cap_in_c:,.0f} → $ {cap_fin_c:,.2f}` (**$ {pnl_c:+,.2f} / {pct_c:+.1f}%**) • "
                            f"Corse: **{sim_c['n_trades']}** • Win Rate: **{sim_c['win_rate']:.0f}%**"
                        )
                with c_hd2:
                    if st.button("⛶ Schermo Intero", use_container_width=True, key="btn_cp_sim_singolo_full"):
                        st.session_state["sim_full_cfg"] = {
                            "tipo": "cavalli",
                            "res": sim_c,
                            "titolo": f"🐎 Simulazione {mesi_sc} Mesi — {sim_c['ticker']}",
                            "ritorno": "cavalli_pazzi",
                        }
                        st.session_state["vista_attiva"] = "sim_full"
                        st.rerun()
                fig_sim_c = _genera_grafico_simulazione_12m(sim_c)
                if fig_sim_c is not None:
                    st.plotly_chart(
                        fig_sim_c,
                        use_container_width=True,
                        config={"scrollZoom": True, "displaylogo": False, "responsive": True, "displayModeBar": False},
                        key=f"chart_cp_singolo_sim_{sim_c['ticker']}",
                    )
                if sim_c.get("trades"):
                    st.dataframe(
                        _costruisci_tabella_cavalli_con_totale(sim_c["trades"]),
                        use_container_width=True,
                        hide_index=True,
                    )
                else:
                    st.info(
                        f"ℹ️ Negli ultimi {mesi_sc} mesi **{sim_c['ticker']}** non ha generato segnali operativi."
                        if _demo_cp
                        else f"ℹ️ Negli ultimi {mesi_sc} mesi **{sim_c['ticker']}** non ha acceso nessun Super-Spark DNA (+{en_c:.1f}% e Vol ≥ 2.2×)."
                    )

    # ==========================================================================
    # BOX 4 & 5: STORICO OPERAZIONI + GESTIONE SCUDERIA / RESET
    # ==========================================================================
    _tit_stor_cp = (
        f"📋 Storico Operazioni Chiuse ({len(stato['storico_chiusi'])})"
        if _demo_cp
        else f"📋 Storico Operazioni Chiuse ({len(stato['storico_chiusi'])}) & Fiscalità / Zainetto Minus"
    )
    with st.expander(_tit_stor_cp, expanded=False):
        if stato["storico_chiusi"]:
            df_st = pd.DataFrame(stato["storico_chiusi"])
            st.dataframe(df_st, use_container_width=True, hide_index=True)
        else:
            st.info("Nessuna operazione ancora chiusa nella Stalla.")
        if not _demo_cp:
            st.caption(
                f"🏛️ Tasse 26% pagate: **$ {stato['tasse_pagate_tot']:.2f}** • "
                f"💸 Commissioni Fineco ($ {comm_attiva:.2f}): **$ {stato['commissioni_tot']:.2f}** • "
                f"📊 Zainetto Minusvalenze residuo: **$ {stato['pool_minusvalenze']:,.2f}**"
            )

    if not _demo_cp:
      with st.expander(f"⚙️ Gestione Scuderia ({len(stato['scuderia'])} titoli) & Reset Virtuale $ 6.000", expanded=False):
        gc1, gc2 = st.columns([1.8, 1.2])
        with gc1:
            righe_sc = [{"Ticker": k, "Tema": v} for k, v in sorted(stato["scuderia"].items(), key=lambda x: (x[1], x[0]))]
            st.dataframe(pd.DataFrame(righe_sc), use_container_width=True, hide_index=True, height=260)
        with gc2:
            tk_rem = st.selectbox("Rimuovi un cavallo dalla Scuderia:", sorted(stato["scuderia"].keys()), key="sel_cp_rem_tk")
            if st.button("🗑️ Rimuovi dalla Scuderia", use_container_width=True, key="btn_cp_rem_btn"):
                stato["scuderia"].pop(tk_rem, None)
                st.session_state["cavalli_pazzi_stato"] = stato
                salva_fn(CAVALLI_TRACKER_FILE, stato)
                st.toast(f"🗑️ {tk_rem} rimosso dalla Scuderia.", icon="🗑️")
                st.rerun()
            st.markdown("---")
            st.caption(
                f"⚠️ Ripristina la Stalla virtuale a **$ 6.000** puliti (2 Slot Autoalimentati • tetto $ {tetto_attivo:,.0f}/slot, "
                f"mantiene Scuderia, Comm. $ {comm_attiva:.2f} e Zainetto $ {zainetto_attivo:,.0f}):"
            )
            if st.button("🔄 Reset Stalla a $ 6.000", use_container_width=True, key="btn_cp_reset_1500"):
                sc_keep = dict(stato["scuderia"])
                nuovo_res = stato_iniziale_stalla(
                    CAPITALE_INIZIALE_STALLA,
                    commissione_usd=comm_attiva,
                    zainetto_minus_usd=zainetto_attivo,
                    tetto_max_slot_usd=tetto_attivo,
                )
                nuovo_res["scuderia"] = sc_keep
                st.session_state["cavalli_pazzi_stato"] = nuovo_res
                salva_fn(CAVALLI_TRACKER_FILE, nuovo_res)
                st.toast("🔄 Stalla resettata a $ 6.000!", icon="🐎")
                st.rerun()
