# -*- coding: utf-8 -*-
"""
================================================================================
STALLA VIRTUALE "🐎 CAVALLI PAZZI $ 3.000" — V5 SUPER-SPARK + STOP & GAIN DNA
================================================================================
Modulo autonomo e leggero (usabile sia da scanner.py in Streamlit sia da
monitor_telegram.py headless su GitHub Actions alle 21:37 IT).

Regole validate su backtest reale Anno 2026 (28 cavalli, 01/01 -> 04/12):
- Budget virtuale separato in USD (tarato su Fineco Conto Trading Multicurrency USD):
    * $ 3.000 totali (max 3 slot × $ 1.000, max 1 titolo per tema, comm. $ 2,95/ordine).
    * Max 2 corse chiuse all'anno sullo stesso cavallo (evita 3ª/4ª entrata stanca).
- Ingresso V5 Super-Spark (solo grafico + conferma opzionale Opzioni/Short):
    1) Regime mercato SPY non ROSSO (VIX <= 32)
    2) Close > SMA 10
    3) Strappo giornaliero >= +8.0%
    4) Volumi oggi >= 2.20x media ultimi 10 giorni precedenti
    5) RSI(14) tra 40 e 75, e in salita rispetto a 3 sedute fa
- Uscita Ibrida con 🧬 Stop & Gain DNA (calcolato a bocce ferme su 120 sedute):
    * DNA S = clamp(95° percentile escursione (High-Low)/Low ultimi 120gg + 2%, 12%, 20%)
    * Fase 1 (protezione capitale fino a +2.0×S):
        - Stop iniziale -1.0×S intraday (congelato al momento dell'ingresso)
        - A +1.2×S (High) -> Stop sale a Pareggio (+1% sopra ingresso) intraday
    * Fase 2 (corsa libera dopo +2.0×S):
        - A +2.0×S (High) -> Incassa 50% (con $ 2,95 comm. Fineco e fiscalità 26% + minusvalenze)
        - Sulla 2ª metà -> Trailing SOLO IN CHIUSURA (Close < SMA 10 oppure -1.1×S dal max Close)
- Check Doppio Semaforo 12 Mesi (valuta_semaforo_cavallo_12m):
    * Semaforo 1 (🐎 Cavalli Pazzi): verifica in 1 secondo compatibilità 12m con V5 + DNA ($ 1.000).
    * Semaforo 2 (📋 Watchlist Tom Nash): verifica a 0 ms se i fondamentali reggono anche
      per la Watchlist principale o se il titolo va tenuto SOLO nella Stalla Cavalli Pazzi.
"""

from datetime import datetime, timedelta
import json
import math
import os
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

try:
    import yfinance as yf
except Exception:
    yf = None

# File di stato persistente condiviso tra Streamlit Cloud e GitHub Actions
CAVALLI_TRACKER_FILE = "cavalli_pazzi_tracker.json"
CAPITALE_INIZIALE_STALLA = 3000.0   # $ 3.000 (3 slot × $ 1.000 in USD — Fineco Conto Trading)
TAGLIA_SLOT_USD = 1000.0
TAGLIA_SLOT_EUR = TAGLIA_SLOT_USD   # Alias retrocompatibile
MAX_SLOT_STALLA = 3
COMMISSIONE_ORDINE_USD = 2.95       # Fineco Conto Trading NYSE/NASDAQ ($ 2,95 ad eseguito)
COMMISSIONE_TR_EUR = COMMISSIONE_ORDINE_USD  # Alias retrocompatibile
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

# 5 Temi fissi (max 1 cavallo per tema in portafoglio virtuale)
TEMI_DISPONIBILI = [
    "Quantum",
    "Energia / Nucleare",
    "Droni / Spazio",
    "AI / Data Center",
    "Batterie / Next-Gen",
]

# Scuderia iniziale pulita (33 cavalli validati 2025-2026: 100% verdi, senza SMCI/NBIS/UUUU!)
SCUDERIA_DEFAULT = {
    "LAES": "Quantum",
    "IONQ": "Quantum",
    "RGTI": "Quantum",
    "QBTS": "Quantum",
    "BE":   "Energia / Nucleare",
    "PLUG": "Energia / Nucleare",
    "OKLO": "Energia / Nucleare",
    "AMSC": "Energia / Nucleare",
    "AGX":  "Energia / Nucleare",
    "RKLB": "Droni / Spazio",
    "ONDS": "Droni / Spazio",
    "ASTS": "Droni / Spazio",
    "KTOS": "Droni / Spazio",
    "RDW":  "Droni / Spazio",
    "MRCY": "Droni / Spazio",
    "SPCX": "Droni / Spazio",
    "SAIL": "AI / Data Center",
    "MRVL": "AI / Data Center",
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
}


def _now_italia():
    try:
        return datetime.now(ZoneInfo("Europe/Rome"))
    except Exception:
        return datetime.now()


def stato_iniziale_stalla(capitale=CAPITALE_INIZIALE_STALLA):
    """Restituisce lo stato JSON pulito della Stalla Cavalli Pazzi $ 3.000 (3 × $ 1.000 Fineco USD)."""
    return {
        "versione": 2,
        "valuta": "USD",
        "capitale_iniziale": round(float(capitale), 2),
        "cassa_eur": round(float(capitale), 2),
        "pool_minusvalenze": 0.0,
        "tasse_pagate_tot": 0.0,
        "commissioni_tot": 0.0,
        "posizioni_aperte": {},  # ticker -> dict
        "storico_chiusi": [],
        "scuderia": dict(SCUDERIA_DEFAULT),
        "ultima_data_eod": "",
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
    Migra automaticamente lo stato v1 (€ 1.500 vuoto con 0 trade) a v2 ($ 3.000 Fineco + 28 cavalli).
    """
    base = stato_iniziale_stalla()
    if not isinstance(raw, dict):
        return base
    # Migrazione automatica pulita se la vecchia Stalla v1 (€ 1.500) è ancora intatta (0 aperte, 0 chiusi)
    if (
        int(raw.get("versione") or 1) < 2
        and abs(float(raw.get("capitale_iniziale") or 0.0) - 1500.0) < 1.0
        and not raw.get("posizioni_aperte")
        and not raw.get("storico_chiusi")
    ):
        return base
    out = dict(base)
    out.update(raw)
    if not isinstance(out.get("posizioni_aperte"), dict):
        out["posizioni_aperte"] = {}
    if not isinstance(out.get("storico_chiusi"), list):
        out["storico_chiusi"] = []
    if not isinstance(out.get("scuderia"), dict) or not out["scuderia"]:
        out["scuderia"] = dict(SCUDERIA_DEFAULT)
    if not isinstance(out.get("radar_eod"), dict):
        out["radar_eod"] = dict(base["radar_eod"])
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


def _scarica_ohlc_singolo(ticker, period="14mo"):
    """Scarica storico giornaliero pulito da Yahoo Finance per un singolo ticker."""
    if yf is None:
        return None
    try:
        df = yf.Ticker(str(ticker).strip().upper()).history(period=period, interval="1d")
        return _calcola_indicatori_cavallo(df)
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
):
    """
    Check Doppio Semaforo 12 Mesi e Simulatore Singolo Cavallo.
    Simula fedelmente la regola V5 Super-Spark + 🧬 Stop & Gain DNA (120gg a bocce ferme,
    slot configurabile default $ 1.000, comm. configurabile default $ 2,95 Fineco,
    tasse 26% + minusvalenze, max 2 corse/anno) sugli ultimi 12 mesi reali:
      - semaforo: 'VERDE' | 'GIALLO' | 'ROSSO' (Cavalli Pazzi)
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
    # Scarichiamo 2 anni così anche i segnali di 12 mesi fa hanno già 120 sedute pregresse per il DNA!
    df = _scarica_ohlc_singolo(tk_u, period="2y")
    if df is None or len(df) < 40:
        return {"ok": False, "errore": f"Dati storici insufficienti per {tk_u} (servono almeno 40 sedute)."}

    # Liquidità media ultimi 20 giorni in USD (protezione anti titoli illiquidi manipolabili)
    dv_20 = float((df["Close"] * df["Volume"]).tail(20).mean())
    cut = df.index[-1] - pd.Timedelta(days=365)
    sub = df[df.index >= cut].copy()

    pos = None
    trades = []
    eventi_grafico = []  # Lista eventi virtuali (BUY / TP50 / SELL) per il grafico isolato 12m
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
                pos = {
                    "entry_dt": dt, "entry_p": c, "max_close": c,
                    "stop_p": c * (1.0 - s_dna), "be_done": False, "half_done": False,
                    "half_netto": 0.0, "qty": cap_slot / c, "inv": cap_slot,
                    "dna_s": s_dna, "be_trig": be_trig, "tp50_trig": tp50_trig, "trail_pct": trail_pct,
                }
                eventi_grafico.append({
                    "data": dt_iso,
                    "prezzo": round(c, 3),
                    "tipo": "BUY",
                    "testo": (
                        f"BUY ${c:.2f} ({dt.strftime('%d/%m')}) • Vol {float(row['VOL_RATIO']):.1f}x • "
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
                    motivo = "Pareggio +1%" if pos["be_done"] else f"Stop DNA -{pos['dna_s']*100:.1f}%"
                    chiusa = True
                else:
                    if (not pos["be_done"]) and hi >= pos["entry_p"] * (1.0 + pos["be_trig"]):
                        pos["be_done"] = True
                        pos["stop_p"] = max(pos["stop_p"], pos["entry_p"] * 1.01)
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
                trail_c = max(pos["entry_p"] * 1.01, pos["max_close"] * (1.0 - pos["trail_pct"]))
                if c < sma20 or c <= trail_c:
                    exit_p = c
                    motivo = "TP+SMA20" if c < sma20 else f"TP+Trail -{pos['trail_pct']*100:.1f}%"
                    chiusa = True

            if chiusa:
                gain_l = (pos["qty"] * exit_p) - pos["inv"] - (comm_ord * (1 if pos["half_done"] else 2))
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

    pnl_12m = round(sum(t["Netto $"] for t in trades), 2)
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
    if salta_fondamentali:
        short_pct, opt_ratio, opt_stato, inf_dict = None, None, "N/D", {}
        watchlist_tn = {}
    else:
        short_pct, opt_ratio, opt_stato, inf_dict = _scarica_short_e_opzioni_light(
            tk_u, info_fn=info_fn, opt_fn=opt_fn, return_info=True
        )
        watchlist_tn = valuta_semaforo_watchlist_tom_nash(inf_dict)

    # Verdetto Semaforo 1 — Compatibilità Cavalli Pazzi 12 Mesi (V5 + Stop & Gain DNA, slot $ 1.000)
    if dv_20 < 3_000_000:
        sem = "ROSSO"
        badge = "🔴 SEMAFORO ROSSO — Troppo Illiquido"
        motivo = f"Scambi medi 20gg troppo bassi (${dv_20/1e6:.1f}M/giorno < $3M): alto rischio di spread e manipolazione."
    elif (pnl_12m > 0.0 and n_tr >= 1) or (colpi_35 >= 1 and pnl_12m >= -60.0):
        sem = "VERDE"
        badge = "🟢 SEMAFORO VERDE — Cavallo Compatibile"
        motivo = (
            f"Negli ultimi 12 mesi ha risposto bene a V5 + DNA: {n_tr} operazioni, "
            f"Win Rate {win_rate:.0f}%, P&L netto $ {pnl_12m:+.2f} (miglior colpo $ {best_tr:+.2f})."
        )
    elif n_tr == 0:
        sem = "GIALLO"
        badge = "🟡 SEMAFORO GIALLO — Nessun Super-Spark (12m)"
        motivo = f"Negli ultimi 12 mesi non ha mai acceso la fiammata DNA (+{dna_cur['entry_pct']:.1f}% e Vol >= 2.2x): titolo probabilmente troppo calmo per questa Stalla."
    elif pnl_12m >= -130.0 and n_win >= 1:
        sem = "GIALLO"
        badge = "🟡 SEMAFORO GIALLO — Da Osservare"
        motivo = f"Storico in sostanziale equilibrio ({n_tr} trade, P&L $ {pnl_12m:+.2f}): richiede attenzione extra e conferma Opzioni Call."
    else:
        sem = "ROSSO"
        badge = "🔴 SEMAFORO ROSSO — Non Adatto alla Regola"
        motivo = (
            f"Storico 12 mesi negativo ({n_tr} trade, Win Rate {win_rate:.0f}%, P&L $ {pnl_12m:+.2f}): "
            f"tende a fare finte partenze e colpire lo stop DNA. Meglio scartarlo!"
        )

    # Serie leggera per il grafico simulazione 12 mesi isolato (zero chiamate API extra)
    serie_grafico = {
        "date": [d.strftime("%Y-%m-%d") for d in sub.index],
        "close": [round(float(x), 3) for x in sub["Close"]],
        "sma10": [round(float(x), 3) if pd.notna(x) else None for x in sub["SMA10"]],
        "sma20": [round(float(x), 3) if pd.notna(x) else None for x in sub["SMA20"]],
    }
    capitale_finale_sim = round(cap_slot + pnl_12m, 2)
    rendimento_sim_pct = round((pnl_12m / cap_slot) * 100.0, 1) if cap_slot > 0 else 0.0

    return {
        "ok": True,
        "ticker": tk_u,
        "semaforo": sem,
        "badge": badge,
        "motivo": motivo,
        "dna": dna_cur,
        "watchlist_tn": watchlist_tn,
        "n_trades": n_tr,
        "n_win": n_win,
        "win_rate": win_rate,
        "pnl_12m_eur": pnl_12m,
        "capitale_iniziale_sim": cap_slot,
        "capitale_finale_sim": capitale_finale_sim,
        "rendimento_sim_pct": rendimento_sim_pct,
        "commissione_sim": comm_ord,
        "best_trade_eur": round(best_tr, 2),
        "colpi_35": colpi_35,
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
            df_c = _calcola_indicatori_cavallo(raw)
            if df_c is not None:
                out[tks[0]] = df_c
        else:
            lvl0 = set(raw.columns.get_level_values(0)) if isinstance(raw.columns, pd.MultiIndex) else set()
            for tk in tks:
                if tk in lvl0:
                    df_c = _calcola_indicatori_cavallo(raw[tk])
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


def esegui_giro_stalla_eod(stato_raw, data_rif_iso=None, forza=False, info_fn=None, opt_fn=None, ohlc_precaricati=None):
    """
    Esegue un giro EOD completo della Stalla Cavalli Pazzi € 1.500:
    1) Scarica in batch tutti i cavalli della Scuderia + posizioni aperte + SPY + ^VIX;
    2) Aggiorna Stop / Break-Even / TP 50% (+35%) / Trailing in chiusura (SMA10 o -20%) sulle posizioni aperte;
    3) Se SPY non è ROSSO e ci sono slot liberi (< 3) e cassa >= € 450, sceglie il miglior cavallo
       (max 1 per tema) che soddisfa V5 Super-Spark e apre uno slot virtuale da € 500;
    4) Aggiorna la Rampa di Lancio live e ritorna (nuovo_stato, eventi, modificato).
    """
    stato = normalizza_stato_stalla(stato_raw)
    scuderia = dict(stato["scuderia"])
    aperte = dict(stato["posizioni_aperte"])
    oggi_iso = data_rif_iso or _now_italia().strftime("%Y-%m-%d")

    tks_tutti = sorted(set(list(scuderia.keys()) + list(aperte.keys()) + ["SPY", "^VIX"]))
    ohlc_map = dict(ohlc_precaricati) if isinstance(ohlc_precaricati, dict) else {}
    mancanti = [t for t in tks_tutti if t not in ohlc_map]
    if mancanti:
        # 8 mesi (~165 sedute) per avere sempre la finestra completa 120gg del DNA a bocce ferme
        ohlc_map.update(_scarica_batch_scuderia(mancanti, period="8mo"))

    spy_ok, spy_stato = _valuta_spy_non_rosso(ohlc_map)
    eventi = []
    modificato = False

    # Se oggi è già stato eseguito il giro EOD (e non forzato), aggiorna comunque i prezzi live della Rampa
    gia_eseguito_oggi = (str(stato.get("ultima_data_eod") or "") == oggi_iso) and (not forza)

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

            if not bool(p.get("half_done")):
                # Fase 1: Stop iniziale DNA (-S) o Break-Even +1% intraday
                if lo <= float(p["stop_price"]):
                    exit_p = float(p["stop_price"])
                    motivo = "Pareggio +1%" if p.get("be_done") else f"Stop DNA -{dna_s*100:.1f}%"
                    chiusa = True
                else:
                    if (not p.get("be_done")) and hi >= entry_p * (1.0 + be_trig):
                        p["be_done"] = True
                        p["stop_price"] = round(max(float(p["stop_price"]), entry_p * 1.01), 4)
                        eventi.append({
                            "tipo": "BE",
                            "ticker": tk,
                            "tema": p.get("tema", ""),
                            "prezzo": round(c, 2),
                            "stop": round(p["stop_price"], 2),
                            "motivo": f"Raggiunto +{be_trig*100:.1f}% (DNA) → Stop alzato a Pareggio (+1%)",
                        })
                        modificato = True
                    if hi >= entry_p * (1.0 + tp50_trig):
                        # Fase 2 attivata: incassa 50% subito a +2.0×S (DNA)
                        tp_p = round(entry_p * (1.0 + tp50_trig), 4)
                        q_h = float(p["qty"]) * 0.5
                        inv_h = float(p["investito_eur"]) * 0.5
                        incasso_lordo = q_h * tp_p
                        gain_lordo = incasso_lordo - inv_h - COMMISSIONE_TR_EUR
                        stato["commissioni_tot"] = round(float(stato["commissioni_tot"]) + COMMISSIONE_TR_EUR, 2)
                        tasse = 0.0
                        if gain_lordo > 0:
                            usa_mv = min(float(stato["pool_minusvalenze"]), gain_lordo)
                            stato["pool_minusvalenze"] = round(float(stato["pool_minusvalenze"]) - usa_mv, 2)
                            tasse = round((gain_lordo - usa_mv) * ALIQUOTA_TASSE, 2)
                            stato["tasse_pagate_tot"] = round(float(stato["tasse_pagate_tot"]) + tasse, 2)
                        stato["cassa_eur"] = round(float(stato["cassa_eur"]) + incasso_lordo - COMMISSIONE_TR_EUR - tasse, 2)
                        p["qty"] = round(float(p["qty"]) - q_h, 6)
                        p["investito_eur"] = round(float(p["investito_eur"]) - inv_h, 2)
                        p["half_done"] = True
                        p["be_done"] = True
                        p["half_netto_eur"] = round(gain_lordo - tasse, 2)
                        p["stop_price"] = round(max(entry_p * 1.01, float(p["max_close"]) * (1.0 - trail_pct)), 4)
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
                trail_c = round(max(entry_p * 1.01, float(p["max_close"]) * (1.0 - trail_pct)), 4)
                p["stop_price"] = trail_c
                if c < sma20 or c <= trail_c:
                    exit_p = c
                    motivo = "Trailing Chiusura (< SMA 20)" if c < sma20 else f"Trailing Chiusura (-{trail_pct*100:.1f}% DNA)"
                    chiusa = True

            if chiusa:
                incasso_lordo = float(p["qty"]) * exit_p
                gain_lordo = incasso_lordo - float(p["investito_eur"]) - COMMISSIONE_TR_EUR
                stato["commissioni_tot"] = round(float(stato["commissioni_tot"]) + COMMISSIONE_TR_EUR, 2)
                tasse = 0.0
                if gain_lordo > 0:
                    usa_mv = min(float(stato["pool_minusvalenze"]), gain_lordo)
                    stato["pool_minusvalenze"] = round(float(stato["pool_minusvalenze"]) - usa_mv, 2)
                    tasse = round((gain_lordo - usa_mv) * ALIQUOTA_TASSE, 2)
                    stato["tasse_pagate_tot"] = round(float(stato["tasse_pagate_tot"]) + tasse, 2)
                elif gain_lordo < 0:
                    stato["pool_minusvalenze"] = round(float(stato["pool_minusvalenze"]) + abs(gain_lordo), 2)
                stato["cassa_eur"] = round(float(stato["cassa_eur"]) + incasso_lordo - COMMISSIONE_TR_EUR - tasse, 2)
                pnl_tot_netto = round(float(p.get("half_netto_eur") or 0.0) + (gain_lordo - tasse), 2)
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
        # Scarica Short/Opzioni solo per chi è in posizione o vicino/sopra il trigger (zero spreco Yahoo!)
        if trig or (tk in aperte) or (c > sma10 and vol_r >= 1.4 and chg >= 3.0):
            short_p, opt_rat, opt_st = _scarica_short_e_opzioni_light(tk, info_fn=info_fn, opt_fn=opt_fn)

        score_c = calcola_punteggio_cavallo(vol_r, chg, short_pct=short_p, opt_stato=opt_st)

        if tk in aperte:
            stato_lbl = "🐎 IN CORSA"
        elif pausa_anno:
            stato_lbl = f"⏸️ Pausa ({corse_anno_map.get(tk, 0)}/{MAX_CORSE_ANNO_CAVALLO} anno)"
        elif trig and (tema in temi_attivi):
            stato_lbl = "🔒 Tema Occupato"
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
            "Opzioni": f"🟢 {opt_rat:.1f}×" if (opt_st == "RIALZISTA" and opt_rat) else (f"🔴 {opt_rat:.1f}×" if (opt_st == "DIFESA" and opt_rat) else "—"),
            "Score": score_c,
            "Stato": stato_lbl,
            "_trig": bool(trig and not pausa_anno),
        })

        if trig and (not pausa_anno) and (tk not in aperte) and (tema not in temi_attivi):
            candidati_buy.append((score_c, tk, tema, c, chg, vol_r, rsi, short_p, opt_st, s_dna_r, be_r, tp50_r, trail_r))

    # 3) Apertura nuovi slot virtuali se consentito (SPY non ROSSO, slot < 3, cassa >= $ 850)
    if (not gia_eseguito_oggi) and spy_ok and candidati_buy:
        candidati_buy.sort(reverse=True)
        for score_c, tk, tema, entry_p, chg, vol_r, rsi, short_p, opt_st, s_dna_r, be_r, tp50_r, trail_r in candidati_buy:
            if len(aperte) >= MAX_SLOT_STALLA or float(stato["cassa_eur"]) < 850.0:
                break
            if tema in temi_attivi:
                continue
            taglia = round(min(TAGLIA_SLOT_USD, float(stato["cassa_eur"]) - COMMISSIONE_ORDINE_USD), 2)
            if taglia < 800.0:
                break
            stato["cassa_eur"] = round(float(stato["cassa_eur"]) - taglia - COMMISSIONE_ORDINE_USD, 2)
            stato["commissioni_tot"] = round(float(stato["commissioni_tot"]) + COMMISSIONE_ORDINE_USD, 2)
            stop_init = round(entry_p * (1.0 - s_dna_r), 4)
            aperte[tk] = {
                "ticker": tk,
                "tema": tema,
                "data_ingresso": oggi_iso,
                "entry_price": round(entry_p, 4),
                "prezzo_attuale": round(entry_p, 2),
                "max_close": round(entry_p, 4),
                "stop_price": stop_init,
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
            }
            temi_attivi.add(tema)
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
    for t in (trades or []):
        net_val = float(t.get("Netto $", t.get("Netto €", 0.0)) or 0.0)
        tot_netto += net_val
        p_in = t.get("Prezzo In $")
        p_out = t.get("Prezzo Out $")
        righe.append({
            "Entrata": str(t.get("Entrata", "")),
            "Prezzo In $": f"{float(p_in):.2f}" if p_in is not None else "",
            "Uscita": str(t.get("Uscita", "")),
            "Prezzo Out $": f"{float(p_out):.2f}" if p_out is not None else "",
            "Esito": str(t.get("Esito", "")),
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


def _genera_grafico_simulazione_12m(res_chk, height=490):
    """
    Crea un grafico Plotly interattivo isolato (allineato allo stile e allo zoom di MATRIX):
    Prezzo Close + SMA 10 + SMA 20 + marker BUY / TP50 / Uscite, pan fluido, selettori 1M/3M/6M/1A/Tutto.
    """
    try:
        import plotly.graph_objects as go
    except Exception:
        return None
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
            name="SMA 10 (Ingresso)",
            line=dict(color="#F59E0B", width=1.2, dash="dot"),
            hovertemplate="SMA 10: $%{y:.2f}<extra></extra>",
        )
    )
    if sma20:
        fig.add_trace(
            go.Scatter(
                x=dates,
                y=sma20,
                mode="lines",
                name="SMA 20 (Trailing 2ª metà)",
                line=dict(color="#A78BFA", width=1.5, dash="dash"),
                hovertemplate="SMA 20: $%{y:.2f}<extra></extra>",
            )
        )

    evs = res_chk.get("eventi_grafico") or []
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
                text=[e["testo"] for e in sub_e],
                marker=dict(symbol=sym, size=sz, color=col_fill, line=dict(color=col_line, width=1.5)),
                hovertemplate="<b>%{text}</b><br>Data: %{x}<extra></extra>",
            )
        )

    cap_in = float(res_chk.get("capitale_iniziale_sim") or TAGLIA_SLOT_USD)
    cap_f = float(res_chk.get("capitale_finale_sim") or (cap_in + float(res_chk.get("pnl_12m_eur") or 0.0)))
    pnl_f = float(res_chk.get("pnl_12m_eur") or 0.0)
    pct_f = float(res_chk.get("rendimento_sim_pct") or 0.0)
    dna_d = res_chk.get("dna") or {}
    dna_tit = f" • 🧬 DNA -{dna_d['s_pct']:.1f}%" if dna_d.get("s_pct") else ""
    fig.update_layout(
        title=dict(
            text=f"🧪 Simulazione 12 Mesi — {res_chk['ticker']}{dna_tit} ($ {cap_in:,.0f} → $ {cap_f:,.2f} | {pnl_f:+.2f}$ / {pct_f:+.1f}%)",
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
        if st.button("🧪 Palestra € 1.000", use_container_width=True, key="btn_cp_pal"):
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
        if st.button("⚡ Scansiona Stalla Ora", type="primary", use_container_width=True, key="btn_cp_run_now"):
            with st.spinner("Scansiono la Scuderia Cavalli Pazzi (V5 Super-Spark)..."):
                nuovo_s, evs, _ = esegui_giro_stalla_eod(
                    stato,
                    forza=False,
                    info_fn=info_fn,
                    opt_fn=opt_fn,
                )
                st.session_state["cavalli_pazzi_stato"] = nuovo_s
                salva_fn(CAVALLI_TRACKER_FILE, nuovo_s)
            if evs:
                st.toast(f"🐎 {len(evs)} nuovi eventi registrati nella Stalla!", icon="🔥")
            else:
                st.toast("🐎 Rampa di Lancio aggiornata!", icon="✅")
            st.rerun()

    # Intestazione Stalla
    agg_s = stato.get("aggiornato_il") or "Mai"
    spy_s = (stato.get("radar_eod") or {}).get("spy_stato") or "N/D"
    st.markdown(
        f"<div style='background:#131722; border:1px solid #334155; border-left:5px solid #F59E0B; "
        f"border-radius:12px; padding:1.0rem 1.25rem; margin:0.55rem 0 0.85rem 0;'>"
        f"<div style='font-size:1.30rem; font-weight:800; color:#F8FAFC;'>🐎 Stalla Virtuale — Cavalli Pazzi $ 3.000 (Fineco USD)</div>"
        f"<div style='font-size:0.84rem; color:#CBD5E1; margin-top:4px;'>"
        f"Regola <b>V5 Super-Spark + 🧬 DNA Totale (120gg)</b> (3 × $ 1.000 • Fineco $ 2,95 • max 1/tema • max 2 corse/anno • Entrata +0.55S / Stop -S / BE +1.2S / TP 50% +2.0S + Trail SMA20) "
        f"&nbsp;|&nbsp; SPY: <b>{spy_s}</b> &nbsp;|&nbsp; 🕒 <b>{agg_s}</b></div></div>",
        unsafe_allow_html=True,
    )

    # 4 KPI card grandi
    val_tot, val_ap, gain_e, gain_p, wr = calcola_valore_totale_stalla(stato)
    col_g = "#4ADE80" if gain_e >= 0 else "#F87171"
    n_ap = len(stato["posizioni_aperte"])
    n_ch = len(stato["storico_chiusi"])
    k1, k2, k3, k4 = st.columns(4)
    with k1:
        st.markdown(
            f"<div class='cp-kpi' style='border-top:4px solid #F59E0B;'>"
            f"<div class='cp-lbl'>🐎 Valore Totale Stalla</div>"
            f"<div class='cp-val'>$ {val_tot:,.2f}</div>"
            f"<div class='cp-sub'>Partenza: $ {stato['capitale_iniziale']:,.2f}</div></div>",
            unsafe_allow_html=True,
        )
    with k2:
        st.markdown(
            f"<div class='cp-kpi' style='border-top:4px solid #38BDF8;'>"
            f"<div class='cp-lbl'>💵 Cassa Libera USD</div>"
            f"<div class='cp-val' style='color:#38BDF8;'>$ {stato['cassa_eur']:,.2f}</div>"
            f"<div class='cp-sub'>Investiti: $ {val_ap:,.2f}</div></div>",
            unsafe_allow_html=True,
        )
    with k3:
        st.markdown(
            f"<div class='cp-kpi' style='border-top:4px solid #A78BFA;'>"
            f"<div class='cp-lbl'>🔥 Slot Occupati</div>"
            f"<div class='cp-val'>{n_ap} / {MAX_SLOT_STALLA}</div>"
            f"<div class='cp-sub'>{len(stato['scuderia'])} cavalli in Scuderia (5 temi)</div></div>",
            unsafe_allow_html=True,
        )
    with k4:
        st.markdown(
            f"<div class='cp-kpi' style='border-top:4px solid {col_g};'>"
            f"<div class='cp-lbl'>💵 Gain Netto &amp; Win Rate</div>"
            f"<div class='cp-val' style='color:{col_g};'>$ {gain_e:+,.2f} ({gain_p:+.1f}%)</div>"
            f"<div class='cp-sub'>{n_ch} chiusi (Win {wr:.0f}%) • Tasse $ {stato['tasse_pagate_tot']:.2f}</div></div>",
            unsafe_allow_html=True,
        )

    # ==========================================================================
    # BOX 1: 🧪 CHECK CAVALLO PAZZO — DOPPIO SEMAFORO 12 MESI + DNA (120GG)
    # ==========================================================================
    with st.expander("🧪 Check Cavallo Pazzo — Doppio Semaforo & DNA 12 Mesi (prima di aggiungerlo)", expanded=True):
        st.caption(
            "Digita qualsiasi ticker USA per testarlo con la regola **V5 Super-Spark + 🧬 Stop & Gain DNA (120gg)**. "
            "Ottieni subito il **Doppio Semaforo**: compatibilità per la **🐎 Stalla Cavalli Pazzi** e qualità dei bilanci per la **📋 Watchlist Tom Nash**."
        )
        cc1, cc2, cc3 = st.columns([1.4, 1.3, 1.1])
        with cc1:
            tk_chk = st.text_input("Ticker da verificare (es. LAES, QS, QBTS, SMR):", key="inp_cp_check_tk").strip().upper()
        with cc2:
            tema_chk = st.selectbox("Tema di destinazione:", TEMI_DISPONIBILI, key="sel_cp_check_tema")
        with cc3:
            st.markdown("<div style='height:28px;'></div>", unsafe_allow_html=True)
            avvia_chk = st.button("🔍 Verifica Cavallo (12m)", type="primary", use_container_width=True, key="btn_cp_run_check")

        if avvia_chk and tk_chk:
            with st.spinner(f"Test storico 12 mesi V5 Super-Spark su {tk_chk}..."):
                st.session_state["_cp_last_check"] = valuta_semaforo_cavallo_12m(tk_chk, info_fn=info_fn, opt_fn=opt_fn)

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
                cap_in_s = float(res_chk.get("capitale_iniziale_sim") or TAGLIA_SLOT_EUR)
                pnl_s = float(res_chk.get("pnl_12m_eur") or 0.0)
                cap_fin_s = float(res_chk.get("capitale_finale_sim") or (cap_in_s + pnl_s))
                pct_s = float(res_chk.get("rendimento_sim_pct") or ((pnl_s / cap_in_s) * 100.0))
                col_cap_s = "#4ADE80" if pnl_s > 0 else ("#F87171" if pnl_s < 0 else "#E2E8F0")
                esito_tasca_lbl = "in tasca" if pnl_s >= 0 else "rimasti"
                dna_i = res_chk.get("dna") or {"entry_pct": 8.2, "s_pct": 15.0, "be_pct": 18.0, "tp50_pct": 30.0, "trail_pct": 16.5}
                en_dna_p = float(dna_i.get("entry_pct") or round(float(dna_i.get("s_pct") or 15.0) * DNA_MOLT_ENTRY, 1))
                wtn = res_chk.get("watchlist_tn") or {}
                w_sem = str(wtn.get("semaforo") or "GIALLO").upper()
                w_bg = "#052E16" if w_sem == "VERDE" else ("#422006" if w_sem == "GIALLO" else "#450A0A")
                w_bd = "#22C55E" if w_sem == "VERDE" else ("#F59E0B" if w_sem == "GIALLO" else "#EF4444")
                w_tx = "#86EFAC" if w_sem == "VERDE" else ("#FDE68A" if w_sem == "GIALLO" else "#FCA5A5")
                st.markdown(
                    f"<div style='background:{bg_s}; border:1px solid {bd_s}; border-left:5px solid {bd_s}; "
                    f"border-radius:10px; padding:0.85rem 1.0rem; margin:0.5rem 0 0.45rem 0;'>"
                    f"<div style='font-size:1.05rem; font-weight:800; color:{tx_s};'>🐎 {res_chk['ticker']} — {res_chk['badge']}</div>"
                    f"<div style='font-family:JetBrains Mono,monospace; font-size:0.98rem; font-weight:800; color:{col_cap_s}; "
                    f"margin-top:6px; background:rgba(15,23,42,0.55); display:inline-block; padding:4px 10px; border-radius:8px; border:1px solid {bd_s};'>"
                    f"💵 Simulazione $ {cap_in_s:,.2f} (12m): $ {cap_in_s:,.2f} → $ {cap_fin_s:,.2f} {esito_tasca_lbl} "
                    f"(Netto $ {pnl_s:+,.2f} | {pct_s:+.1f}%)</div>"
                    f"<div style='font-size:0.83rem; color:#E0F2FE; margin-top:7px; background:rgba(15,23,42,0.50); "
                    f"padding:5px 10px; border-radius:8px; border:1px solid #334155;'>"
                    f"🧬 <b>DNA Totale 120gg</b>: Entrata <b>+{en_dna_p:.1f}%</b> &nbsp;•&nbsp; Stop <b>-{dna_i['s_pct']:.1f}%</b> &nbsp;•&nbsp; "
                    f"Pareggio <b>+{dna_i['be_pct']:.1f}%</b> &nbsp;•&nbsp; "
                    f"Incasso 50% <b>+{dna_i['tp50_pct']:.1f}%</b> &nbsp;•&nbsp; "
                    f"Trail <b>SMA20 / -{dna_i['trail_pct']:.1f}%</b></div>"
                    f"<div style='font-size:0.86rem; color:#F8FAFC; margin-top:6px;'>{res_chk['motivo']}</div>"
                    f"<div style='font-size:0.82rem; color:#CBD5E1; margin-top:5px;'>"
                    f"Oggi ({og['data']}): <b>${og['close']:.2f}</b> ({og['chg_pct']:+.1f}%) • SMA10: <b>${og['sma10'] or 0:.2f}</b> • "
                    f"Vol 10gg: <b>{og['vol_ratio']:.2f}×</b> • RSI: <b>{og['rsi']:.1f}</b> • "
                    f"🩳 Short: <b>{sh_txt}</b> • Opzioni: <b>{opt_txt}</b></div></div>"
                    f"<div style='background:{w_bg}; border:1px solid {w_bd}; border-left:5px solid {w_bd}; "
                    f"border-radius:10px; padding:0.65rem 1.0rem; margin:0 0 0.55rem 0;'>"
                    f"<div style='font-size:0.93rem; font-weight:800; color:{w_tx};'>📋 {wtn.get('badge', 'Watchlist Tom Nash')}</div>"
                    f"<div style='font-size:0.83rem; color:#F1F5F9; margin-top:3px;'>{wtn.get('motivo', '')}</div></div>",
                    unsafe_allow_html=True,
                )
                if res_chk["trades"]:
                    st.dataframe(
                        _costruisci_tabella_cavalli_con_totale(res_chk["trades"]),
                        use_container_width=True,
                        hide_index=True,
                    )
                # Grafico interattivo isolato della simulazione sulla carta (zoom e schermo intero allineati a MATRIX)
                with st.expander(f"📈 Grafico Simulazione 12 Mesi — {res_chk['ticker']} (Acquisti & Vendite sulla carta)", expanded=False):
                    fig_sim = _genera_grafico_simulazione_12m(res_chk)
                    if fig_sim is not None:
                        if st.button("⛶ Schermo Intero", key=f"btn_cp_chk_full_{res_chk['ticker']}"):
                            st.session_state["sim_full_cfg"] = {
                                "tipo": "cavalli",
                                "res": res_chk,
                                "titolo": f"🐎 Simulazione 12 Mesi — {res_chk['ticker']}",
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

    # ==========================================================================
    # BOX 2: 🐎 POSIZIONI APERTE NELLA STALLA (MAX 3 SLOT)
    # ==========================================================================
    st.markdown("#### 🐎 Cavalli in Corsa (Posizioni Aperte)")
    aperte_map = stato["posizioni_aperte"]
    if aperte_map:
        cols_ap = st.columns(min(3, len(aperte_map)))
        for idx_a, (tk_a, pa) in enumerate(aperte_map.items()):
            with cols_ap[idx_a % len(cols_ap)]:
                en_p = float(pa["entry_price"])
                pr_a = float(pa.get("prezzo_attuale") or en_p)
                dna_s_a = float(pa.get("dna_s") or 0.12)
                be_a = float(pa.get("be_trig_pct") or 0.20)
                tp50_a = float(pa.get("tp50_trig_pct") or 0.35)
                st_p = float(pa.get("stop_price") or (en_p * (1.0 - dna_s_a)))
                pnl_pct_a = ((pr_a / en_p) - 1.0) * 100.0 if en_p > 0 else 0.0
                val_a = float(pa["qty"]) * pr_a
                pnl_eur_a = float(pa.get("half_netto_eur") or 0.0) + (val_a - float(pa["investito_eur"]))
                col_a = "#4ADE80" if pnl_eur_a >= 0 else "#F87171"
                fase_tag = (
                    "🚀 FASE 2 (50% incassato • Trailing Chiusura SMA20 / DNA)"
                    if pa.get("half_done")
                    else (
                        "🛡️ Pareggio attivo (+1%)"
                        if pa.get("be_done")
                        else f"🎯 Fase 1 (🧬 DNA -{dna_s_a*100:.1f}% • BE +{be_a*100:.1f}% • TP50 +{tp50_a*100:.1f}%)"
                    )
                )
                st.markdown(
                    f"<div style='background:#131722; border:1px solid #334155; border-left:5px solid {col_a}; "
                    f"border-radius:10px; padding:0.9rem 1.0rem; margin-bottom:0.5rem;'>"
                    f"<div style='display:flex; justify-content:space-between; align-items:center;'>"
                    f"<b style='font-size:1.15rem; color:#F8FAFC;'>{tk_a}</b>"
                    f"<span style='font-size:0.78rem; background:#1E293B; color:#FDE68A; padding:2px 8px; border-radius:999px;'>{pa.get('tema','')}</span></div>"
                    f"<div style='font-size:0.82rem; color:#94A3B8; margin-top:4px;'>Entrata {pa.get('data_ingresso','')} a <b>${en_p:.2f}</b> • Oggi <b>${pr_a:.2f}</b></div>"
                    f"<div style='font-family:JetBrains Mono,monospace; font-size:1.15rem; font-weight:800; color:{col_a}; margin-top:6px;'>"
                    f"$ {pnl_eur_a:+.2f} ({pnl_pct_a:+.1f}%)</div>"
                    f"<div style='font-size:0.79rem; color:#CBD5E1; margin-top:5px;'>{fase_tag}<br>"
                    f"🛑 Stop attivo: <b style='color:#38BDF8;'>${st_p:.2f}</b> • Valore residuo: <b>$ {val_a:.2f}</b></div></div>",
                    unsafe_allow_html=True,
                )
    else:
        st.info("🐴 Nessun cavallo in corsa oggi: cassa al 100% pronta ad agganciare il prossimo Super-Spark DNA (+0.55×DNA e Vol ≥ 2.2×)!")

    # ==========================================================================
    # BOX 3: 🚀 RAMPA DI LANCIO SCUDERIA (IN EXPANDER APRIBILE/CHIUDIBILE)
    # ==========================================================================
    rampa_list = (stato.get("radar_eod") or {}).get("rampa_lancio") or []
    _n_spark_r = sum(1 for _x in rampa_list if "SUPER-SPARK" in str(_x.get("Stato") or "").upper())
    _n_caldi_r = sum(1 for _x in rampa_list if "SCALDA" in str(_x.get("Stato") or "").upper())
    _lbl_rampa_exp = (
        f"🚀 Rampa di Lancio Scuderia ({len(rampa_list)} cavalli"
        + (f" • 🟢 {_n_spark_r} Super-Spark" if _n_spark_r > 0 else "")
        + (f" • 🟡 {_n_caldi_r} si scaldano" if _n_caldi_r > 0 else "")
        + ")"
    )
    with st.expander(_lbl_rampa_exp, expanded=False):
        if rampa_list:
            df_r = pd.DataFrame(rampa_list)
            st.dataframe(
                df_r,
                use_container_width=True,
                hide_index=True,
                height=min(460, max(180, 42 + 35 * len(df_r))),
            )
        else:
            st.info("Clicca **⚡ Scansiona Stalla Ora** in alto a destra per popolare subito la Rampa di Lancio live!")

    # ==========================================================================
    # BOX 3B: 📈 SIMULATORE 12 MESI SINGOLO CAVALLO (STILE PALESTRA — SEMPLICE!)
    # ==========================================================================
    with st.expander("📈 Simulatore 12 Mesi Singolo Cavallo (Grafico Entrata DNA / TP 50% / Trail SMA 20)", expanded=False):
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
                options=[2.95, 12.95],
                format_func=lambda x: "$ 2,95 (Conto Trading)" if x < 5.0 else "$ 12,95 (Conto Corrente)",
                key="sel_cp_sim_singolo_comm",
            )
        if st.button("🚀 Calcola Simulazione 12 Mesi", type="primary", key="btn_cp_sim_singolo_run"):
            with st.spinner(f"Simulo gli ultimi 12 mesi di {tk_sim_cp} (V5 Super-Spark + 🧬 DNA)..."):
                st.session_state["_cp_last_sim_singolo"] = valuta_semaforo_cavallo_12m(
                    tk_sim_cp,
                    budget_sim=bud_sim_cp,
                    commissione_sim=comm_sim_cp,
                    salta_fondamentali=True,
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
                dna_c = sim_c.get("dna") or {}
                s_c = float(dna_c.get("s_pct") or 15.0)
                en_c = float(dna_c.get("entry_pct") or round(s_c * DNA_MOLT_ENTRY, 1))
                comm_c = float(sim_c.get("commissione_sim") or COMMISSIONE_ORDINE_USD)
                c_hd1, c_hd2 = st.columns([3.2, 1.0])
                with c_hd1:
                    st.markdown(
                        f"**{sim_c['ticker']}** (🧬 **DNA attuale {s_c:.1f}%** • Entrata `+{en_c:.1f}%` • Comm. `${comm_c:.2f}`): "
                        f"`$ {cap_in_c:,.0f} → $ {cap_fin_c:,.2f}` (**$ {pnl_c:+,.2f} / {pct_c:+.1f}%**) • "
                        f"Corse: **{sim_c['n_trades']}** • Win Rate: **{sim_c['win_rate']:.0f}%**"
                    )
                with c_hd2:
                    if st.button("⛶ Schermo Intero", use_container_width=True, key="btn_cp_sim_singolo_full"):
                        st.session_state["sim_full_cfg"] = {
                            "tipo": "cavalli",
                            "res": sim_c,
                            "titolo": f"🐎 Simulazione 12 Mesi — {sim_c['ticker']}",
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
                    st.info(f"ℹ️ Negli ultimi 12 mesi **{sim_c['ticker']}** non ha acceso nessun Super-Spark DNA (+{en_c:.1f}% e Vol ≥ 2.2×).")

    # ==========================================================================
    # BOX 4 & 5: STORICO OPERAZIONI + GESTIONE SCUDERIA / RESET
    # ==========================================================================
    with st.expander(f"📋 Storico Operazioni Chiuse ({len(stato['storico_chiusi'])}) & Fiscalità 26%", expanded=False):
        if stato["storico_chiusi"]:
            df_st = pd.DataFrame(stato["storico_chiusi"])
            st.dataframe(df_st, use_container_width=True, hide_index=True)
        else:
            st.info("Nessuna operazione ancora chiusa nella Stalla.")
        st.caption(
            f"🏛️ Tasse 26% pagate: **$ {stato['tasse_pagate_tot']:.2f}** • "
            f"💸 Commissioni Fineco ($ 2,95): **$ {stato['commissioni_tot']:.2f}** • "
            f"📊 Pool Minusvalenze: **$ {stato['pool_minusvalenze']:.2f}**"
        )

    with st.expander(f"⚙️ Gestione Scuderia ({len(stato['scuderia'])} titoli) & Reset Virtuale $ 3.000", expanded=False):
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
            st.caption("⚠️ Ripristina la Stalla virtuale a **$ 3.000** puliti (3 × $ 1.000 Fineco USD, mantiene la tua Scuderia):")
            if st.button("🔄 Reset Stalla a $ 3.000", use_container_width=True, key="btn_cp_reset_1500"):
                sc_keep = dict(stato["scuderia"])
                nuovo_res = stato_iniziale_stalla(CAPITALE_INIZIALE_STALLA)
                nuovo_res["scuderia"] = sc_keep
                st.session_state["cavalli_pazzi_stato"] = nuovo_res
                salva_fn(CAVALLI_TRACKER_FILE, nuovo_res)
                st.toast("🔄 Stalla resettata a $ 3.000!", icon="🐎")
                st.rerun()
