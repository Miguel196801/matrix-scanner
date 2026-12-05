# -*- coding: utf-8 -*-
"""
================================================================================
STALLA VIRTUALE "🐎 CAVALLI PAZZI € 1.500" — REGOLA V5 SUPER-SPARK IBRIDA
================================================================================
Modulo autonomo e leggero (usabile sia da scanner.py in Streamlit sia da
monitor_telegram.py headless su GitHub Actions alle 21:37 IT).

Regole validate su backtest reale Anno 2026 (18 cavalli, 01/01 -> 04/12):
- Budget virtuale separato: € 1.500 (max 3 slot × € 500, max 1 titolo per tema).
- Ingresso V5 Super-Spark (solo grafico + conferma opzionale Opzioni/Short):
    1) Regime mercato SPY non ROSSO (VIX <= 32)
    2) Close > SMA 10
    3) Strappo giornaliero >= +8.0%
    4) Volumi oggi >= 2.20x media ultimi 10 giorni precedenti
    5) RSI(14) tra 40 e 75, e in salita rispetto a 3 sedute fa
- Uscita Ibrida:
    * Fase 1 (protezione capitale fino a +35%):
        - Stop iniziale -12% intraday (taglia le perdite a max ~€61)
        - A +20% (High) -> Stop sale a Pareggio (+1% sopra ingresso) intraday
    * Fase 2 (corsa libera dopo +35%):
        - A +35% (High) -> Incassa 50% (con 1€ comm. TR e fiscalità 26% + minusvalenze)
        - Sulla 2ª metà -> Trailing SOLO IN CHIUSURA (Close < SMA 10 oppure -20% dal max Close)
- Check Semaforo Storico 12 Mesi (valuta_semaforo_cavallo_12m):
    * Verifica in 1 secondo se un titolo candidato è in equilibrio con la regola V5
      prima di promuoverlo nella Scuderia.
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
CAPITALE_INIZIALE_STALLA = 1500.0
TAGLIA_SLOT_EUR = 500.0
MAX_SLOT_STALLA = 3
COMMISSIONE_TR_EUR = 1.0
ALIQUOTA_TASSE = 0.26

# 5 Temi fissi (max 1 cavallo per tema in portafoglio virtuale)
TEMI_DISPONIBILI = [
    "Quantum",
    "Energia / Nucleare",
    "Droni / Spazio",
    "AI / Data Center",
    "Batterie / Next-Gen",
]

# Scuderia iniziale (testata 2026 — modificabile da Fabio col Check Semaforo 12 Mesi)
SCUDERIA_DEFAULT = {
    "LAES": "Quantum",
    "IONQ": "Quantum",
    "RGTI": "Quantum",
    "QBTS": "Quantum",
    "BE":   "Energia / Nucleare",
    "PLUG": "Energia / Nucleare",
    "OKLO": "Energia / Nucleare",
    "AMSC": "Energia / Nucleare",
    "RKLB": "Droni / Spazio",
    "ONDS": "Droni / Spazio",
    "ASTS": "Droni / Spazio",
    "KTOS": "Droni / Spazio",
    "SMCI": "AI / Data Center",
    "APLD": "AI / Data Center",
    "CRDO": "AI / Data Center",
    "NBIS": "AI / Data Center",
    "SOUN": "AI / Data Center",
    "BBAI": "AI / Data Center",
    "EOSE": "Batterie / Next-Gen",
    "HIMS": "Batterie / Next-Gen",
    "JOBY": "Batterie / Next-Gen",
}


def _now_italia():
    try:
        return datetime.now(ZoneInfo("Europe/Rome"))
    except Exception:
        return datetime.now()


def stato_iniziale_stalla(capitale=CAPITALE_INIZIALE_STALLA):
    """Restituisce lo stato JSON pulito della Stalla Cavalli Pazzi € 1.500."""
    return {
        "versione": 1,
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
    """Garantisce che tutte le chiavi attese esistano nel dizionario della Stalla."""
    base = stato_iniziale_stalla()
    if not isinstance(raw, dict):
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
    """Calcola SMA 10, Vol Ratio 10gg precedenti, Chg %, RSI 14 e RSI 3gg fa su un DataFrame OHLCV."""
    if df_in is None or df_in.empty or len(df_in) < 20:
        return None
    df = df_in.dropna(subset=["Open", "High", "Low", "Close", "Volume"]).copy()
    if len(df) < 20:
        return None
    if getattr(df.index, "tz", None) is not None:
        df.index = df.index.tz_localize(None)
    df["SMA10"] = df["Close"].rolling(10).mean()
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
    return df


def _verifica_trigger_riga(row):
    """
    Regola esatta V5 Super-Spark (validata 2026):
      Close > SMA10  AND  Oggi >= +8.0%  AND  Vol >= 2.20x (10gg)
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
        return (
            float(row["Close"]) > float(row["SMA10"])
            and float(row["CHG_PCT"]) >= 8.0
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


def _scarica_short_e_opzioni_light(ticker, info_fn=None, opt_fn=None):
    """
    Recupera in modo non bloccante Short % of Float e Call/Put OI opzioni (se disponibili).
    Restituisce (short_pct_float_0_100, opt_ratio_oi, opt_stato).
    """
    tk_u = str(ticker or "").strip().upper()
    short_pct = None
    opt_ratio = None
    opt_stato = "N/D"
    try:
        inf = info_fn(tk_u) if callable(info_fn) else (yf.Ticker(tk_u).info if yf is not None else {})
        if isinstance(inf, dict):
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
    return short_pct, opt_ratio, opt_stato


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


def valuta_semaforo_cavallo_12m(ticker, info_fn=None, opt_fn=None):
    """
    Check Semaforo Storico 12 Mesi per qualificare un titolo prima di aggiungerlo alla Scuderia.
    Simula fedelmente la regola V5 Super-Spark Ibrida (slot € 500, comm. € 1 TR, tasse 26%)
    sugli ultimi 12 mesi reali del titolo e restituisce:
      - semaforo: 'VERDE' | 'GIALLO' | 'ROSSO'
      - badge, motivo, metriche, trades, stato_oggi, short_pct, opt_ratio, opt_stato.
    """
    tk_u = str(ticker or "").strip().upper()
    if not tk_u:
        return {"ok": False, "errore": "Inserisci un ticker valido."}
    df = _scarica_ohlc_singolo(tk_u, period="15mo")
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

    for dt, row in sub.iterrows():
        c, hi, lo = float(row["Close"]), float(row["High"]), float(row["Low"])
        sma10 = float(row["SMA10"]) if pd.notna(row["SMA10"]) else c
        dt_iso = dt.strftime("%Y-%m-%d")
        if pos is None:
            if _verifica_trigger_riga(row):
                pos = {
                    "entry_dt": dt, "entry_p": c, "max_close": c,
                    "stop_p": c * 0.88, "be_done": False, "half_done": False,
                    "half_netto": 0.0, "qty": TAGLIA_SLOT_EUR / c, "inv": TAGLIA_SLOT_EUR,
                }
                eventi_grafico.append({
                    "data": dt_iso,
                    "prezzo": round(c, 3),
                    "tipo": "BUY",
                    "testo": f"BUY ${c:.2f} ({dt.strftime('%d/%m')}) • Vol {float(row['VOL_RATIO']):.1f}x • +{float(row['CHG_PCT']):.1f}%",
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
                    motivo = "Pareggio +1%" if pos["be_done"] else "Stop -12%"
                    chiusa = True
                else:
                    if (not pos["be_done"]) and hi >= pos["entry_p"] * 1.20:
                        pos["be_done"] = True
                        pos["stop_p"] = max(pos["stop_p"], pos["entry_p"] * 1.01)
                    if hi >= pos["entry_p"] * 1.35:
                        tp_p = pos["entry_p"] * 1.35
                        q_h = pos["qty"] * 0.5
                        gain_l = (q_h * tp_p) - (pos["inv"] * 0.5) - COMMISSIONE_TR_EUR
                        tasse = 0.0
                        if gain_l > 0:
                            usa_mv = min(pool_mv, gain_l)
                            pool_mv -= usa_mv
                            tasse = (gain_l - usa_mv) * ALIQUOTA_TASSE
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
                            "testo": f"TP 50% (+35%) ${tp_p:.2f} • Incassati € {pos['half_netto']:+.2f}",
                        })
            else:
                trail_c = max(pos["entry_p"] * 1.01, pos["max_close"] * 0.80)
                if c < sma10 or c <= trail_c:
                    exit_p = c
                    motivo = "TP+SMA10" if c < sma10 else "TP+Trail20%"
                    chiusa = True

            if chiusa:
                gain_l = (pos["qty"] * exit_p) - pos["inv"] - (COMMISSIONE_TR_EUR * (1 if pos["half_done"] else 2))
                tasse = 0.0
                if gain_l > 0:
                    usa_mv = min(pool_mv, gain_l)
                    pool_mv -= usa_mv
                    tasse = (gain_l - usa_mv) * ALIQUOTA_TASSE
                elif gain_l < 0:
                    pool_mv += abs(gain_l)
                pnl_tot = round(pos["half_netto"] + (gain_l - tasse), 2)
                trades.append({
                    "Entrata": pos["entry_dt"].strftime("%Y-%m-%d"),
                    "Prezzo In $": round(pos["entry_p"], 2),
                    "Uscita": dt_iso,
                    "Prezzo Out $": round(exit_p, 2),
                    "Esito": motivo,
                    "Netto €": pnl_tot,
                })
                eventi_grafico.append({
                    "data": dt_iso,
                    "prezzo": round(exit_p, 3),
                    "tipo": "BE" if "Pareggio" in motivo else ("SELL_WIN" if pnl_tot > 0 else "SELL_LOSS"),
                    "testo": f"{motivo} ${exit_p:.2f} • Netto € {pnl_tot:+.2f}",
                })
                pos = None

    if pos is not None:
        last_c = float(sub["Close"].iloc[-1])
        pnl_op = round(pos["half_netto"] + ((pos["qty"] * last_c) - pos["inv"] - COMMISSIONE_TR_EUR), 2)
        trades.append({
            "Entrata": pos["entry_dt"].strftime("%Y-%m-%d"),
            "Prezzo In $": round(pos["entry_p"], 2),
            "Uscita": "APERTO",
            "Prezzo Out $": round(last_c, 2),
            "Esito": "In corsa (TP 50%)" if pos["half_done"] else "In corsa",
            "Netto €": pnl_op,
        })

    pnl_12m = round(sum(t["Netto €"] for t in trades), 2)
    n_tr = len(trades)
    n_win = sum(1 for t in trades if t["Netto €"] > 0)
    win_rate = round((n_win / n_tr) * 100.0, 0) if n_tr > 0 else 0.0
    best_tr = max((t["Netto €"] for t in trades), default=0.0)

    # Stato tecnico odierno
    last_r = df.iloc[-1]
    trig_oggi = _verifica_trigger_riga(last_r)
    short_pct, opt_ratio, opt_stato = _scarica_short_e_opzioni_light(tk_u, info_fn=info_fn, opt_fn=opt_fn)

    # Verdetto Semaforo di Equilibrio Storico 12 Mesi
    if dv_20 < 3_000_000:
        sem = "ROSSO"
        badge = "🔴 SEMAFORO ROSSO — Troppo Illiquido"
        motivo = f"Scambi medi 20gg troppo bassi (${dv_20/1e6:.1f}M/giorno < $3M): alto rischio di spread e manipolazione."
    elif (pnl_12m > 0.0 and n_tr >= 1) or (colpi_35 >= 1 and pnl_12m >= -30.0):
        sem = "VERDE"
        badge = "🟢 SEMAFORO VERDE — Cavallo Compatibile"
        motivo = (
            f"Negli ultimi 12 mesi ha risposto bene alla regola V5: {n_tr} operazioni, "
            f"Win Rate {win_rate:.0f}%, P&L netto € {pnl_12m:+.2f} (miglior colpo € {best_tr:+.2f})."
        )
    elif n_tr == 0:
        sem = "GIALLO"
        badge = "🟡 SEMAFORO GIALLO — Nessun Super-Spark (12m)"
        motivo = "Negli ultimi 12 mesi non ha mai acceso la fiammata (+8% e Vol >= 2.2x): titolo probabilmente troppo calmo per questa Stalla."
    elif pnl_12m >= -65.0 and n_win >= 1:
        sem = "GIALLO"
        badge = "🟡 SEMAFORO GIALLO — Da Osservare"
        motivo = f"Storico in sostanziale equilibrio ({n_tr} trade, P&L € {pnl_12m:+.2f}): richiede attenzione extra e conferma Opzioni Call."
    else:
        sem = "ROSSO"
        badge = "🔴 SEMAFORO ROSSO — Non Adatto alla Regola"
        motivo = (
            f"Storico 12 mesi negativo ({n_tr} trade, Win Rate {win_rate:.0f}%, P&L € {pnl_12m:+.2f}): "
            f"tende a fare finte partenze e colpire lo stop. Meglio scartarlo!"
        )

    # Serie leggera per il grafico simulazione 12 mesi isolato (zero chiamate API extra)
    serie_grafico = {
        "date": [d.strftime("%Y-%m-%d") for d in sub.index],
        "close": [round(float(x), 3) for x in sub["Close"]],
        "sma10": [round(float(x), 3) if pd.notna(x) else None for x in sub["SMA10"]],
    }
    capitale_finale_500 = round(TAGLIA_SLOT_EUR + pnl_12m, 2)
    rendimento_500_pct = round((pnl_12m / TAGLIA_SLOT_EUR) * 100.0, 1) if TAGLIA_SLOT_EUR > 0 else 0.0

    return {
        "ok": True,
        "ticker": tk_u,
        "semaforo": sem,
        "badge": badge,
        "motivo": motivo,
        "n_trades": n_tr,
        "n_win": n_win,
        "win_rate": win_rate,
        "pnl_12m_eur": pnl_12m,
        "capitale_iniziale_sim": TAGLIA_SLOT_EUR,
        "capitale_finale_sim": capitale_finale_500,
        "rendimento_sim_pct": rendimento_500_pct,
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


def _scarica_batch_scuderia(tickers_list, period="3mo"):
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
        ohlc_map.update(_scarica_batch_scuderia(mancanti, period="3mo"))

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
        p["prezzo_attuale"] = round(c, 2)
        p["sma10_attuale"] = round(sma10, 2)
        if c > float(p.get("max_close") or 0.0):
            p["max_close"] = round(c, 4)

        if not gia_eseguito_oggi:
            chiusa = False
            exit_p = c
            motivo = ""
            entry_p = float(p["entry_price"])

            if not bool(p.get("half_done")):
                # Fase 1: Stop iniziale -12% o Break-Even +1% intraday
                if lo <= float(p["stop_price"]):
                    exit_p = float(p["stop_price"])
                    motivo = "Pareggio +1%" if p.get("be_done") else "Stop Loss -12%"
                    chiusa = True
                else:
                    if (not p.get("be_done")) and hi >= entry_p * 1.20:
                        p["be_done"] = True
                        p["stop_price"] = round(max(float(p["stop_price"]), entry_p * 1.01), 4)
                        eventi.append({
                            "tipo": "BE",
                            "ticker": tk,
                            "tema": p.get("tema", ""),
                            "prezzo": round(c, 2),
                            "stop": round(p["stop_price"], 2),
                            "motivo": "Raggiunto +20% → Stop alzato a Pareggio (+1%)",
                        })
                        modificato = True
                    if hi >= entry_p * 1.35:
                        # Fase 2 attivata: incassa 50% subito a +35%
                        tp_p = round(entry_p * 1.35, 4)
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
                        p["stop_price"] = round(max(entry_p * 1.01, float(p["max_close"]) * 0.80), 4)
                        eventi.append({
                            "tipo": "TP50",
                            "ticker": tk,
                            "tema": p.get("tema", ""),
                            "prezzo": round(tp_p, 2),
                            "netto_eur": p["half_netto_eur"],
                            "motivo": "Raggiunto +35% → Incassata metà posizione, 2ª metà libera in Trailing Chiusura",
                        })
                        modificato = True
            else:
                # Fase 2 (2ª metà): Trailing SOLO IN CHIUSURA (Close < SMA 10 oppure -20% dal max Close)
                trail_c = round(max(entry_p * 1.01, float(p["max_close"]) * 0.80), 4)
                p["stop_price"] = trail_c
                if c < sma10 or c <= trail_c:
                    exit_p = c
                    motivo = "Trailing Chiusura (< SMA 10)" if c < sma10 else "Trailing Chiusura (-20% dal max)"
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
        trig = _verifica_trigger_riga(r)

        short_p = None
        opt_st = "N/D"
        opt_rat = None
        # Scarica Short/Opzioni solo per chi è in posizione o vicino/sopra il trigger (zero spreco Yahoo!)
        if trig or (tk in aperte) or (c > sma10 and vol_r >= 1.4 and chg >= 3.0):
            short_p, opt_rat, opt_st = _scarica_short_e_opzioni_light(tk, info_fn=info_fn, opt_fn=opt_fn)

        score_c = calcola_punteggio_cavallo(vol_r, chg, short_pct=short_p, opt_stato=opt_st)

        if tk in aperte:
            stato_lbl = "🐎 IN CORSA"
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
            "vs SMA10 %": dist_sma10,
            "Vol 10gg": vol_r,
            "RSI": rsi,
            "Short %": short_p,
            "Opzioni": f"🟢 {opt_rat:.1f}×" if (opt_st == "RIALZISTA" and opt_rat) else (f"🔴 {opt_rat:.1f}×" if (opt_st == "DIFESA" and opt_rat) else "—"),
            "Score": score_c,
            "Stato": stato_lbl,
            "_trig": bool(trig),
        })

        if trig and (tk not in aperte) and (tema not in temi_attivi):
            candidati_buy.append((score_c, tk, tema, c, chg, vol_r, rsi, short_p, opt_st))

    # 3) Apertura nuovi slot virtuali se consentito (SPY non ROSSO, slot < 3, cassa >= 450 €)
    if (not gia_eseguito_oggi) and spy_ok and candidati_buy:
        candidati_buy.sort(reverse=True)
        for score_c, tk, tema, entry_p, chg, vol_r, rsi, short_p, opt_st in candidati_buy:
            if len(aperte) >= MAX_SLOT_STALLA or float(stato["cassa_eur"]) < 450.0:
                break
            if tema in temi_attivi:
                continue
            taglia = round(min(TAGLIA_SLOT_EUR, float(stato["cassa_eur"]) - COMMISSIONE_TR_EUR), 2)
            if taglia < 400.0:
                break
            stato["cassa_eur"] = round(float(stato["cassa_eur"]) - taglia - COMMISSIONE_TR_EUR, 2)
            stato["commissioni_tot"] = round(float(stato["commissioni_tot"]) + COMMISSIONE_TR_EUR, 2)
            stop_init = round(entry_p * 0.88, 4)
            aperte[tk] = {
                "ticker": tk,
                "tema": tema,
                "data_ingresso": oggi_iso,
                "entry_price": round(entry_p, 4),
                "prezzo_attuale": round(entry_p, 2),
                "max_close": round(entry_p, 4),
                "stop_price": stop_init,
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

def _genera_grafico_simulazione_12m(res_chk):
    """
    Crea un grafico Plotly interattivo isolato (solo per la simulazione 12 mesi sulla carta,
    senza toccare i grafici reali del portafoglio): Prezzo Close + SMA 10 + marker BUY / TP50 / Uscite.
    """
    try:
        import plotly.graph_objects as go
    except Exception:
        return None
    sg = res_chk.get("serie_grafico") or {}
    dates = sg.get("date") or []
    closes = sg.get("close") or []
    sma10 = sg.get("sma10") or []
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
            name="SMA 10",
            line=dict(color="#F59E0B", width=1.4, dash="dot"),
            hovertemplate="SMA 10: $%{y:.2f}<extra></extra>",
        )
    )

    evs = res_chk.get("eventi_grafico") or []
    gruppi = [
        ("BUY", "🟢 Entrata Virtuale (BUY)", "triangle-up", "#22C55E", "#052E16", 13),
        ("TP50", "💎 Incasso 50% (+35%)", "diamond", "#FACC15", "#422006", 11),
        ("BE", "🛡️ Uscita Pareggio (+1%)", "triangle-down", "#38BDF8", "#082F49", 12),
        ("SELL_WIN", "✅ Uscita Gain (Trailing)", "triangle-down", "#4ADE80", "#052E16", 13),
        ("SELL_LOSS", "🛑 Stop Loss (-12%)", "triangle-down", "#EF4444", "#450A0A", 13),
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

    cap_f = float(res_chk.get("capitale_finale_sim") or (TAGLIA_SLOT_EUR + float(res_chk.get("pnl_12m_eur") or 0.0)))
    pnl_f = float(res_chk.get("pnl_12m_eur") or 0.0)
    pct_f = float(res_chk.get("rendimento_sim_pct") or 0.0)
    fig.update_layout(
        title=dict(
            text=f"🧪 Simulazione Sulla Carta 12 Mesi — {res_chk['ticker']} (€ 500 → € {cap_f:,.2f} | {pnl_f:+.2f}€ / {pct_f:+.1f}%)",
            font=dict(size=13, color="#F8FAFC"),
        ),
        height=390,
        template="plotly_dark",
        paper_bgcolor="#131722",
        plot_bgcolor="#0B0E11",
        hovermode="x unified",
        margin=dict(l=14, r=14, t=46, b=14),
        yaxis_title="Prezzo ($)",
        legend=dict(orientation="h", yanchor="bottom", y=-0.24, xanchor="center", x=0.5, font=dict(size=11)),
    )
    return fig


def render_pagina_cavalli_pazzi(
    st,
    carica_fn,
    salva_fn,
    pull_github_fn=None,
    info_fn=None,
    opt_fn=None,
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
        f"<div style='font-size:1.30rem; font-weight:800; color:#F8FAFC;'>🐎 Stalla Virtuale — Cavalli Pazzi € 1.500</div>"
        f"<div style='font-size:0.84rem; color:#CBD5E1; margin-top:4px;'>"
        f"Regola <b>V5 Super-Spark Ibrida</b> (3 × € 500 • max 1 per tema • Close &gt; SMA 10 • +8% • Vol ≥ 2.2× 10gg • RSI 40–75 ↑ • Stop -12% / BE +20% / TP 50% a +35% + Trailing Chiusura) "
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
            f"<div class='cp-val'>€ {val_tot:,.2f}</div>"
            f"<div class='cp-sub'>Partenza: € {stato['capitale_iniziale']:,.2f}</div></div>",
            unsafe_allow_html=True,
        )
    with k2:
        st.markdown(
            f"<div class='cp-kpi' style='border-top:4px solid #38BDF8;'>"
            f"<div class='cp-lbl'>💵 Cassa Libera</div>"
            f"<div class='cp-val' style='color:#38BDF8;'>€ {stato['cassa_eur']:,.2f}</div>"
            f"<div class='cp-sub'>Investiti: € {val_ap:,.2f}</div></div>",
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
            f"<div class='cp-lbl'>💶 Gain Netto &amp; Win Rate</div>"
            f"<div class='cp-val' style='color:{col_g};'>€ {gain_e:+,.2f} ({gain_p:+.1f}%)</div>"
            f"<div class='cp-sub'>{n_ch} chiusi (Win {wr:.0f}%) • Tasse € {stato['tasse_pagate_tot']:.2f}</div></div>",
            unsafe_allow_html=True,
        )

    # ==========================================================================
    # BOX 1: 🧪 CHECK CAVALLO PAZZO — SEMAFORO STORICO 12 MESI (QUALIFICAZIONE!)
    # ==========================================================================
    with st.expander("🧪 Check Cavallo Pazzo — Test Storico 12 Mesi (prima di aggiungerlo in Scuderia)", expanded=True):
        st.caption(
            "Digita qualsiasi ticker USA per verificare in 1 secondo se negli ultimi **12 mesi** "
            "ha rispettato in equilibrio la regola **V5 Super-Spark Ibrida**. Solo i titoli con **🟢 SEMAFORO VERDE** "
            "meritano di entrare stabilmente in Scuderia!"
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
                st.markdown(
                    f"<div style='background:{bg_s}; border:1px solid {bd_s}; border-left:5px solid {bd_s}; "
                    f"border-radius:10px; padding:0.85rem 1.0rem; margin:0.5rem 0;'>"
                    f"<div style='font-size:1.05rem; font-weight:800; color:{tx_s};'>{res_chk['ticker']} — {res_chk['badge']}</div>"
                    f"<div style='font-family:JetBrains Mono,monospace; font-size:0.98rem; font-weight:800; color:{col_cap_s}; "
                    f"margin-top:6px; background:rgba(15,23,42,0.55); display:inline-block; padding:4px 10px; border-radius:8px; border:1px solid {bd_s};'>"
                    f"💶 Simulazione € {cap_in_s:,.2f} (12m): € {cap_in_s:,.2f} → € {cap_fin_s:,.2f} {esito_tasca_lbl} "
                    f"(Netto € {pnl_s:+,.2f} | {pct_s:+.1f}%)</div>"
                    f"<div style='font-size:0.86rem; color:#F8FAFC; margin-top:6px;'>{res_chk['motivo']}</div>"
                    f"<div style='font-size:0.82rem; color:#CBD5E1; margin-top:5px;'>"
                    f"Oggi ({og['data']}): <b>${og['close']:.2f}</b> ({og['chg_pct']:+.1f}%) • SMA10: <b>${og['sma10'] or 0:.2f}</b> • "
                    f"Vol 10gg: <b>{og['vol_ratio']:.2f}×</b> • RSI: <b>{og['rsi']:.1f}</b> • "
                    f"🩳 Short: <b>{sh_txt}</b> • Opzioni: <b>{opt_txt}</b></div></div>",
                    unsafe_allow_html=True,
                )
                if res_chk["trades"]:
                    st.dataframe(
                        pd.DataFrame(res_chk["trades"]).style.format({
                            "Prezzo In $": "{:.2f}",
                            "Prezzo Out $": "{:.2f}",
                            "Netto €": "{:+.2f}",
                        }),
                        use_container_width=True,
                        hide_index=True,
                    )
                # Grafico interattivo isolato della simulazione sulla carta (zero impatto sui grafici reali!)
                with st.expander(f"📈 Grafico Simulazione 12 Mesi — {res_chk['ticker']} (Acquisti & Vendite sulla carta)", expanded=False):
                    fig_sim = _genera_grafico_simulazione_12m(res_chk)
                    if fig_sim is not None:
                        st.plotly_chart(fig_sim, use_container_width=True, config={"displayModeBar": False, "scrollZoom": True})
                        st.caption("🧪 Grafico isolato della sola simulazione 12 mesi (non modifica i tuoi grafici né il portafoglio reale). Passa col mouse sui triangoli per leggere data, motivo e netto €.")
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
                st_p = float(pa.get("stop_price") or (en_p * 0.88))
                pnl_pct_a = ((pr_a / en_p) - 1.0) * 100.0 if en_p > 0 else 0.0
                val_a = float(pa["qty"]) * pr_a
                pnl_eur_a = float(pa.get("half_netto_eur") or 0.0) + (val_a - float(pa["investito_eur"]))
                col_a = "#4ADE80" if pnl_eur_a >= 0 else "#F87171"
                fase_tag = "🚀 FASE 2 (50% incassato • Trailing Chiusura)" if pa.get("half_done") else ("🛡️ Pareggio attivo (+1%)" if pa.get("be_done") else "🎯 Fase 1 (Target +20% BE / +35% metà)")
                st.markdown(
                    f"<div style='background:#131722; border:1px solid #334155; border-left:5px solid {col_a}; "
                    f"border-radius:10px; padding:0.9rem 1.0rem; margin-bottom:0.5rem;'>"
                    f"<div style='display:flex; justify-content:space-between; align-items:center;'>"
                    f"<b style='font-size:1.15rem; color:#F8FAFC;'>{tk_a}</b>"
                    f"<span style='font-size:0.78rem; background:#1E293B; color:#FDE68A; padding:2px 8px; border-radius:999px;'>{pa.get('tema','')}</span></div>"
                    f"<div style='font-size:0.82rem; color:#94A3B8; margin-top:4px;'>Entrata {pa.get('data_ingresso','')} a <b>${en_p:.2f}</b> • Oggi <b>${pr_a:.2f}</b></div>"
                    f"<div style='font-family:JetBrains Mono,monospace; font-size:1.15rem; font-weight:800; color:{col_a}; margin-top:6px;'>"
                    f"€ {pnl_eur_a:+.2f} ({pnl_pct_a:+.1f}%)</div>"
                    f"<div style='font-size:0.79rem; color:#CBD5E1; margin-top:5px;'>{fase_tag}<br>"
                    f"🛑 Stop attivo: <b style='color:#38BDF8;'>${st_p:.2f}</b> • Valore residuo: <b>€ {val_a:.2f}</b></div></div>",
                    unsafe_allow_html=True,
                )
    else:
        st.info("🐴 Nessun cavallo in corsa oggi: cassa al 100% pronta ad agganciare il prossimo Super-Spark (+8% e Vol ≥ 2.2×)!")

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
    # BOX 4 & 5: STORICO OPERAZIONI + GESTIONE SCUDERIA / RESET
    # ==========================================================================
    with st.expander(f"📋 Storico Operazioni Chiuse ({len(stato['storico_chiusi'])}) & Fiscalità 26%", expanded=False):
        if stato["storico_chiusi"]:
            df_st = pd.DataFrame(stato["storico_chiusi"])
            st.dataframe(df_st, use_container_width=True, hide_index=True)
        else:
            st.info("Nessuna operazione ancora chiusa nella Stalla.")
        st.caption(
            f"🏛️ Tasse 26% pagate: **€ {stato['tasse_pagate_tot']:.2f}** • "
            f"💸 Commissioni TR: **€ {stato['commissioni_tot']:.2f}** • "
            f"📊 Pool Minusvalenze: **€ {stato['pool_minusvalenze']:.2f}**"
        )

    with st.expander(f"⚙️ Gestione Scuderia ({len(stato['scuderia'])} titoli) & Reset Virtuale € 1.500", expanded=False):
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
            st.caption("⚠️ Ripristina la Stalla virtuale a **€ 1.500** puliti (mantiene la tua Scuderia personalizzata):")
            if st.button("🔄 Reset Stalla a € 1.500", use_container_width=True, key="btn_cp_reset_1500"):
                sc_keep = dict(stato["scuderia"])
                nuovo_res = stato_iniziale_stalla(CAPITALE_INIZIALE_STALLA)
                nuovo_res["scuderia"] = sc_keep
                st.session_state["cavalli_pazzi_stato"] = nuovo_res
                salva_fn(CAVALLI_TRACKER_FILE, nuovo_res)
                st.toast("🔄 Stalla resettata a € 1.500!", icon="🐎")
                st.rerun()
