# -*- coding: utf-8 -*-
"""
Monitor Telegram Headless per MATRIX DVMS V6.1.3 PRO (GitHub Actions / Cron).
Standalone puro (zero dipendenze da Streamlit):
- Legge le credenziali esclusivamente da variabili d'ambiente (GitHub Secrets):
  TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID_FABIO, TELEGRAM_CHAT_ID_LISI, TELEGRAM_CHAT_ID_ALESSIA.
- Gestisce 3 alert identici al centesimo a regia_tracker.py / scanner.py:
  1) Protezione Profitti Spot (Pareggio T1 / Trailing Stop Adattivo T2: 2xATR14 + SMA 20)
  2) Traguardi Gain Spot (+35% / +50% / +70%, solo con netto >= € 100,00)
  3) Report Settimanale del Sabato (pattern_engine.py + Riconquista SMA 50/200 + Inverted H&S)
- Legge stato incrociato da regia_tracker*.json / shadow_regia.json / impostazioni*.json
  e scrive il proprio stato anti-spam SOLO su telegram_monitor_state.json (zero conflitti Cloud).
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import math
import os
import re
import sys
import time
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import requests
import yfinance as yf

# Directory radice del progetto (dove risiedono i JSON e pattern_engine.py)
BASE_DIR = Path(__file__).resolve().parent
STATE_FILE = BASE_DIR / "telegram_monitor_state.json"
STAFFETTA_TRACKER_FILE = BASE_DIR / "staffetta_tracker.json"
CAVALLI_TRACKER_FILE = BASE_DIR / "cavalli_pazzi_tracker.json"
VISION_CACHE_FILE = BASE_DIR / "vision_cache.json"

# Suffissi titoli quotati direttamente in EUR (nessuna conversione EUR/USD)
_SUFFISSI_EUR = (".DE", ".MI", ".PA", ".AS", ".BR", ".MC", ".LS", ".VI", ".F", ".SW")

# Soglia minima anti-briciole in Euro netti (allineata a scanner.py / regia_tracker.py)
SOGLIA_MIN_NETTO_GAIN = 100.0

# Profili Famiglia multi-utente sul repository GitHub
PROFILI_MONITOR = {
    "fabio": {
        "nome": "Fabio",
        "env_chat_id": "TELEGRAM_CHAT_ID_FABIO",
        "portafoglio": "portafoglio.json",
        "impostazioni": "impostazioni.json",
        "tracker": "regia_tracker.json",
        "tracker_legacy": "shadow_regia.json",
    },
    "lisi": {
        "nome": "Lisi",
        "env_chat_id": "TELEGRAM_CHAT_ID_LISI",
        "portafoglio": "portafoglio_lisi.json",
        "impostazioni": "impostazioni_lisi.json",
        "tracker": "regia_tracker_lisi.json",
        "tracker_legacy": None,
    },
    "alessia": {
        "nome": "Alessia",
        "env_chat_id": "TELEGRAM_CHAT_ID_ALESSIA",
        "portafoglio": "portafoglio_alessia.json",
        "impostazioni": "impostazioni_alessia.json",
        "tracker": "regia_tracker_alessia.json",
        "tracker_legacy": None,
    },
}


# ==============================================================================
# 1. FUSO ORARIO ITALIANO & CALENDARIO FESTIVITÀ / ORARI RIDOTTI NYSE / NASDAQ
# ==============================================================================

def _now_italia():
    """Restituisce l'ora attuale nel fuso italiano (Europe/Rome, ora solare/legale automatica)."""
    return datetime.now(ZoneInfo("Europe/Rome"))


def _calcola_pasqua_gregoriana(anno):
    """Algoritmo di Gauss/Meeus per calcolare la domenica di Pasqua gregoriana."""
    a = anno % 19
    b = anno // 100
    c = anno % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    mese = (h + l - 7 * m + 114) // 31
    giorno = ((h + l - 7 * m + 114) % 31) + 1
    return date(anno, mese, giorno)


def _nth_weekday_of_month(anno, mese, weekday, n):
    """Restituisce l'n-esimo giorno della settimana (0=Lun..6=Dom) nel mese indicato."""
    primo = date(anno, mese, 1)
    delta = (weekday - primo.weekday()) % 7
    return primo + timedelta(days=delta + (n - 1) * 7)


def _last_weekday_of_month(anno, mese, weekday):
    """Restituisce l'ultimo giorno della settimana (0=Lun..6=Dom) nel mese indicato."""
    succ = date(anno + 1, 1, 1) if mese == 12 else date(anno, mese + 1, 1)
    ultimo = succ - timedelta(days=1)
    delta = (ultimo.weekday() - weekday) % 7
    return ultimo - timedelta(days=delta)


def _osservanza_nyse(data_fissa):
    """Regola di osservanza NYSE: sabato -> venerdì precedente, domenica -> lunedì successivo."""
    if data_fissa.weekday() == 5:
        return data_fissa - timedelta(days=1)
    if data_fissa.weekday() == 6:
        return data_fissa + timedelta(days=1)
    return data_fissa


def _get_calendario_nyse_anno(anno):
    """Restituisce (chiusure: dict[date, str], orari_ridotti: dict[date, str]) NYSE/Nasdaq per l'anno."""
    chiusure = {}
    orari_ridotti = {}

    capodanno = _osservanza_nyse(date(anno, 1, 1))
    if capodanno.year == anno:
        chiusure[capodanno] = "Capodanno"
    capodanno_next = _osservanza_nyse(date(anno + 1, 1, 1))
    if capodanno_next.year == anno:
        chiusure[capodanno_next] = "Capodanno (osservato)"

    chiusure[_nth_weekday_of_month(anno, 1, 0, 3)] = "Martin Luther King Jr. Day"
    chiusure[_nth_weekday_of_month(anno, 2, 0, 3)] = "Presidents' Day"
    chiusure[_calcola_pasqua_gregoriana(anno) - timedelta(days=2)] = "Venerdì Santo / Good Friday"
    chiusure[_last_weekday_of_month(anno, 5, 0)] = "Memorial Day"
    chiusure[_osservanza_nyse(date(anno, 6, 19))] = "Juneteenth"
    chiusure[_osservanza_nyse(date(anno, 7, 4))] = "Independence Day"
    chiusure[_nth_weekday_of_month(anno, 9, 0, 1)] = "Labor Day"
    thanksgiving = _nth_weekday_of_month(anno, 11, 3, 4)
    chiusure[thanksgiving] = "Thanksgiving Day"
    chiusure[_osservanza_nyse(date(anno, 12, 25))] = "Natale / Christmas Day"

    # 3 giornate a chiusura anticipata alle 19:00 italiane (13:00 ET)
    black_friday = thanksgiving + timedelta(days=1)
    if black_friday.weekday() < 5 and black_friday not in chiusure:
        orari_ridotti[black_friday] = "Black Friday"
    vig_luglio = date(anno, 7, 3)
    if vig_luglio.weekday() < 5 and vig_luglio not in chiusure:
        orari_ridotti[vig_luglio] = "Vigilia Independence Day"
    vig_natale = date(anno, 12, 24)
    if vig_natale.weekday() < 5 and vig_natale not in chiusure:
        orari_ridotti[vig_natale] = "Vigilia di Natale"

    return chiusure, orari_ridotti


# ==============================================================================
# 2. UTILITÀ I/O JSON & INVIO TELEGRAM
# ==============================================================================

def _carica_json(path_rel, default):
    fp = BASE_DIR / path_rel
    if not fp.exists():
        return default
    try:
        return json.loads(fp.read_text(encoding="utf-8"))
    except Exception:
        return default


def _salva_stato(state_dict):
    STATE_FILE.write_text(
        json.dumps(state_dict, indent=4, ensure_ascii=False, sort_keys=True),
        encoding="utf-8",
    )


def _invia_telegram(bot_token, chat_id, messaggio):
    """Invia un messaggio HTML su Telegram con timeout breve; non solleva mai eccezioni."""
    if not bot_token or not chat_id or not str(messaggio or "").strip():
        return False
    try:
        url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
        payload = {
            "chat_id": str(chat_id).strip(),
            "text": str(messaggio),
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        resp = requests.post(url, json=payload, timeout=8)
        if resp.status_code == 200:
            return True
        print(f"[TELEGRAM] HTTP {resp.status_code} su invio messaggio.", file=sys.stderr)
        return False
    except Exception as exc:
        print(f"[TELEGRAM] Errore rete: {exc}", file=sys.stderr)
        return False


def _eur_it(val):
    return f"€ {float(val or 0.0):,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")


# ==============================================================================
# 3. LOGICA MATEMATICA IDENTICA A REGIA_TRACKER.PY (PAC/SPOT, T1, T2, ANTI-RUMORE)
# ==============================================================================

def _ripartizione_pac_spot(pos):
    """Restituisce (qta_pac, qta_spot) allineata a scanner.py / regia_tracker.py."""
    if not isinstance(pos, dict):
        return 0.0, 0.0
    q_tot = max(0.0, float(pos.get("Quantita", 0.0) or 0.0))
    if q_tot <= 0:
        return 0.0, 0.0
    if ("Quantita_PAC" in pos) or ("Quantita_Spot" in pos):
        q_pac = max(0.0, float(pos.get("Quantita_PAC", 0.0) or 0.0))
        q_spot = max(0.0, float(pos.get("Quantita_Spot", 0.0) or 0.0))
        somma = q_pac + q_spot
        if somma > 0 and abs(somma - q_tot) > 1e-4:
            q_pac = round(min(q_tot, q_pac * (q_tot / somma)), 6)
            q_spot = round(max(0.0, q_tot - q_pac), 6)
        return round(q_pac, 6), round(q_spot, 6)
    tipo_s = str(pos.get("Tipo", "Spot") or "Spot").strip().upper()
    if tipo_s == "PAC":
        return round(q_tot, 6), 0.0
    return 0.0, round(q_tot, 6)


def _fattore_cambio_ticker(tk, eurusd_rate):
    tk_u = str(tk or "").strip().upper()
    if any(tk_u.endswith(s) for s in _SUFFISSI_EUR):
        return 1.0
    return float(eurusd_rate or 1.12)


def _sl_merita_nuovo_avviso(sl_nuovo, sl_rif):
    """Filtro anti-rumore identico a regia_tracker.py: nuovo avviso solo se SL sale di >= +1% o +0,50 €."""
    s_new = float(sl_nuovo or 0.0)
    s_old = float(sl_rif or 0.0)
    if s_new <= 0:
        return False
    if s_old <= 0:
        return True
    if s_new <= s_old:
        return False
    return (s_new - s_old) >= max(0.50, s_old * 0.01)


def _calcola_sl_pct_da_ohlc(df_ohlc, fallback=0.08):
    """Calcola lo stop percentuale tecnico (4.5%..10.5%) dai dati OHLC."""
    try:
        if df_ohlc is None or df_ohlc.empty or len(df_ohlc) < 15:
            return fallback
        closes = df_ohlc["Close"].dropna()
        if len(closes) < 15:
            return fallback
        p_cur = float(closes.iloc[-1])
        if p_cur <= 0:
            return fallback
        sma20 = float(closes.rolling(20).mean().iloc[-1]) if len(closes) >= 20 else p_cur * 0.95
        atr14 = float((df_ohlc["High"] - df_ohlc["Low"]).tail(14).mean())
        sl_atr = p_cur - (2.0 * atr14)
        sl_sma = sma20 * 0.985
        candidati = [x for x in (sl_sma, sl_atr) if 0.895 * p_cur <= x <= 0.955 * p_cur]
        sl_nat = max(candidati) if candidati else max(p_cur * 0.895, min(p_cur * 0.955, sl_atr))
        return max(0.045, min(0.105, abs((sl_nat - p_cur) / p_cur)))
    except Exception:
        return fallback


def _calcola_trailing_stop_adattivo_grafico(df_ohlc, mx_eur, p_live_eur, pmc_eur, t1_eur, conv=1.0):
    """
    Replica al centesimo _calcola_trailing_stop_adattivo_grafico di regia_tracker.py:
    combina 2xATR14 (clampato -6%..-11% dal massimo) e SMA 20 x 0.985,
    lasciando almeno -5% di respiro dal prezzo attuale e pavimento >= max(PMC, T1).
    """
    mx = float(mx_eur or p_live_eur or pmc_eur or 0.0)
    pl = float(p_live_eur or mx or pmc_eur or 0.0)
    pmc = float(pmc_eur or 0.0)
    t1 = float(t1_eur or pmc)
    cv = float(conv or 1.0) if float(conv or 1.0) > 0 else 1.0

    dist_atr = 0.08
    sl_sma20 = None
    ha_dati_graf = False
    try:
        if df_ohlc is not None and not df_ohlc.empty and len(df_ohlc) >= 15:
            closes = df_ohlc["Close"].dropna()
            highs = df_ohlc["High"].dropna()
            lows = df_ohlc["Low"].dropna()
            if len(closes) >= 15 and len(highs) >= 14 and len(lows) >= 14:
                atr14_nat = float((highs - lows).tail(14).mean())
                mx_nat = max(float(highs.tail(60).max()), mx * cv)
                if mx_nat > 0 and atr14_nat > 0:
                    dist_atr = max(0.06, min(0.11, (2.0 * atr14_nat) / mx_nat))
                    ha_dati_graf = True
                if len(closes) >= 20:
                    sma20_nat = float(closes.rolling(20).mean().iloc[-1])
                    if sma20_nat > 0:
                        sl_sma20 = round((sma20_nat / cv) * 0.985, 2)
    except Exception:
        pass

    sl_atr = round(mx * (1.0 - dist_atr), 2)
    pavimento = round(max(pmc, t1), 2)
    if pavimento >= pl * 0.995:
        pavimento = pmc

    scelto_sma = False
    if sl_sma20 is not None and sl_sma20 >= pavimento:
        cand_alto = max(sl_atr, sl_sma20)
        cand_basso = min(sl_atr, sl_sma20)
        if cand_alto <= pl * 0.95:
            sl_fin = cand_alto
            scelto_sma = (cand_alto == sl_sma20 and abs(sl_sma20 - sl_atr) > 0.05)
        elif cand_basso <= pl * 0.95:
            sl_fin = cand_basso
            scelto_sma = (cand_basso == sl_sma20 and abs(sl_sma20 - sl_atr) > 0.05)
        else:
            sl_fin = round(max(pavimento, min(sl_atr, pl * 0.95)), 2)
    else:
        sl_fin = round(max(pavimento, sl_atr), 2)
        if sl_fin > pl * 0.95 and pavimento <= pl * 0.95:
            sl_fin = round(max(pavimento, pl * 0.95), 2)

    sl_fin = round(max(pmc, sl_fin), 2)
    if pl > 0 and sl_fin >= pl * 0.995:
        sl_fin = round(max(pmc, pl * 0.95), 2)

    dist_eff = round(((mx - sl_fin) / mx) * 100.0, 1) if mx > 0 else round(dist_atr * 100.0, 1)
    dist_eff = max(1.0, dist_eff)
    if scelto_sma:
        motivo = f"appoggiato sotto la media a 20 giorni (~-{dist_eff:.0f}% dal massimo)"
    elif ha_dati_graf:
        motivo = f"-{dist_eff:.0f}% dal massimo, calibrato sulla volatilità del titolo"
    else:
        motivo = f"-{dist_eff:.0f}% dal massimo raggiunto"
    return sl_fin, dist_eff, motivo


def _ripara_close_nan_da_1m(df, ticker, max_ultime=3):
    """
    Ripara eventuali candele daily recenti con Close = NaN (bug Yahoo Finance)
    recuperando l'ultimo Close intraday a 1 minuto dello stesso giorno.
    A costo zero (0 ms, nessuna chiamata di rete) se non ci sono NaN nelle ultime righe.
    """
    if df is None or not isinstance(df, pd.DataFrame) or df.empty or "Close" not in df.columns:
        return df
    try:
        coda = df.tail(max_ultime)
        righe_nan = [idx for idx, val in coda["Close"].items() if pd.isna(val)]
        if not righe_nan:
            return df
        tk_u = str(ticker or "").strip().upper()
        if not tk_u or tk_u == "EURUSD=X":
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


def _estrai_df_da_batch(raw_df, tk, multi_ticker):
    """Estrae in modo sicuro il DataFrame OHLC di un singolo ticker da yf.download()."""
    if raw_df is None or raw_df.empty:
        return pd.DataFrame()
    try:
        if multi_ticker and isinstance(raw_df.columns, pd.MultiIndex):
            if tk in raw_df.columns.get_level_values(0):
                sub = raw_df[tk].copy()
            elif tk in raw_df.columns.get_level_values(1):
                sub = raw_df.xs(tk, axis=1, level=1).copy()
            else:
                return pd.DataFrame()
        else:
            sub = raw_df.copy()
        cols = [c for c in ("Open", "High", "Low", "Close", "Volume") if c in sub.columns]
        if "Close" not in cols:
            return pd.DataFrame()
        sub_cols = sub[cols]
        if tk != "EURUSD=X":
            sub_cols = _ripara_close_nan_da_1m(sub_cols, tk)
        return sub_cols.dropna(subset=["Close"])
    except Exception:
        return pd.DataFrame()


def _scarica_batch_ohlc(tickers, period="3mo"):
    """Scarica in 1 solo batch i dati OHLC Daily + EURUSD=X per ridurre i tempi di esecuzione."""
    unici = sorted({str(t).strip().upper() for t in tickers if str(t).strip()})
    if not unici:
        return {}, 1.12
    tutti = list(dict.fromkeys(unici + ["EURUSD=X"]))
    try:
        raw = yf.download(
            tickers=tutti if len(tutti) > 1 else tutti[0],
            period=period,
            interval="1d",
            group_by="ticker",
            auto_adjust=False,
            progress=False,
            threads=True,
        )
    except Exception as exc:
        print(f"[YFINANCE] Errore download batch: {exc}", file=sys.stderr)
        return {}, 1.12

    multi = len(tutti) > 1
    eur_df = _estrai_df_da_batch(raw, "EURUSD=X", multi)
    eurusd = 1.12
    if not eur_df.empty:
        try:
            v_eur = float(eur_df["Close"].dropna().iloc[-1])
            if 0.70 <= v_eur <= 1.60:
                eurusd = round(v_eur, 4)
        except Exception:
            pass

    mappa = {}
    for tk in unici:
        df_tk = _estrai_df_da_batch(raw, tk, multi)
        if not df_tk.empty:
            mappa[tk] = df_tk
    return mappa, eurusd


# ==============================================================================
# 4. FORMATTAZIONE MESSAGGI TELEGRAM (IDENTICI A REGIA_TRACKER.PY / SCANNER.PY)
# ==============================================================================

def _formatta_msg_sl(nome_u, tk, tipo_prot, pnl_pct, max_eur, prezzo_eur, pmc_eur, sl_eur, mot_g, is_misto, q_spot):
    pnl_s = f"{pnl_pct:+.1f}%".replace(".", ",")
    dist_pct = ((sl_eur / prezzo_eur) - 1.0) * 100.0 if prezzo_eur > 0 else 0.0
    gain_bl_pct = ((sl_eur / pmc_eur) - 1.0) * 100.0 if pmc_eur > 0 else 0.0
    dist_s = f"{dist_pct:+.1f}%".replace(".", ",")
    gain_b_s = f"{gain_bl_pct:+.1f}%".replace(".", ",")
    saluto = f"Ciao {nome_u}, " if nome_u else ""
    if is_misto:
        q_lbl = f"{int(q_spot)}" if abs(q_spot - round(q_spot)) < 1e-4 else f"{q_spot:.2f}".replace(".", ",")
        nota_misto = f" sulle sole <b>{q_lbl} azioni Spot</b> (lascia intatto il tuo PAC)"
    else:
        nota_misto = ""

    if tipo_prot == "TRAILING":
        riga_imp = (
            f"📊 <b>Se scatta lo Stop:</b> <b>{dist_s}</b> rispetto al prezzo attuale ({_eur_it(prezzo_eur)}) → "
            f"blindato un guadagno di <b>{gain_b_s}</b> sul tuo prezzo di carico ({_eur_it(pmc_eur)})."
        )
        return (
            f"🏆 <b>MATRIX PRO — PROTEGGI IL PROFITTO ({tk})</b>\n"
            f"{saluto}<b>{tk}</b> è a <b>{pnl_s}</b> (massimo {_eur_it(max_eur)}): alziamo la rete di sicurezza calibrata sul grafico del titolo!\n\n"
            f"👉 <b>Trade Republic (30 secondi):</b>\n"
            f"Apri <b>{tk}</b> → Vendi → Ordine Stop → imposta il prezzo a <b>{_eur_it(sl_eur)}</b> ({mot_g}){nota_misto}.\n"
            f"{riga_imp}\n"
            f"Poi clicca <i>✅ Fatto, Stop Loss inserito</i> nell'app MATRIX."
        )
    riga_imp_p = (
        f"📊 <b>Se scatta lo Stop:</b> <b>{dist_s}</b> rispetto al prezzo attuale ({_eur_it(prezzo_eur)}) → "
        f"esci in <b>pareggio (0%)</b> senza perdere il capitale ({_eur_it(pmc_eur)})."
    )
    return (
        f"🛡️ <b>MATRIX PRO — METTI AL SICURO IL CAPITALE ({tk})</b>\n"
        f"{saluto}<b>{tk}</b> è in guadagno del <b>{pnl_s}</b>: è il momento di portarti al sicuro sul pareggio!\n\n"
        f"👉 <b>Trade Republic (30 secondi):</b>\n"
        f"Apri <b>{tk}</b> → Vendi → Ordine Stop → imposta il prezzo a <b>{_eur_it(sl_eur)}</b> (il tuo prezzo di carico){nota_misto}.\n"
        f"{riga_imp_p}\n"
        f"Poi clicca <i>✅ Fatto, Stop Loss inserito</i> nell'app MATRIX."
    )


def _formatta_msg_gain(nome_u, tk, pnl_pct, val_spot, gain_netto_tot, netto_50, netto_100, sl_prot, is_misto, q_spot, scaglione):
    pnl_s = f"{pnl_pct:+.1f}%".replace(".", ",")
    saluto = f"Ciao {nome_u}, " if nome_u else ""
    if is_misto:
        q_lbl = f"{int(q_spot)}" if abs(q_spot - round(q_spot)) < 1e-4 else f"{q_spot:.2f}".replace(".", ",")
        nota_q = f"sulla tua quota Spot (<b>{q_lbl} azioni</b>, lasciando intatto il PAC)"
    else:
        nota_q = "sulla tua posizione Spot"

    if scaglione >= 70:
        titolo = f"🚀 <b>MATRIX PRO — GAIN ECCEZIONALE ({tk} {pnl_s})</b>"
    elif scaglione >= 50:
        titolo = f"💰 <b>MATRIX PRO — TRAGUARDO +50% ({tk} {pnl_s})</b>"
    else:
        titolo = f"🎯 <b>MATRIX PRO — TRAGUARDO +35% ({tk} {pnl_s})</b>"

    return (
        f"{titolo}\n"
        f"{saluto}<b>{tk}</b> ha superato <b>+{scaglione}%</b> {nota_q}!\n\n"
        f"📊 <b>Valore attuale Spot:</b> {_eur_it(val_spot)} (guadagno netto stimato: <b>+{_eur_it(gain_netto_tot)}</b> dopo 26% tasse e € 1 TR)\n"
        f"• <b>Opzione 1 (Raccolto 50%):</b> incassi ~<b>{_eur_it(netto_50)} netti</b> e lasci correre l'altra metà gratis.\n"
        f"• <b>Opzione 2 (Chiudi 100%):</b> porti a casa ~<b>{_eur_it(netto_100)} netti</b> sul conto.\n"
        f"• <b>Opzione 3 (Lascia correre protetto):</b> mantieni lo Stop Loss di protezione su Trade Republic almeno a <b>{_eur_it(sl_prot)}</b>."
    )


# ==============================================================================
# 5. MODALITÀ INTRADAY (PROTEZIONE PROFITTI T1/T2 + GAIN SPOT >= € 100 NETTI)
# ==============================================================================

def _leggi_mappa_tracker_reale(prof):
    """Legge i record Portafoglio Reale attivi dal file regia_tracker*.json (con fallback shadow_regia.json)."""
    dati = _carica_json(prof["tracker"], None)
    if not isinstance(dati, list) and prof.get("tracker_legacy"):
        dati = _carica_json(prof["tracker_legacy"], [])
    if not isinstance(dati, list):
        return {}
    out = {}
    for r in dati:
        if not isinstance(r, dict):
            continue
        orig = str(r.get("Origine") or "").strip().upper()
        if orig in ("METODO SISTEMA", "METODO_SISTEMA", "SISTEMA"):
            continue
        if str(r.get("Stato") or "") != "Attivo":
            continue
        tk = str(r.get("Ticker") or "").strip().upper()
        if tk and tk not in out:
            out[tk] = r
    return out


def esegui_intraday(bot_token, state, profili_attivi):
    """Controlla Protezione Profitti Spot (T1/T2) e Gain Spot >= € 100 netti sui profili con chat_id."""
    portafogli = {}
    tutti_tks = []
    for u_key, (prof, _) in profili_attivi.items():
        port = _carica_json(prof["portafoglio"], [])
        if not isinstance(port, list):
            port = []
        portafogli[u_key] = port
        for pos in port:
            _, q_sp = _ripartizione_pac_spot(pos)
            tk = str(pos.get("Ticker") or "").strip().upper()
            if tk and q_sp > 1e-6:
                tutti_tks.append(tk)

    if not tutti_tks:
        print("[INTRADAY] Nessuna posizione Spot attiva sui profili configurati.")
        return False

    ohlc_map, eurusd = _scarica_batch_ohlc(tutti_tks, period="3mo")
    print(f"[INTRADAY] Scaricati {len(ohlc_map)}/{len(set(tutti_tks))} titoli Spot | EUR/USD={eurusd:.4f}")

    mod_state = False
    now_str = _now_italia().strftime("%Y-%m-%d %H:%M")

    for u_key, (prof, chat_id) in profili_attivi.items():
        u_state = state.setdefault(u_key, {})
        sl_not_map = u_state.setdefault("sl_notificato", {})
        gain_not_map = u_state.setdefault("gain_notificato", {})
        max_map = u_state.setdefault("max_price", {})
        tracker_map = _leggi_mappa_tracker_reale(prof)

        for pos in portafogli.get(u_key, []):
            tk = str(pos.get("Ticker") or "").strip().upper()
            q_pac, q_spot = _ripartizione_pac_spot(pos)
            if not tk or q_spot <= 1e-6:
                continue
            pmc = round(float(pos.get("Prezzo_Medio") or 0.0), 2)
            if pmc <= 0:
                continue
            df_ohlc = ohlc_map.get(tk)
            if df_ohlc is None or df_ohlc.empty:
                continue
            conv = _fattore_cambio_ticker(tk, eurusd)
            p_live = round(float(df_ohlc["Close"].dropna().iloc[-1]) / conv, 2)
            if p_live <= 0:
                continue

            rec_tr = tracker_map.get(tk) or {}
            dt_chk = str(rec_tr.get("Data_Check_SL") or rec_tr.get("Data_Ingresso") or pos.get("Data_Acquisto") or "")[:10]
            hi_eur = p_live
            if dt_chk and "High" in df_ohlc.columns:
                try:
                    sr = df_ohlc[df_ohlc.index.strftime("%Y-%m-%d") >= dt_chk]
                    if not sr.empty:
                        hi_eur = max(hi_eur, round(float(sr["High"].dropna().max()) / conv, 2))
                except Exception:
                    pass

            mx_r = round(max(
                pmc,
                p_live,
                hi_eur,
                float(rec_tr.get("Max_Price") or 0.0),
                float(max_map.get(tk) or 0.0),
            ), 2)

            sl_pct = _calcola_sl_pct_da_ohlc(df_ohlc, fallback=0.08)
            t1_r = float(rec_tr.get("T1") or round(pmc * (1.0 + 1.5 * sl_pct), 2))
            t2_r = float(rec_tr.get("Target") or round(pmc * (1.0 + 2.5 * sl_pct), 2))
            sl_conf_tr = float(rec_tr.get("SL_Confermato_TR") or 0.0)
            sl_not_prev = max(
                sl_conf_tr,
                float(rec_tr.get("SL_Notificato_Telegram") or 0.0),
                float(sl_not_map.get(tk) or 0.0),
            )
            pnl_pct = ((p_live / pmc) - 1.0) * 100.0
            is_misto = bool(q_pac > 1e-6)

            # 1) Controllo Protezione Profitti (T2 Trailing Adattivo / T1 Pareggio)
            tipo_prot = None
            sl_cand = 0.0
            mot_graf = ""
            if t2_r > 0 and mx_r >= t2_r and p_live > pmc * 1.02:
                sl_cand, _, mot_graf = _calcola_trailing_stop_adattivo_grafico(
                    df_ohlc=df_ohlc, mx_eur=mx_r, p_live_eur=p_live,
                    pmc_eur=pmc, t1_eur=t1_r, conv=conv,
                )
                tipo_prot = "TRAILING"
            elif t1_r > 0 and mx_r >= t1_r and p_live > pmc * 1.005:
                sl_cand = pmc
                mot_graf = "pareggio al prezzo di carico"
                tipo_prot = "PAREGGIO"

            if tipo_prot and sl_cand > 0 and p_live > sl_cand * 0.995 and _sl_merita_nuovo_avviso(sl_cand, sl_not_prev):
                msg_sl = _formatta_msg_sl(
                    nome_u=prof["nome"], tk=tk, tipo_prot=tipo_prot,
                    pnl_pct=pnl_pct, max_eur=mx_r, prezzo_eur=p_live,
                    pmc_eur=pmc, sl_eur=sl_cand, mot_g=mot_graf,
                    is_misto=is_misto, q_spot=q_spot,
                )
                if _invia_telegram(bot_token, chat_id, msg_sl):
                    sl_not_map[tk] = round(sl_cand, 2)
                    max_map[tk] = mx_r
                    u_state["ultimo_aggiornamento"] = now_str
                    mod_state = True
                    print(f"[INTRADAY] Push {tipo_prot} inviato -> {u_key}:{tk} SL=€{sl_cand:.2f}")

            # 2) Controllo Traguardi Gain Spot (+35% / +50% / +70%) con soglia anti-briciole >= € 100 netti
            scaglione = 70 if pnl_pct >= 70.0 else (50 if pnl_pct >= 50.0 else (35 if pnl_pct >= 35.0 else 0))
            gain_prev = max(int(rec_tr.get("Gain_Notificato_Telegram") or 0), int(gain_not_map.get(tk) or 0))
            if scaglione > 0 and scaglione > gain_prev:
                val_spot = round(q_spot * p_live, 2)
                carico_spot = round(q_spot * pmc, 2)
                gain_lordo = max(0.0, val_spot - carico_spot)
                tasse_tot = gain_lordo * 0.26
                gain_netto_tot = round(max(0.0, gain_lordo - tasse_tot - 1.0), 2)
                netto_100 = round(max(0.0, val_spot - tasse_tot - 1.0), 2)
                netto_50 = round(max(0.0, (val_spot * 0.5) - (gain_lordo * 0.5 * 0.26) - 1.0), 2)
                if netto_50 >= SOGLIA_MIN_NETTO_GAIN or netto_100 >= SOGLIA_MIN_NETTO_GAIN:
                    sl_prot = round(max(pmc, sl_cand if sl_cand > 0 else float(rec_tr.get("Stop_Loss") or pmc)), 2)
                    if sl_prot >= p_live * 0.995:
                        sl_prot = round(max(pmc, p_live * 0.94), 2)
                    msg_g = _formatta_msg_gain(
                        nome_u=prof["nome"], tk=tk, pnl_pct=pnl_pct,
                        val_spot=val_spot, gain_netto_tot=gain_netto_tot,
                        netto_50=netto_50, netto_100=netto_100, sl_prot=sl_prot,
                        is_misto=is_misto, q_spot=q_spot, scaglione=scaglione,
                    )
                    if _invia_telegram(bot_token, chat_id, msg_g):
                        gain_not_map[tk] = scaglione
                        u_state["ultimo_aggiornamento"] = now_str
                        mod_state = True
                        print(f"[INTRADAY] Push GAIN +{scaglione}% inviato -> {u_key}:{tk}")

    # 2 nuovi Alert dedicati al portafoglio reale di Fabio:
    # (a) Movimento Anomalo (>= ±6% o ±5% vs SPY) con 2 news Yahoo Finance
    # (b) Allarme Opzioni Put Grave sui titoli in portafoglio (max 1/giorno per ticker)
    if _controlla_alert_anomali_e_put_fabio(bot_token, state, profili_attivi, portafogli, ohlc_map):
        mod_state = True

    return mod_state


def _leggi_top2_news_yahoo(tk):
    """Restituisce fino a 2 titoli di news recenti da Yahoo Finance per spiegare un movimento anomalo."""
    titoli = []
    try:
        news_raw = yf.Ticker(tk).news or []
        for item in news_raw:
            if not isinstance(item, dict):
                continue
            tit = str(item.get("title") or "").strip()
            if not tit and isinstance(item.get("content"), dict):
                tit = str(item["content"].get("title") or "").strip()
            if tit and tit not in titoli:
                titoli.append(tit[:120])
            if len(titoli) >= 2:
                break
    except Exception:
        pass
    return titoli


def _analizza_put_grave_ticker(tk):
    """
    Controlla se sul titolo è in corso un'anomalia pesante sulle opzioni Put:
    scatta SOLO se (Put Vol >= 3000 e Put/Call Vol >= 2.5x) oppure (Call/Put OI <= 0.55 e Put OI >= 10000).
    """
    if any(tk.endswith(s) for s in (".MI", ".DE", ".PA", ".AS", ".F", ".MC")):
        return None
    try:
        t_obj = yf.Ticker(tk)
        exps = list(t_obj.options or [])
        if not exps:
            return None
        oggi_d = _now_italia().date()
        scelte = []
        for es in exps:
            try:
                gg = (datetime.strptime(es, "%Y-%m-%d").date() - oggi_d).days
                if 5 <= gg <= 95:
                    scelte.append(es)
            except Exception:
                continue
        target_exps = scelte[:2] if scelte else exps[:2]
        tot_c_oi = tot_p_oi = tot_c_vol = tot_p_vol = 0
        for exp in target_exps:
            try:
                ch = t_obj.option_chain(exp)
                cdf = ch.calls if ch is not None and ch.calls is not None else pd.DataFrame()
                pdf = ch.puts if ch is not None and ch.puts is not None else pd.DataFrame()
                tot_c_oi += int(cdf["openInterest"].fillna(0).sum()) if "openInterest" in cdf.columns else 0
                tot_p_oi += int(pdf["openInterest"].fillna(0).sum()) if "openInterest" in pdf.columns else 0
                tot_c_vol += int(cdf["volume"].fillna(0).sum()) if "volume" in cdf.columns else 0
                tot_p_vol += int(pdf["volume"].fillna(0).sum()) if "volume" in pdf.columns else 0
            except Exception:
                continue
        if (tot_c_oi + tot_p_oi) < 500:
            return None
        ratio_oi = round(tot_c_oi / max(1, tot_p_oi), 2)
        ratio_pc_vol = round(tot_p_vol / max(1, tot_c_vol), 2)
        is_grave = (tot_p_vol >= 3000 and ratio_pc_vol >= 2.5) or (ratio_oi <= 0.55 and tot_p_oi >= 10000)
        if not is_grave:
            return None
        return {
            "ratio_oi": ratio_oi,
            "put_oi": tot_p_oi,
            "call_oi": tot_c_oi,
            "put_vol": tot_p_vol,
            "call_vol": tot_c_vol,
            "ratio_pc_vol": ratio_pc_vol,
            "scadenza": target_exps[0] if target_exps else "",
        }
    except Exception:
        return None


def _controlla_alert_anomali_e_put_fabio(bot_token, state, profili_attivi, portafogli, ohlc_map):
    """
    Invia al massimo 1 volta al giorno per ticker i 2 alert dedicati sui titoli reali di Fabio:
    1) ⚡ Movimento Anomalo (>= ±6% o ±5% vs SPY) + top 2 news Yahoo Finance;
    2) 🔴 Allarme Opzioni Put Grave su un titolo già in portafoglio.
    """
    fabio_entry = (profili_attivi or {}).get("fabio")
    if not fabio_entry or not bot_token:
        return False
    prof_f, cid_f = fabio_entry
    port_f = portafogli.get("fabio") or _carica_json(prof_f["portafoglio"], [])
    if not isinstance(port_f, list) or not port_f:
        return False

    tks_f = list(dict.fromkeys([str(p.get("Ticker") or "").strip().upper() for p in port_f if p.get("Ticker")]))
    if not tks_f:
        return False

    # Assicura dati OHLC anche per SPY e per eventuali titoli solo-PAC di Fabio
    mancanti = [t for t in (tks_f + ["SPY"]) if t not in ohlc_map]
    if mancanti:
        extra_map, _ = _scarica_batch_ohlc(mancanti, period="1mo")
        ohlc_map.update(extra_map)

    spy_chg = 0.0
    df_spy = ohlc_map.get("SPY")
    if df_spy is not None and len(df_spy) >= 2:
        c_s0, c_s1 = float(df_spy["Close"].iloc[-2]), float(df_spy["Close"].iloc[-1])
        if c_s0 > 0:
            spy_chg = ((c_s1 / c_s0) - 1.0) * 100.0

    oggi_iso = _now_italia().strftime("%Y-%m-%d")
    f_state = state.setdefault("fabio", {})
    anom_not = f_state.setdefault("anomalo_notificato", {})
    put_not = f_state.setdefault("put_grave_notificato", {})
    mod = False

    for tk in tks_f:
        df_t = ohlc_map.get(tk)
        # Alert 1: Movimento Anomalo + News
        if df_t is not None and len(df_t) >= 2 and anom_not.get(tk) != oggi_iso:
            c0, c1 = float(df_t["Close"].iloc[-2]), float(df_t["Close"].iloc[-1])
            if c0 > 0:
                chg = ((c1 / c0) - 1.0) * 100.0
                diff_spy = chg - spy_chg
                if abs(chg) >= 6.0 or abs(diff_spy) >= 5.0:
                    news_l = _leggi_top2_news_yahoo(tk)
                    freccia = "🚀" if chg > 0 else "🔻"
                    news_txt = "\n".join([f"• {n}" for n in news_l]) if news_l else "• Nessuna news principale trovata su Yahoo Finance."
                    msg_a = (
                        f"⚡ <b>MOVIMENTO ANOMALO PORTAFOGLIO — {tk}</b>\n"
                        f"{freccia} Variazione oggi: <b>{chg:+.2f}%</b> (${c1:.2f}) • vs SPY ({spy_chg:+.2f}%): <b>{diff_spy:+.2f}%</b>\n\n"
                        f"📰 <b>Ultime News:</b>\n{news_txt}"
                    )
                    if _invia_telegram(bot_token, cid_f, msg_a):
                        anom_not[tk] = oggi_iso
                        mod = True
                        print(f"[INTRADAY] Alert Movimento Anomalo inviato -> {tk} ({chg:+.2f}%)")

        # Alert 2: Allarme Opzioni Put Grave (max 1 volta al giorno per ticker)
        if put_not.get(tk) != oggi_iso:
            put_info = _analizza_put_grave_ticker(tk)
            if put_info:
                msg_p = (
                    f"🔴 <b>ALLARME OPZIONI PUT GRAVE — {tk}</b>\n"
                    f"Titolo presente nel tuo portafoglio reale!\n"
                    f"• Rapporto Call/Put OI: <b>{put_info['ratio_oi']:.2f}×</b> (Put OI {put_info['put_oi']:,} vs Call OI {put_info['call_oi']:,})\n"
                    f"• Volumi oggi: <b>{put_info['put_vol']:,} Put</b> vs {put_info['call_vol']:,} Call (P/C {put_info['ratio_pc_vol']:.1f}×)\n"
                    f"🛡️ <i>Verifica lo Stop Loss attivo su Trade Republic.</i>"
                )
                if _invia_telegram(bot_token, cid_f, msg_p):
                    put_not[tk] = oggi_iso
                    mod = True
                    print(f"[INTRADAY] Alert Opzioni Put Grave inviato -> {tk} (C/P OI {put_info['ratio_oi']:.2f}x)")

    return mod


# ==============================================================================
# 6. MODALITÀ SABATO (REPORT SETTIMANALE CON PATTERN_ENGINE.PY + INVERSIONI)
# ==============================================================================

def _rileva_fase_weinstein_semplice(df):
    """Classificazione fase Weinstein coerente con scanner.py per pattern_engine.analizza_pattern_titolo."""
    if df is None or len(df) < 50:
        return "FASE 1 (Accumulazione/Basing)"
    closes = df["Close"].dropna()
    p = float(closes.iloc[-1])
    sma50 = float(closes.rolling(50).mean().iloc[-1])
    if len(closes) >= 200:
        sma200_s = closes.rolling(200).mean()
        sma200 = float(sma200_s.iloc[-1])
        sma200_prev = float(sma200_s.iloc[-20]) if len(closes) >= 220 else sma200
        if p > sma200 and p > sma50 and sma200 >= sma200_prev * 0.995:
            return "FASE 2 (Trend Rialzista)"
        if p > sma200 and p <= sma50:
            return "CORREZIONE in Trend (Pullback Fase 2)"
        if p < sma200 and sma200 < sma200_prev * 0.995:
            return "FASE 4 (Declino Strutturale)"
    return "FASE 1 (Accumulazione/Basing)"


def _rileva_inversioni_extra_settimanali(ticker, df, pat_mod=None):
    """Riconquista SMA 200 / SMA 50 con volumi >= 1.2x + Testa e Spalle Rovesciato (identico a scanner.py)."""
    risultati = []
    if df is None or df.empty or len(df) < 60:
        return risultati
    try:
        closes = df["Close"].dropna()
        opens = df["Open"].reindex(closes.index).fillna(closes)
        vols = df["Volume"].reindex(closes.index).fillna(0)
        if len(closes) < 60:
            return risultati
        p_now = float(closes.iloc[-1])
        vol_med_20 = vols.rolling(20).mean()

        if len(closes) >= 205:
            sma200 = closes.rolling(200).mean()
            s200_now = float(sma200.iloc[-1])
            era_sotto = bool((closes.iloc[-6:-1] < sma200.iloc[-6:-1]).any())
            if pd.notna(s200_now) and s200_now > 0 and p_now > s200_now and era_sotto:
                vol_r_max = 0.0
                for k_i in range(-5, 0):
                    vm = float(vol_med_20.iloc[k_i]) if pd.notna(vol_med_20.iloc[k_i]) else 0.0
                    if vm > 0 and float(closes.iloc[k_i]) >= float(opens.iloc[k_i]):
                        vol_r_max = max(vol_r_max, float(vols.iloc[k_i]) / vm)
                if vol_r_max >= 1.20:
                    dist_200 = ((p_now / s200_now) - 1.0) * 100.0
                    risultati.append({
                        "ticker": ticker,
                        "figura": "Riconquista SMA 200 + Volumi",
                        "dettaglio": f"+{dist_200:.1f}% sopra SMA 200 (vol. {vol_r_max:.1f}x)",
                        "priorita": 1,
                    })
        if not risultati and len(closes) >= 60:
            sma50 = closes.rolling(50).mean()
            s50_now = float(sma50.iloc[-1])
            era_sotto = bool((closes.iloc[-6:-1] < sma50.iloc[-6:-1]).any())
            if pd.notna(s50_now) and s50_now > 0 and p_now > s50_now and era_sotto:
                vol_r_max = 0.0
                for k_i in range(-5, 0):
                    vm = float(vol_med_20.iloc[k_i]) if pd.notna(vol_med_20.iloc[k_i]) else 0.0
                    if vm > 0 and float(closes.iloc[k_i]) >= float(opens.iloc[k_i]):
                        vol_r_max = max(vol_r_max, float(vols.iloc[k_i]) / vm)
                if vol_r_max >= 1.20:
                    dist_50 = ((p_now / s50_now) - 1.0) * 100.0
                    risultati.append({
                        "ticker": ticker,
                        "figura": "Riconquista SMA 50 + Volumi",
                        "dettaglio": f"+{dist_50:.1f}% sopra SMA 50 (vol. {vol_r_max:.1f}x)",
                        "priorita": 2,
                    })

        # Testa e Spalle Rovesciato (Inverted H&S) tramite pattern_engine.trova_pivot
        sub_ihs = df.tail(120).reset_index(drop=True)
        if pat_mod is not None and len(sub_ihs) >= 45 and hasattr(pat_mod, "trova_pivot"):
            _, piv_lows = pat_mod.trova_pivot(sub_ihs, ordine=3)
            if len(piv_lows) >= 3:
                (i1, l1), (i2, l2), (i3, l3) = piv_lows[-3], piv_lows[-2], piv_lows[-1]
                if l1 > 0 and l2 > 0 and l3 > 0 and i1 < i2 < i3:
                    testa_bassa = (l2 <= l1 * 0.96) and (l2 <= l3 * 0.96)
                    spalle_simm = abs(l1 - l3) / max(l1, l3) <= 0.08
                    spalla_dx_rec = (len(sub_ihs) - 1 - i3) <= 22
                    if testa_bassa and spalle_simm and spalla_dx_rec:
                        nk1 = float(sub_ihs["High"].iloc[i1 : i2 + 1].max())
                        nk2 = float(sub_ihs["High"].iloc[i2 : i3 + 1].max())
                        neckline = round(max(nk1, nk2), 2)
                        if neckline > 0 and (neckline * 0.94 <= p_now <= neckline * 1.06):
                            dist_nk = ((p_now / neckline) - 1.0) * 100.0
                            st_nk = "ROTTURA CONFERMATA" if dist_nk >= 0 else f"a {dist_nk:+.1f}% da neckline"
                            risultati.append({
                                "ticker": ticker,
                                "figura": "Testa e Spalle Rovesciato",
                                "dettaglio": f"Neckline {neckline:.2f} ({st_nk})",
                                "priorita": 1,
                            })
    except Exception:
        pass
    return risultati


def esegui_report_sabato(bot_token, state, profili_attivi, forza=False):
    """Invia 1 solo Report Settimanale per profilo configurato (anti-duplicato YYYY-Www)."""
    dt_it = _now_italia()
    sett_iso = dt_it.strftime("%G-W%V")
    now_str = dt_it.strftime("%Y-%m-%d %H:%M")

    try:
        sys.path.insert(0, str(BASE_DIR))
        import pattern_engine as pat_mod
    except Exception as exc:
        print(f"[SABATO] Impossibile importare pattern_engine.py: {exc}", file=sys.stderr)
        pat_mod = None

    # Filtra solo gli utenti che non hanno ancora ricevuto il report di questa settimana
    da_inviare = {}
    tutti_tks = ["SPY", "^VIX"]
    for u_key, (prof, chat_id) in profili_attivi.items():
        u_state = state.get(u_key) or {}
        imp = _carica_json(prof["impostazioni"], {})
        gia_stato = str(u_state.get("ultimo_report_sabato_tg") or "") == sett_iso
        gia_imp = isinstance(imp, dict) and str(imp.get("ultimo_report_sabato_tg") or "") == sett_iso
        if (not forza) and (gia_stato or gia_imp):
            print(f"[SABATO] Report {sett_iso} già inviato per {u_key}, salto.")
            continue
        port = _carica_json(prof["portafoglio"], [])
        if not isinstance(port, list):
            port = []
        wl_raw = str((imp if isinstance(imp, dict) else {}).get("lista_ticker_default") or "")
        wl = [t.strip().upper() for t in wl_raw.replace("\n", ",").split(",") if t.strip()]
        port_tks = [str(p.get("Ticker") or "").strip().upper() for p in port if p.get("Ticker")]
        da_inviare[u_key] = (prof, chat_id, port, wl)
        tutti_tks.extend(port_tks)
        tutti_tks.extend(wl)

    if not da_inviare:
        return False

    ohlc_map, eurusd = _scarica_batch_ohlc(tutti_tks, period="1y")
    print(f"[SABATO] Scaricati {len(ohlc_map)} titoli (1y) | EUR/USD={eurusd:.4f}")

    # Clima Macro SPY / VIX
    spy_df = ohlc_map.get("SPY")
    vix_df = ohlc_map.get("^VIX")
    riga_macro = "🌍 <b>Clima SPY:</b> N/D"
    spy_regime = "giallo"
    if spy_df is not None and not spy_df.empty:
        c_spy = spy_df["Close"].dropna()
        p_spy = float(c_spy.iloc[-1])
        sma10 = float(c_spy.rolling(10).mean().iloc[-1]) if len(c_spy) >= 10 else p_spy
        hi52 = float(spy_df["High"].dropna().max()) if "High" in spy_df.columns else float(c_spy.max())
        dd_spy = round(min(0.0, ((p_spy / hi52) - 1.0) * 100.0), 1) if hi52 > 0 else 0.0
        vix_v = float(vix_df["Close"].dropna().iloc[-1]) if (vix_df is not None and not vix_df.empty) else None
        if vix_v is not None:
            spy_regime = "verde" if (p_spy > sma10 and vix_v < 18.5) else ("rosso" if (p_spy < sma10 or vix_v > 30.0) else "giallo")
        else:
            spy_regime = "verde" if p_spy > sma10 else "rosso"
        zona = "BEAR" if (dd_spy <= -18.0 or (vix_v and vix_v > 35.0)) else ("SCONTO" if dd_spy <= -8.0 else "NORMALE")
        dd_s = f"{dd_spy:.1f}%".replace(".", ",")
        vix_s = f" • VIX {vix_v:.1f}" if vix_v is not None else ""
        riga_macro = f"🌍 <b>Clima SPY:</b> {spy_regime.upper()} (Drawdown 52w: {dd_s}{vix_s} • Fascia {zona})"

    mod_state = False
    for u_key, (prof, chat_id, port, wl) in da_inviare.items():
        port_map = {str(p.get("Ticker") or "").strip().upper(): p for p in port if p.get("Ticker")}
        port_set = set(port_map.keys())
        wl_only = [tk for tk in dict.fromkeys(wl) if tk and tk not in port_set]

        righe_port = []
        visti_port = set()
        righe_wl = []
        visti_wl = set()

        # 1) Analisi figure tramite pattern_engine.py (se disponibile)
        if pat_mod is not None and hasattr(pat_mod, "analizza_pattern_titolo"):
            for tk in sorted(port_set) + wl_only:
                df_t = ohlc_map.get(tk)
                if df_t is None or len(df_t) < 60:
                    continue
                in_port = tk in port_set
                pos_p = port_map.get(tk)
                pmc_eur = float(pos_p.get("Prezzo_Medio") or 0.0) if pos_p else None
                cur_t = "EUR" if any(tk.endswith(s) for s in _SUFFISSI_EUR) else "USD"
                fase_t = _rileva_fase_weinstein_semplice(df_t)
                try:
                    res = pat_mod.analizza_pattern_titolo(
                        ticker=tk,
                        df=df_t,
                        in_portafoglio=in_port,
                        prezzo_medio_eur=pmc_eur,
                        s_score=75,
                        fase_weinstein=fase_t,
                        currency=cur_t,
                        eurusd_rate=eurusd,
                        spy_regime=spy_regime,
                    )
                except Exception:
                    res = None
                if not isinstance(res, dict):
                    continue
                al = res.get("alert")
                sv = res.get("sorvegliato")
                if isinstance(al, dict):
                    fig_n = str(al.get("figura") or "Pattern")
                    ty = float(al.get("trigger_y") or 0.0)
                    dist_y = float(al.get("dist_y_pct") or 0.0)
                    simb = "€" if cur_t == "EUR" else "$"
                    cat = str(al.get("categoria") or "")
                    if in_port and (tk, fig_n) not in visti_port:
                        ico = "⚠️" if "sell" in cat else ("🟢" if "mediazione" in cat else "🚀")
                        visti_port.add((tk, fig_n))
                        righe_port.append(f"• {ico} <b>{tk}</b>: {fig_n} (Trigger {simb}{ty:.2f}, {dist_y:+.1f}%)")
                    elif (not in_port) and cat == "buy_nuovo" and tk not in visti_wl:
                        visti_wl.add(tk)
                        righe_wl.append(f"• 🚀 <b>{tk}</b>: {fig_n} (Trigger {simb}{ty:.2f}, {dist_y:+.1f}%)")
                elif isinstance(sv, dict):
                    fig_n = str(sv.get("figura") or "Pre-Breakout")
                    ty = float(sv.get("trigger_y") or 0.0)
                    dist_y = float(sv.get("dist_y_pct") or 0.0)
                    simb = "€" if cur_t == "EUR" else "$"
                    if in_port and (tk, fig_n) not in visti_port:
                        visti_port.add((tk, fig_n))
                        righe_port.append(f"• 👀 <b>{tk}</b>: {fig_n} quasi pronto (Trigger {simb}{ty:.2f}, {dist_y:+.1f}%)")
                    elif (not in_port) and tk not in visti_wl and len(righe_wl) < 10:
                        visti_wl.add(tk)
                        righe_wl.append(f"• 👀 <b>{tk}</b>: {fig_n} (Trigger {simb}{ty:.2f}, {dist_y:+.1f}%)")

        # 2) Micro-detector extra (Riconquista SMA 50/200 + Testa e Spalle Rovesciato)
        for tk_p in sorted(port_set):
            for ex in _rileva_inversioni_extra_settimanali(tk_p, ohlc_map.get(tk_p), pat_mod=pat_mod):
                if (tk_p, ex["figura"]) not in visti_port:
                    visti_port.add((tk_p, ex["figura"]))
                    righe_port.append(f"• 🔄 <b>{tk_p}</b>: {ex['figura']} ({ex['dettaglio']})")
        extra_wl = []
        for tk_w in wl_only:
            if tk_w not in visti_wl:
                extra_wl.extend(_rileva_inversioni_extra_settimanali(tk_w, ohlc_map.get(tk_w), pat_mod=pat_mod))
        extra_wl.sort(key=lambda x: (x["priorita"], x["ticker"]))
        for ex in extra_wl[:8]:
            if ex["ticker"] not in visti_wl:
                visti_wl.add(ex["ticker"])
                righe_wl.append(f"• 🔄 <b>{ex['ticker']}</b>: {ex['figura']} ({ex['dettaglio']})")

        blocco_port = "\n".join(righe_port[:8]) if righe_port else "• Nessuna figura di inversione o rottura rilevata questa settimana sui tuoi titoli."
        blocco_wl = "\n".join(righe_wl[:10]) if righe_wl else "• Nessuna figura di inversione o breakout pronta in Watchlist questa settimana."

        msg = (
            f"📅 <b>REPORT SABATO MATRIX PRO ({sett_iso})</b>\n"
            f"Ciao {prof['nome']}, ecco la fotografia del fine settimana (mercati chiusi) per prepararti a lunedì:\n"
            f"{riga_macro}\n\n"
            f"💼 <b>SUL TUO PORTAFOGLIO:</b>\n{blocco_port}\n\n"
            f"🔎 <b>WATCHLIST — FIGURE &amp; INVERSIONI:</b>\n{blocco_wl}\n\n"
            f"<i>Analisi automatica MATRIX PRO (Portafoglio + Watchlist).</i>"
        )
        if len(msg) > 3800:
            msg = msg[:3760].rstrip() + "\n…\n<i>Apri MATRIX PRO per i dettagli completi.</i>"

        if _invia_telegram(bot_token, chat_id, msg):
            u_state = state.setdefault(u_key, {})
            u_state["ultimo_report_sabato_tg"] = sett_iso
            u_state["ultimo_aggiornamento"] = now_str
            mod_state = True
            print(f"[SABATO] Report {sett_iso} inviato -> {u_key}")

    return mod_state


# ==============================================================================
# 6B. PALESTRA VIRTUALE € 1.000 — AGGIORNAMENTO END-OF-DAY & NOTIFICA FABIO
# ==============================================================================

def _salva_staffetta_tracker(data_dict):
    """Salva in modo atomico staffetta_tracker.json nella radice del repository."""
    try:
        tmp_f = STAFFETTA_TRACKER_FILE.with_suffix(".json.tmp")
        with open(tmp_f, "w", encoding="utf-8") as f:
            json.dump(data_dict, f, indent=4, ensure_ascii=False)
        os.replace(tmp_f, STAFFETTA_TRACKER_FILE)
        return True
    except Exception as ex:
        print(f"[PALESTRA] Errore salvataggio {STAFFETTA_TRACKER_FILE.name}: {ex}")
        return False


def _usd_it(val):
    """Formatta un importo in dollari con separatore migliaia punto e virgola decimale (es. $ 3.000,00)."""
    try:
        s = f"{float(val):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
        return f"$ {s}"
    except Exception:
        return "$ 0,00"


def _azione_fineco(testo):
    """Riga di comando operativo esplicita in fondo ai messaggi (cosa fare su Fineco, senza dubbi)."""
    return f"\n\n👉 <b>AZIONE FINECO:</b> {testo}"


def _formatta_msg_palestra_telegram(ev, capitale_att, vision_map=None):
    """Costruisce il messaggio Telegram pulito e leggibile in 3 secondi per la Palestra Fineco USD (solo Fabio)."""
    tipo = str(ev.get("tipo") or "")
    tk = str(ev.get("ticker") or "")
    cur = str(ev.get("currency") or "USD").upper()
    simb = "$" if cur == "USD" else "€"
    sid_ev = ev.get("slot_id")
    slot_tag = f" (Slot {sid_ev})" if sid_ev else ""
    comm_ord = float(ev.get("comm_ordine") or 12.95)
    comm_ar = comm_ord * 2.0

    if tipo in ("APERTURA_T1", "APERTURA"):
        el_tag = " • ELITE" if ev.get("elite_tn") else ""
        en_p = float(ev.get("entry_nat") or 0.0)
        inv_p = float(ev.get("investito_eur") or 0.0)
        qty_i = int(ev.get("azioni_totali") or ev.get("qty_azioni") or (int(round(inv_p / en_p)) if en_p > 0 else 0))
        t15_p = float(ev.get("target_15_nat") or 0.0)
        netto_t15 = round((inv_p * 0.15) - comm_ar, 2) if inv_p > 0 else 0.0
        tr_max_ev = int(ev.get("tranche_max") or 3)
        if tr_max_ev == 2:
            riga_prossime = (
                f"• Prossima (Piano 50/50%): T2 <b>{simb}{float(ev.get('livello_t2_nat') or 0):.2f}</b>\n"
                f"• Riserva T2: <b>{_usd_it(ev.get('cassa_riserva_eur') or 0)}</b>"
            )
        else:
            riga_prossime = (
                f"• Prossime: T2 <b>{simb}{float(ev.get('livello_t2_nat') or 0):.2f}</b> | T3 <b>{simb}{float(ev.get('livello_t3_nat') or 0):.2f}</b>\n"
                f"• Riserva T2/T3: <b>{_usd_it(ev.get('cassa_riserva_eur') or 0)}</b>"
            )
        _riga_vis = ""
        if isinstance(vision_map, dict):
            _v_res = vision_map.get(str(tk).upper())
            if isinstance(_v_res, dict) and _v_res.get("ok"):
                try:
                    import vision_advisor as _va_tg
                    _rv = _va_tg.formatta_riga_vision_telegram(_v_res)
                    if _rv:
                        _riga_vis = "\n" + _rv
                except Exception:
                    pass
        return (
            f"🟢 <b>PALESTRA — COMPRA T1/{tr_max_ev}{slot_tag}</b>\n"
            f"<b>{tk}</b>{el_tag} • <b>{qty_i} azioni intere</b> @ <b>{simb}{en_p:.2f}</b>\n"
            f"Investito: <b>{_usd_it(inv_p)}</b> (comm. $ {comm_ord:.2f})\n\n"
            f"Livelli operativi:\n"
            f"• Target (+15%): <b>{simb}{t15_p:.2f}</b> (Netto stimato: <b>$ {netto_t15:+,.2f}</b> post comm. $ {comm_ar:.2f})\n"
            f"{riga_prossime}"
            f"{_riga_vis}"
            f"{_azione_fineco(f'COMPRA {qty_i} azioni intere @ {simb}{en_p:.2f} (ordine a mercato). Nessuno stop sul prezzo: serve solo se ti avviso io.')}"
        )
    if tipo in ("MEDIAZIONE_T2", "MEDIAZIONE_T3"):
        tr_n = int(ev.get("tranche_n") or (2 if tipo == "MEDIAZIONE_T2" else 3))
        pr_m = float(ev.get("prezzo_nat") or 0.0)
        imp_m = float(ev.get("importo_eur") or 0.0)
        qty_m = int(ev.get("qty_aggiunta") or (int(round(imp_m / pr_m)) if pr_m > 0 else 0))
        return (
            f"🔵 <b>PALESTRA — COMPRA T{tr_n}/{int(ev.get('tranche_max') or 3)}{slot_tag}</b>\n"
            f"<b>{tk}</b> • <b>+{qty_m} azioni</b> @ <b>{simb}{pr_m:.2f}</b> ({float(ev.get('drop_pct') or 0):+.1f}% da T1)\n"
            f"Aggiunti: <b>{_usd_it(imp_m)}</b> • Nuovo PMC: <b>{simb}{float(ev.get('pmc_nat') or 0):.2f}</b>\n"
            f"• Nuovo Target (+15%): <b>{simb}{float(ev.get('target_15_nat') or 0):.2f}</b>\n"
            f"• Riserva residua: <b>{_usd_it(ev.get('cassa_riserva_eur') or 0)}</b>"
            f"{_azione_fineco(f'COMPRA +{qty_m} azioni @ {simb}{pr_m:.2f} (ordine a mercato).')}"
        )
    if tipo == "ATTIVA_CORSA_15":
        _sp_c = float(ev.get('stop_profit_nat') or 0)
        _ema_c = int(ev.get('ema_span') or 10)
        return (
            f"🚀 <b>PALESTRA — MODALITÀ CORSA ATTIVA{slot_tag}</b>\n"
            f"<b>{tk}</b> @ <b>{simb}{float(ev.get('prezzo_nat') or 0):.2f}</b> "
            f"(<b>{float(ev.get('pnl_pct') or 0):+.1f}%</b> | Netto: <b>$ {float(ev.get('pnl_netto_eur') or 0):+,.2f}</b>)\n"
            f"• Stop Profit blindato: <b>{simb}{_sp_c:.2f}</b> "
            f"(<b>+{float(ev.get('stop_profit_pct') or 13.0):.1f}%</b> garantiti)\n"
            f"• Da domani segue EMA {_ema_c} al rialzo."
            f"{_azione_fineco(f'Imposta/sposta Ordine Stop su tutte le azioni a {simb}{_sp_c:.2f}.')}"
        )
    if tipo == "ALZA_STOP_PROFIT":
        _sp_a = float(ev.get('stop_profit_nat') or 0)
        return (
            f"🔼 <b>PALESTRA — ALZA STOP PROFIT{slot_tag}</b>\n"
            f"<b>{tk}</b> @ <b>{simb}{float(ev.get('prezzo_nat') or 0):.2f}</b> (<b>{float(ev.get('pnl_pct') or 0):+.1f}%</b> su PMC)\n"
            f"• Nuovo Stop Profit: <b>{simb}{_sp_a:.2f}</b> "
            f"(blindati <b>+{float(ev.get('stop_profit_pct') or 13.0):.1f}%</b>)"
            f"{_azione_fineco(f'Sposta l Ordine Stop a {simb}{_sp_a:.2f} su tutte le azioni.')}"
        )
    if tipo == "VICINO_TARGET_15":
        return (
            f"📈 <b>PALESTRA — QUASI A TARGET (+10%+){slot_tag}</b>\n"
            f"<b>{tk}</b> @ <b>{simb}{float(ev.get('prezzo_nat') or 0):.2f}</b> "
            f"(<b>{float(ev.get('pnl_pct') or 0):+.1f}%</b> | Netto: <b>$ {float(ev.get('pnl_netto_eur') or 0):+,.2f}</b>)\n"
            f"• Target Corsa (+15%): <b>{simb}{float(ev.get('target_15_nat') or 0):.2f}</b>\n"
            f"• Prossimo N.1 Panchina: <b>{ev.get('n1_panchina', 'N/D')}</b>"
            f"{_azione_fineco('Nessuna azione ora: attendi il prossimo avviso.')}"
        )
    if tipo == "STOP_FONDAMENTALE":
        return (
            f"🚨 <b>PALESTRA — STOP FONDAMENTALE{slot_tag}</b>\n"
            f"<b>{tk}</b> • Scudo Tom Nash SPENTO (S-Score {ev.get('s_score', 0)}/100)\n"
            f"• Prezzo: <b>{simb}{float(ev.get('prezzo_nat') or 0):.2f}</b> (PMC {simb}{float(ev.get('pmc_nat') or 0):.2f})\n"
            f"• Mediazioni T2/T3 bloccate; se scende a -3×DNA sotto T1 scatta il paracadute di chiusura."
            f"{_azione_fineco('Nessun acquisto. Valuta tu la vendita manuale di tutte le azioni.')}"
        )
    if tipo in ("CHIUSURA_TARGET_15", "CHIUSURA_STOP", "CHIUSURA_TRAILING_EMA10"):
        tr_us = int(ev.get("tranche_usate") or 1)
        if str(ev.get("esito") or "") == "STOP_T3_PARACADUTE":
            tit_ch = "PARACADUTE — VENDI TUTTO"
        else:
            tit_ch = "VENDI TUTTO (EMA)" if tipo == "CHIUSURA_TRAILING_EMA10" else "VENDI TUTTO (PAVIMENTO)"
        tasse_ch = float(ev.get("tasse_eur") or 0.0)
        fisc_ch = "Tasse $ 0 Zainetto" if tasse_ch <= 0.01 else f"Tasse 26% $ {tasse_ch:.2f}"
        comm_tot_ch = comm_ord * (tr_us + 1)
        _az_ch = int(ev.get('azioni_totali') or 0)
        _txt_az_ch = f"Vendi tutte le {_az_ch} azioni" if _az_ch > 0 else "Vendi tutte le azioni"
        return (
            f"🏁 <b>PALESTRA — {tit_ch}{slot_tag}</b>\n"
            f"<b>{tk}</b> @ <b>{simb}{float(ev.get('exit_nat') or 0):.2f}</b> "
            f"(PMC {simb}{float(ev.get('pmc_nat') or ev.get('entry_nat') or 0):.2f} • T{tr_us} in {int(ev.get('giorni_durata') or 0)} gg)\n"
            f"<b>Gain Netto: $ {float(ev.get('pnl_netto_eur') or 0):+,.2f}</b> ({float(ev.get('pnl_pct') or 0):+.2f}% lordo)\n"
            f"(comm. Fineco $ {comm_tot_ch:.2f} incluse • {fisc_ch})\n"
            f"• Capitale Palestra: <b>{_usd_it(capitale_att)}</b> — slot libero!"
            f"{_azione_fineco(_txt_az_ch + ' (se l Ordine Stop non è già scattato da solo).')}"
        )
    return ""


def _ultima_seduta_usa_conclusa_iso(now_it=None):
    """
    Restituisce in formato YYYY-MM-DD la data dell'ultima seduta USA pronta per il check EOD Palestra:
    - In giorno feriale NYSE dalle 21:35 in poi (o 18:35 in caso di chiusura anticipata): restituisce OGGI
      così la Palestra gira a Wall Street ancora aperta (ultimi 20 minuti liquidi per poterla seguire).
    - Prima delle 21:35, di notte, nel weekend o nei festivi NYSE: risale all'ultima seduta USA conclusa.
    """
    dt_cur = now_it if now_it is not None else _now_italia()
    d_cur = dt_cur.date()
    hm = dt_cur.hour * 60 + dt_cur.minute
    chiusure, orari_ridotti = _get_calendario_nyse_anno(d_cur.year)
    if d_cur.weekday() < 5 and d_cur not in chiusure:
        inizio_eod = 18 * 60 + 35 if (d_cur in orari_ridotti) else 21 * 60 + 35
        if hm >= inizio_eod:
            return d_cur.isoformat()
    d_prev = d_cur - timedelta(days=1)
    for _ in range(10):
        chiusure_p, _ = _get_calendario_nyse_anno(d_prev.year)
        if d_prev.weekday() < 5 and d_prev not in chiusure_p:
            return d_prev.isoformat()
        d_prev -= timedelta(days=1)
    return d_cur.isoformat()


def _recupera_palestra_se_mancante(bot_token, profili_attivi, now_it=None):
    """
    Paracadute anti-ritardo GitHub Actions: se un cron parte fuori fascia (es. 04:26 di notte o mattina)
    e l'ultima seduta USA conclusa non risulta ancora registrata in staffetta_tracker.json,
    esegue automaticamente il recupero EOD prima di uscire (zero giorni persi).
    """
    dt_cur = now_it if now_it is not None else _now_italia()
    target_iso = _ultima_seduta_usa_conclusa_iso(dt_cur)
    trk_raw = _carica_json(STAFFETTA_TRACKER_FILE.name, {})
    ultimo = str((trk_raw or {}).get("ultimo_check_data") or "").strip()[:10] if isinstance(trk_raw, dict) else ""
    if ultimo >= target_iso:
        return False
    print(f"[PALESTRA PARACADUTE] Seduta {target_iso} mancante (ultimo check: '{ultimo or 'nessuno'}') -> recupero automatico EOD...")
    return esegui_palestra_staffetta_eod(bot_token, profili_attivi, forza=False, data_rif_iso=target_iso)


def esegui_palestra_staffetta_eod(bot_token, profili_attivi, forza=False, data_rif_iso=None):
    """
    Aggiorna automaticamente staffetta_tracker.json una volta al giorno a chiusura Wall Street
    (End-of-Day, a partire dalle 21:35 italiane) e invia notifica Telegram SOLO a Fabio in caso di eventi significativi.
    """
    try:
        sys.path.insert(0, str(BASE_DIR))
        import staffetta_tom_nash as stn
    except Exception as ex:
        print(f"[PALESTRA] Impossibile importare staffetta_tom_nash: {ex}")
        return False

    oggi_iso = str(data_rif_iso or _ultima_seduta_usa_conclusa_iso() or _now_italia().strftime("%Y-%m-%d"))[:10]
    trk_raw = _carica_json(STAFFETTA_TRACKER_FILE.name, stn.stato_iniziale_palestra(3000.0))
    trk = stn._normalizza_tracker_palestra(trk_raw)

    if (not forza) and str(trk.get("ultimo_check_data") or "")[:10] >= oggi_iso:
        print(f"[PALESTRA] Check EOD già eseguito per {oggi_iso} (ultimo: {trk.get('ultimo_check_data')}): nessuna azione.")
        return False

    imp = _carica_json("impostazioni.json", {})
    wl_raw = str(imp.get("lista_ticker_default") or "") if isinstance(imp, dict) else ""
    wl_tks = list(dict.fromkeys([t.strip().upper() for t in re.split(r"[,;\s\n]+", wl_raw) if t.strip()]))
    if not wl_tks:
        print("[PALESTRA] Watchlist vuota in impostazioni.json: uscita.")
        return False

    tks_dl = set(wl_tks) | {"SPY", "^VIX"}
    for _sl_o in (trk.get("slots_attivi") or []):
        if isinstance(_sl_o, dict) and _sl_o.get("ticker"):
            tks_dl.add(str(_sl_o["ticker"]).strip().upper())
    tr_att = trk.get("trade_attivo")
    if isinstance(tr_att, dict) and tr_att.get("ticker"):
        tks_dl.add(str(tr_att["ticker"]).strip().upper())

    print(f"[PALESTRA] Avvio check EOD su {len(wl_tks)} titoli Watchlist ({oggi_iso})...")
    ohlc_map, eurusd = _scarica_batch_ohlc(sorted(tks_dl), period="1y")

    spy_df = ohlc_map.get("SPY")
    if spy_df is None or spy_df.empty or len(spy_df) < 15:
        print("[PALESTRA] Dati SPY insufficienti: uscita sicura.")
        return False

    # Calcola regime SPY identico a scanner.py (SPY vs SMA10 + VIX)
    spy_c = pd.to_numeric(spy_df["Close"], errors="coerce").dropna()
    spy_now = float(spy_c.iloc[-1])
    spy_sma10 = float(spy_c.rolling(10).mean().iloc[-1])
    vix_df = ohlc_map.get("^VIX")
    vix_now = float(pd.to_numeric(vix_df["Close"], errors="coerce").dropna().iloc[-1]) if (vix_df is not None and not vix_df.empty) else None
    if vix_now is not None:
        if spy_now > spy_sma10 and vix_now < 18.5:
            spy_stato = "verde"
        elif spy_now < spy_sma10 or vix_now > 30.0:
            spy_stato = "rosso"
        else:
            spy_stato = "giallo"
    else:
        spy_stato = "verde" if spy_now > spy_sma10 else "rosso"

    # Scarica .info in parallelo per Scudo Tom Nash v2 e S-Score
    def _fetch_info(tk):
        try:
            return tk, (yf.Ticker(tk).info or {})
        except Exception:
            return tk, {}

    info_map = {}
    with ThreadPoolExecutor(max_workers=8) as ex:
        for tk, d_inf in ex.map(_fetch_info, wl_tks):
            info_map[tk] = d_inf

    staff_res = stn.valuta_staffetta_tom_nash(
        watchlist_tickers=wl_tks,
        ohlc_map=ohlc_map,
        spy_df=spy_df,
        info_getter=lambda tk: info_map.get(tk, {}),
        s_score_fn=stn.calcola_s_score_standalone,
        tom_nash_fn=stn.valuta_fondamentali_tom_nash_standalone,
        spy_stato=spy_stato,
        eurusd_rate=eurusd,
        target_pedina_eur=float(trk.get("capitale_attuale") or 3000.0),
        vix_val=vix_now,
        max_slot=int(trk.get("max_slot") or 1),
        commissione_usd=float(trk.get("commissione_ordine_usd") if trk.get("commissione_ordine_usd") is not None else 12.95),
    )

    nuovo_trk, modificato, eventi = stn.aggiorna_palestra_virtuale(
        tracker_data=trk,
        staffetta_res=staff_res,
        ohlc_map=ohlc_map,
        eurusd_rate=eurusd,
        data_oggi=oggi_iso,
        forza=forza,
        info_getter=lambda tk: info_map.get(tk, {}),
        s_score_fn=stn.calcola_s_score_standalone,
        tom_nash_fn=stn.valuta_fondamentali_tom_nash_standalone,
    )

    # Salva sempre anche lo snapshot Radar EOD (Panchina Pronta Top 3 + In Avvicinamento + Statistiche A5 DNA)
    radar_eod_snap = {
        "modello": staff_res.get("modello") or "v2_a5_dna",
        "stato_box": staff_res.get("stato_box"),
        "motivo_box": staff_res.get("motivo_box"),
        "spy_stato": staff_res.get("spy_stato"),
        "vix_now": staff_res.get("vix_now"),
        "campione": staff_res.get("campione"),
        "panchina_pronta": staff_res.get("panchina_pronta") or [],
        "altri_campioni_count": int(staff_res.get("altri_campioni_count") or 0),
        "rampa_lancio": staff_res.get("rampa_lancio") or [],
        "fortezze_valide": staff_res.get("fortezze_valide") or [],
        "stats": staff_res.get("stats") or {},
        "termometro_watchlist": staff_res.get("termometro_watchlist"),
        "aggiornato_il": _now_italia().strftime("%d/%m/%Y %H:%M"),
    }
    if radar_eod_snap != trk.get("radar_eod"):
        nuovo_trk["radar_eod"] = radar_eod_snap
        modificato = True

    if modificato:
        _salva_staffetta_tracker(nuovo_trk)
        st_rad = radar_eod_snap.get("stats") or {}
        print(
            f"[PALESTRA A5 DNA] staffetta_tracker.json aggiornato (VIX={vix_now}, "
            f"imbuto={st_rad.get('passa_cancello1_fondamentali', 0)}->{st_rad.get('passa_cancello1_dna', 0)}->"
            f"{st_rad.get('passa_cancello2_sconto', 0)}->{st_rad.get('super_segnali_trovati', 0)}, "
            f"panchina={[r.get('ticker') for r in radar_eod_snap['panchina_pronta']]}, "
            f"avvicinamento={[r.get('ticker') for r in radar_eod_snap['rampa_lancio']]}, "
            f"eventi={len(eventi)}, cap=€{nuovo_trk['capitale_attuale']:.2f})."
        )
    else:
        print(f"[PALESTRA] Nessuna variazione da salvare (SPY={spy_stato}).")

    # Passaggio AI Vision fail-safe (zero impatto sul motore matematico se manca chiave o rete)
    _now_v = _now_italia()
    _d_v = _now_v.date()
    _, _orari_rid_v = _get_calendario_nyse_anno(_d_v.year)
    _soglia_eod_v = (19 * 60 + 5) if (_d_v in _orari_rid_v) else (22 * 60 + 5)
    _mod_vis = "EOD" if ((_now_v.hour * 60 + _now_v.minute) >= _soglia_eod_v) else "LIVE"
    vision_map = _aggiorna_vision_cache_da_radar(
        radar_eod_snap,
        nuovo_trk,
        ohlc_map=ohlc_map,
        modalita=_mod_vis,
        data_rif_iso=oggi_iso,
    )

    # Salva lo snapshot vision_ingresso sui nuovi slot Palestra privi di fotografia Vision
    if isinstance(vision_map, dict) and vision_map:
        _vis_salvato_pal = False
        for _sl_v in (nuovo_trk.get("slots_attivi") or []):
            if isinstance(_sl_v, dict) and not isinstance(_sl_v.get("vision_ingresso"), dict):
                _tk_sl_v = str(_sl_v.get("ticker") or "").upper().strip()
                _snap_v = _estrai_snapshot_vision(vision_map.get(_tk_sl_v))
                if _snap_v:
                    _sl_v["vision_ingresso"] = _snap_v
                    _vis_salvato_pal = True
        if _vis_salvato_pal:
            _salva_staffetta_tracker(nuovo_trk)

    # Salva lo snapshot insider_ingresso sui nuovi slot Palestra privi di fotografia Insider
    _slots_senza_ins = [
        _s for _s in (nuovo_trk.get("slots_attivi") or [])
        if isinstance(_s, dict) and not isinstance(_s.get("insider_ingresso"), dict)
    ]
    if _slots_senza_ins:
        _cik_pal = _scarica_mappa_cik_sec()
        _ins_salvato_pal = False
        for _sl_i in _slots_senza_ins:
            _tk_sl_i = str(_sl_i.get("ticker") or "").upper().strip()
            _sl_i["insider_ingresso"] = _estrai_snapshot_insider_90gg(_tk_sl_i, cik_map=_cik_pal)
            _ins_salvato_pal = True
        if _ins_salvato_pal:
            _salva_staffetta_tracker(nuovo_trk)

    # Scatola Nera 2027: registra nel diario la seduta (zero chiamate extra, mai bloccante)
    try:
        _registra_diario_palestra(oggi_iso, staff_res, nuovo_trk, eventi, vision_map, _mod_vis)
    except Exception as _ex_dp:
        print(f"[DIARIO PALESTRA] Errore non bloccante: {_ex_dp}")

    # Invia eventuali notifiche Telegram SOLO a Fabio (mai a Lisi/Alessia)
    inviati_tg = 0
    fabio_entry = (profili_attivi or {}).get("fabio")
    if eventi and bot_token and fabio_entry:
        _, cid_fabio = fabio_entry
        for ev in eventi:
            msg = _formatta_msg_palestra_telegram(ev, nuovo_trk.get("capitale_attuale", 3000.0), vision_map=vision_map)
            if msg:
                ok_tg = _invia_telegram(bot_token, cid_fabio, msg)
                if ok_tg:
                    inviati_tg += 1
                print(f"[PALESTRA] Telegram Fabio ({ev.get('tipo')} {ev.get('ticker')}): {'OK' if ok_tg else 'ERRORE'}")

    if inviati_tg > 0:
        st_tmp = _carica_json(STATE_FILE.name, {})
        if isinstance(st_tmp, dict):
            st_tmp.setdefault("fabio", {})["ultimo_evento_eod_data"] = oggi_iso
            _salva_stato(st_tmp)

    return modificato


# ==============================================================================
# 6C. STALLA VIRTUALE "🐎 CAVALLI PAZZI $ 6.000" (EOD AUTOMATICO 21:37 IT)
# ==============================================================================

def _salva_cavalli_tracker(data_dict):
    """Salva in modo atomico cavalli_pazzi_tracker.json nella radice del repository."""
    try:
        tmp_f = CAVALLI_TRACKER_FILE.with_suffix(".json.tmp")
        tmp_f.write_text(json.dumps(data_dict, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp_f, CAVALLI_TRACKER_FILE)
        return True
    except Exception as ex:
        print(f"[CAVALLI] Errore salvataggio {CAVALLI_TRACKER_FILE.name}: {ex}")
        return False


# ==============================================================================
# 5c. SCATOLA NERA 2027 — DIARIO GIORNALIERO DELLE CODE (Palestra & Cavalli)
# ==============================================================================
# Una riga di diario per ogni seduta (zero chiamate extra: usa dati già calcolati dai motori)
# in diario_code_2027.json. Serve alla Revisione Semestrale per giudicare anche chi NON è mai
# entrato in coda e chi era in coda ma non è stato preso (con il motivo).

DIARIO_CODE_FILE = BASE_DIR / "diario_code_2027.json"
DIARIO_CODE_MAX_GIORNI = 400


def _num_o_none(v, dec=2):
    """Converte in float arrotondato oppure None (scarta NaN / valori non numerici)."""
    try:
        f = float(v)
        if math.isfinite(f):
            return round(f, dec)
    except Exception:
        pass
    return None


def _scrivi_sezione_diario_code(data_iso, sezione, payload):
    """Aggiorna (idempotente per data) la sezione 'palestra' o 'cavalli' del diario, con scrittura atomica."""
    diario = _carica_json(DIARIO_CODE_FILE.name, {})
    if not isinstance(diario, dict) or not isinstance(diario.get("giorni"), dict):
        diario = {
            "schema": 1,
            "descrizione": "Scatola Nera 2027: fotografia giornaliera delle code Palestra e Cavalli (presi / non presi / in avvicinamento).",
            "giorni": {},
        }
    giorno = diario["giorni"].setdefault(str(data_iso)[:10], {})
    giorno[sezione] = payload
    giorno["aggiornato_il"] = _now_italia().strftime("%d/%m/%Y %H:%M")
    # Pota i giorni più vecchi per tenere il file leggero
    chiavi = sorted(diario["giorni"].keys())
    for k_old in chiavi[:-DIARIO_CODE_MAX_GIORNI]:
        diario["giorni"].pop(k_old, None)
    tmp = DIARIO_CODE_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(diario, indent=1, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    os.replace(tmp, DIARIO_CODE_FILE)


def _registra_diario_palestra(data_iso, staff_res, nuovo_trk, eventi, vision_map, modalita):
    """Registra nel diario la coda Palestra: pronti T1, in avvicinamento, imbuto, slot e motivo dei non presi."""
    if not isinstance(staff_res, dict):
        return
    slots = [s for s in (nuovo_trk.get("slots_attivi") or []) if isinstance(s, dict)]
    max_slot = int(nuovo_trk.get("max_slot") or 1)
    tk_slot = {str(s.get("ticker") or "").upper() for s in slots}
    slot_pieni = len(slots) >= max_slot
    aperti_oggi = {
        str(ev.get("ticker") or "").upper()
        for ev in (eventi or [])
        if str(ev.get("tipo") or "").upper() == "APERTURA_T1"
    }

    def _vision_compatta(tk):
        snap = _estrai_snapshot_vision((vision_map or {}).get(tk)) if isinstance(vision_map, dict) else None
        if not snap:
            return None
        return {"voto": snap.get("voto"), "semaforo": snap.get("semaforo"), "pattern": snap.get("pattern")}

    def _voce(c, e_pronto):
        tk = str(c.get("ticker") or "").upper()
        if tk in aperti_oggi:
            esito = "PRESO"
        elif tk in tk_slot:
            esito = "GIA_IN_SLOT"
        elif e_pronto:
            esito = "NON_PRESO_SLOT_PIENI" if slot_pieni else "NON_PRESO_REGOLE_PORTAFOGLIO"
        else:
            esito = "IN_AVVICINAMENTO"
        return {
            "ticker": tk,
            "esito": esito,
            "prezzo": _num_o_none(c.get("prezzo_nat")),
            "score": _num_o_none(c.get("score_raw") if c.get("score_raw") is not None else c.get("rampa_score")),
            "s_score": c.get("s_score"),
            "dna_pct": _num_o_none(c.get("dna_pct"), 1),
            "dd60_pct": _num_o_none(c.get("dd60_pct"), 1),
            "rsi": _num_o_none(c.get("rsi"), 1),
            "elite_tn": bool(c.get("elite_tn")),
            "surf": bool(c.get("is_surf")),
            "vision": _vision_compatta(tk),
        }

    pronti = [_voce(c, True) for c in (staff_res.get("panchina_pronta") or []) if isinstance(c, dict)]
    avvic = [_voce(c, False) for c in (staff_res.get("rampa_lancio") or []) if isinstance(c, dict)]
    stats = staff_res.get("stats") or {}
    imbuto = {k: v for k, v in stats.items() if isinstance(v, (int, float))} if isinstance(stats, dict) else {}
    termo = staff_res.get("termometro_watchlist")
    try:
        if len(json.dumps(termo, ensure_ascii=False, default=str)) > 800:
            termo = None
    except Exception:
        termo = None

    payload = {
        "modalita": str(modalita or ""),
        "stato_box": staff_res.get("stato_box"),
        "spy_stato": staff_res.get("spy_stato"),
        "spy_sopra_sma200": staff_res.get("spy_sopra_sma200"),
        "vix": _num_o_none(staff_res.get("vix_now")),
        "termometro": termo,
        "slot": {"occupati": len(slots), "max": max_slot, "tickers": sorted(t for t in tk_slot if t)},
        "pronti_totali": (int(staff_res.get("altri_campioni_count") or 0) + 1) if staff_res.get("campione") else 0,
        "pronti_t1": pronti,
        "in_avvicinamento": avvic,
        "imbuto": imbuto,
        "eventi": [
            {"tipo": ev.get("tipo"), "ticker": ev.get("ticker"), "pnl_netto": _num_o_none(ev.get("pnl_netto_eur"))}
            for ev in (eventi or [])
            if isinstance(ev, dict)
        ],
    }
    _scrivi_sezione_diario_code(data_iso, "palestra", payload)
    print(f"[DIARIO PALESTRA] {data_iso}: pronti={len(pronti)}, avvicinamento={len(avvic)}, slot={len(slots)}/{max_slot}.")


def _registra_diario_cavalli(data_iso, nuovo_s, eventi, vision_map_cp):
    """Registra nel diario la Stalla Cavalli: chi ha scattato / si scalda / è bloccato (con motivo) e i BUY eseguiti."""
    if not isinstance(nuovo_s, dict):
        return
    radar = nuovo_s.get("radar_eod") or {}
    aperte = nuovo_s.get("posizioni_aperte") or {}
    comprati = {
        str(ev.get("ticker") or "").upper()
        for ev in (eventi or [])
        if str(ev.get("tipo") or "").upper() == "BUY"
    }
    marcatori = ("SUPER-SPARK", "Si scalda", "Tema Occupato", "Pausa", "IN CORSA")
    voci = []
    for r in (radar.get("rampa_lancio") or []):
        if not isinstance(r, dict):
            continue
        stato_r = str(r.get("Stato") or "")
        if not any(m in stato_r for m in marcatori):
            continue
        tk = str(r.get("Ticker") or "").upper()
        snap = _estrai_snapshot_vision((vision_map_cp or {}).get(tk)) if isinstance(vision_map_cp, dict) else None
        voci.append({
            "ticker": tk,
            "tema": r.get("Tema"),
            "stato": stato_r,
            "esito": "PRESO" if tk in comprati else ("IN_CORSA" if tk in aperte else "NON_PRESO"),
            "oggi_pct": _num_o_none(r.get("Oggi %")),
            "vol_10gg": _num_o_none(r.get("Vol 10gg")),
            "rsi": _num_o_none(r.get("RSI"), 1),
            "score": r.get("Score"),
            "short_pct": _num_o_none(r.get("Short %"), 1),
            "vision": ({"voto": snap.get("voto"), "semaforo": snap.get("semaforo")} if snap else None),
        })
    payload = {
        "gelo_attivo": bool((nuovo_s.get("stato") or {}).get("gelo_attivo", nuovo_s.get("gelo_attivo", False))),
        "spy_stato": radar.get("spy_stato"),
        "termometro": radar.get("termometro_watchlist") if isinstance(radar.get("termometro_watchlist"), dict) else None,
        "slot": {"occupati": len(aperte), "tickers": sorted(str(k).upper() for k in aperte.keys())},
        "cavalli_in_evidenza": voci[:25],
        "eventi": [
            {"tipo": ev.get("tipo"), "ticker": ev.get("ticker"), "netto": _num_o_none(ev.get("netto_eur"))}
            for ev in (eventi or [])
            if isinstance(ev, dict)
        ],
    }
    _scrivi_sezione_diario_code(data_iso, "cavalli", payload)
    print(f"[DIARIO CAVALLI] {data_iso}: in_evidenza={len(voci)}, slot={len(aperte)}.")


def _estrai_snapshot_vision(v_res):
    """Estrae una fotografia compatta del verdetto AI Vision da salvare nello storico trade."""
    if not isinstance(v_res, dict) or not v_res.get("ok"):
        return None
    return {
        "voto": int(v_res.get("voto") or 0),
        "semaforo": str(v_res.get("semaforo") or ""),
        "pattern": str(v_res.get("pattern") or ""),
        "ostacoli_target": str(v_res.get("ostacoli_target") or ""),
        "sintesi": str(v_res.get("sintesi") or ""),
        "modalita": str(v_res.get("modalita") or ""),
        "rvol": v_res.get("rvol"),
        "n_news_analizzate": int(v_res.get("n_news_analizzate") or 0),
        "modello": str(v_res.get("modello") or ""),
        "data_candela": str(v_res.get("ultima_data_candela") or ""),
    }


def _formatta_msg_cavalli_telegram(ev, val_tot_stalla, vision_map=None):
    """Formatta la notifica Telegram pulita e leggibile in 3 secondi per la Stalla Cavalli Pazzi."""
    tp = str(ev.get("tipo") or "").upper()
    tk = str(ev.get("ticker") or "").upper()
    tema = str(ev.get("tema") or "")
    if tp == "BUY":
        import html as _html_tg
        pr_c = float(ev.get("prezzo") or 0.0)
        tg_c = float(ev.get("taglia") or 0.0)
        qty_c = int(ev.get("azioni") or (int(tg_c // pr_c) if pr_c > 0 else 0))
        righe_extra = []
        nt = ev.get("news_titolo")
        if isinstance(nt, dict) and nt.get("titolo"):
            t_e = _html_tg.escape(str(nt["titolo"]))
            u_e = str(nt.get("url") or "").strip()
            righe_extra.append(f"• News: <a href=\"{_html_tg.escape(u_e)}\">{t_e}</a>" if u_e else f"• News: {t_e}")
        _gu = ev.get("giorni_utili")
        if _gu is not None and 0 <= int(_gu) <= 14:
            righe_extra.append(f"• ⚠️ Utili tra <b>{int(_gu)} gg</b> (informativo, non blocca il segnale)")
        if isinstance(vision_map, dict):
            _v_cp = vision_map.get(tk)
            if isinstance(_v_cp, dict) and _v_cp.get("ok"):
                try:
                    import vision_advisor as _va_cp
                    _rv_cp = _va_cp.formatta_riga_vision_telegram(_v_cp)
                    if _rv_cp:
                        righe_extra.append(_rv_cp)
                except Exception:
                    pass
        blocco_extra = ("\n" + "\n".join(righe_extra)) if righe_extra else ""
        _stp_c = float(ev.get('stop') or 0)
        _az_c = _azione_fineco(f"COMPRA {qty_c} azioni intere @ ${pr_c:.2f} (ordine a mercato), poi imposta Ordine Stop su {qty_c} azioni a ${_stp_c:.2f}.")
        return (
            f"🐎 <b>CAVALLI PAZZI — COMPRA {tk}</b> ({_html_tg.escape(tema)})\n"
            f"<b>{qty_c} azioni intere</b> @ <b>${pr_c:.2f}</b> (Taglia $ {tg_c:,.0f})\n"
            f"• Stop iniziale: <b>${float(ev.get('stop') or 0):.2f}</b>\n"
            f"• Oggi: <b>+{float(ev.get('chg_pct') or 0):.1f}%</b> • Vol: <b>{float(ev.get('vol_ratio') or 0):.2f}×</b> • Score: <b>{ev.get('score', 0)}/100</b>\n"
            f"• Valore Stalla: <b>$ {val_tot_stalla:,.2f}</b>"
            f"{blocco_extra}"
            f"{_az_c}"
        )
    if tp == "BE":
        return (
            f"🛡️ <b>CAVALLI PAZZI — PAREGGIO {tk}</b>\n"
            f"• Nuovo Stop: <b>${float(ev.get('stop') or 0):.2f}</b> ({ev.get('motivo', 'Pareggio')})\n"
            f"• Valore Stalla: <b>$ {val_tot_stalla:,.2f}</b>"
            f"{_azione_fineco('Sposta l Ordine Stop a Pareggio (' + '$' + format(float(ev.get('stop') or 0), '.2f') + ') su tutte le azioni.')}"
        )
    if tp == "TP50":
        return (
            f"💰 <b>CAVALLI PAZZI — VENDI 50% {tk}</b>\n"
            f"• Eseguito @ <b>${float(ev.get('prezzo') or 0):.2f}</b> • <b>Gain Netto: $ {float(ev.get('netto_eur') or 0):+.2f}</b> (post comm. Fineco)\n"
            f"• 2ª metà in Trailing • Valore Stalla: <b>$ {val_tot_stalla:,.2f}</b>"
            f"{_azione_fineco('Vendi il 50% delle azioni (metà posizione) e lascia l altra metà con lo stop a Pareggio.')}"
        )
    if tp == "SELL":
        ico = "🏁" if float(ev.get("netto_eur") or 0) >= 0 else "🛑"
        return (
            f"{ico} <b>CAVALLI PAZZI — VENDI TUTTO {tk}</b> ({ev.get('motivo', '')})\n"
            f"• Chiusa @ <b>${float(ev.get('prezzo') or 0):.2f}</b> • <b>Gain Netto: $ {float(ev.get('netto_eur') or 0):+.2f}</b> (post comm. Fineco)\n"
            f"• Valore Stalla: <b>$ {val_tot_stalla:,.2f}</b>"
            f"{_azione_fineco('Vendi tutte le azioni (se l Ordine Stop non è già scattato da solo).')}"
        )
    return ""


def esegui_stalla_cavalli_eod(bot_token, profili_attivi, forza=False, data_rif_iso=None):
    """Aggiorna automaticamente cavalli_pazzi_tracker.json una volta al giorno a chiusura Wall Street (21:37 IT)."""
    try:
        import cavalli_pazzi as cp
    except Exception as ex:
        print(f"[CAVALLI] Impossibile importare cavalli_pazzi: {ex}")
        return False

    oggi_iso_cp = str(data_rif_iso or _ultima_seduta_usa_conclusa_iso() or _now_italia().strftime("%Y-%m-%d"))[:10]
    raw_s = _carica_json(CAVALLI_TRACKER_FILE.name, cp.stato_iniziale_stalla())
    nuovo_s, eventi, modificato = cp.esegui_giro_stalla_eod(
        raw_s,
        data_rif_iso=oggi_iso_cp,
        forza=forza,
    )
    if modificato:
        _salva_cavalli_tracker(nuovo_s)
        val_tot, _, gain_e, gain_p, _ = cp.calcola_valore_totale_stalla(nuovo_s)
        print(
            f"[CAVALLI] cavalli_pazzi_tracker.json aggiornato "
            f"(slot={len(nuovo_s['posizioni_aperte'])}/{cp.MAX_SLOT_STALLA}, eventi={len(eventi)}, "
            f"val=${val_tot:.2f} [{gain_p:+.1f}%])."
        )
    else:
        print("[CAVALLI] Nessuna variazione da salvare.")

    # Scatta una fotografia AI Vision SOLO quando Cavalli Pazzi esegue un BUY (~2 volte/mese, costo ~0)
    vision_map_cp = {}
    buy_events_cp = [ev for ev in (eventi or []) if str(ev.get("tipo") or "").upper() == "BUY" and ev.get("ticker")]
    if buy_events_cp:
        try:
            sys.path.insert(0, str(BASE_DIR))
            import vision_advisor as _va_cp_in
            if _va_cp_in.get_gemini_api_key():
                _salva_cp_vis = False
                for _ev_b in buy_events_cp:
                    _tk_b = str(_ev_b.get("ticker") or "").upper().strip()
                    _v_res = _va_cp_in.analizza_titolo_vision(
                        _tk_b,
                        entry=_ev_b.get("prezzo"),
                        gruppo="CAVALLI_PAZZI",
                        modalita="LIVE",
                    )
                    if isinstance(_v_res, dict) and _v_res.get("ok"):
                        vision_map_cp[_tk_b] = _v_res
                        _pos_b = (nuovo_s.get("posizioni_aperte") or {}).get(_tk_b)
                        _snap_b = _estrai_snapshot_vision(_v_res)
                        if isinstance(_pos_b, dict) and _snap_b:
                            _pos_b["vision_ingresso"] = _snap_b
                            _salva_cp_vis = True
                if _salva_cp_vis:
                    _salva_cavalli_tracker(nuovo_s)
        except Exception as _ex_vcp:
            print(f"[VISION CAVALLI] Errore non bloccante: {_ex_vcp}")

        # Salva lo snapshot insider_ingresso sui nuovi BUY Cavalli privi di fotografia Insider
        try:
            _cik_cp = _scarica_mappa_cik_sec()
            _salva_cp_ins = False
            for _ev_bi in buy_events_cp:
                _tk_bi = str(_ev_bi.get("ticker") or "").upper().strip()
                _pos_bi = (nuovo_s.get("posizioni_aperte") or {}).get(_tk_bi)
                if isinstance(_pos_bi, dict) and not isinstance(_pos_bi.get("insider_ingresso"), dict):
                    _pos_bi["insider_ingresso"] = _estrai_snapshot_insider_90gg(_tk_bi, cik_map=_cik_cp)
                    _salva_cp_ins = True
            if _salva_cp_ins:
                _salva_cavalli_tracker(nuovo_s)
        except Exception as _ex_icp:
            print(f"[INSIDER CAVALLI] Errore non bloccante: {_ex_icp}")

    # Scatola Nera 2027: registra nel diario la seduta Cavalli (zero chiamate extra, mai bloccante)
    try:
        _registra_diario_cavalli(oggi_iso_cp, nuovo_s, eventi, vision_map_cp)
    except Exception as _ex_dc:
        print(f"[DIARIO CAVALLI] Errore non bloccante: {_ex_dc}")

    inviati_cp = 0
    fabio_entry = (profili_attivi or {}).get("fabio")
    if eventi and bot_token and fabio_entry:
        _, cid_fabio = fabio_entry
        val_tot, _, _, _, _ = cp.calcola_valore_totale_stalla(nuovo_s)
        for ev in eventi:
            msg = _formatta_msg_cavalli_telegram(ev, val_tot, vision_map=vision_map_cp)
            if msg:
                ok_tg = _invia_telegram(bot_token, cid_fabio, msg)
                if ok_tg:
                    inviati_cp += 1
                print(f"[CAVALLI] Telegram Fabio ({ev.get('tipo')} {ev.get('ticker')}): {'OK' if ok_tg else 'ERRORE'}")
    if inviati_cp > 0:
        oggi_cp_iso = str(data_rif_iso or nuovo_s.get("ultima_data_eod") or _now_italia().strftime("%Y-%m-%d"))[:10]
        st_tmp = _carica_json(STATE_FILE.name, {})
        if isinstance(st_tmp, dict):
            st_tmp.setdefault("fabio", {})["ultimo_evento_eod_data"] = oggi_cp_iso
            _salva_stato(st_tmp)
    return modificato


def _data_giro_eod_serale_iso(trk_dict, chiave=None):
    """
    Estrae la data ISO YYYY-MM-DD dal timestamp italiano 'aggiornato_il' ('DD/MM/YYYY HH:MM')
    solo se il giro EOD è avvenuto nella fascia serale (>= 18:35 IT, inclusi orari ridotti NYSE).
    Evita che un disallineamento sulla candela SPY ritardi al mattino dopo il messaggio 'Tutto OK'.
    """
    if not isinstance(trk_dict, dict):
        return ""
    src = trk_dict.get(chiave) if (chiave and isinstance(trk_dict.get(chiave), dict)) else trk_dict
    raw_ts = str((src or {}).get("aggiornato_il") or "").strip()
    if not raw_ts:
        return ""
    try:
        dt_p = datetime.strptime(raw_ts[:16], "%d/%m/%Y %H:%M")
        if (dt_p.hour * 60 + dt_p.minute) >= (18 * 60 + 35):
            return dt_p.strftime("%Y-%m-%d")
    except Exception:
        return ""
    return ""


def _invia_heartbeat_serale_tutto_ok(bot_token, state, profili_attivi, target_iso):
    """
    Se il controllo EOD della seduta USA target_iso è stato completato sia su Palestra sia su Cavalli Pazzi
    e NON è scattata alcuna operazione/notifica EOD, invia 1 solo messaggio serale di conferma a Fabio
    così ha sempre la certezza che MATRIX è attivo e presidia il mercato.
    """
    fabio_entry = (profili_attivi or {}).get("fabio")
    if not bot_token or not fabio_entry or not target_iso:
        return False
    if not isinstance(state, dict):
        return False

    f_st = state.setdefault("fabio", {})
    if str(f_st.get("ultimo_heartbeat_eod") or "") >= target_iso:
        return False

    # Ricarica da disco per vedere anche eventuali flag scritti dalle funzioni EOD
    st_disk = _carica_json(STATE_FILE.name, {})
    ult_ev_disk = str(((st_disk or {}).get("fabio") or {}).get("ultimo_evento_eod_data") or "")
    ult_ev_mem = str(f_st.get("ultimo_evento_eod_data") or "")
    if ult_ev_disk >= target_iso or ult_ev_mem >= target_iso:
        f_st["ultimo_evento_eod_data"] = max(ult_ev_disk, ult_ev_mem)
        f_st["ultimo_heartbeat_eod"] = target_iso
        return True

    trk_pal = _carica_json(STAFFETTA_TRACKER_FILE.name, {})
    trk_cav = _carica_json(CAVALLI_TRACKER_FILE.name, {})
    chk_pal = str((trk_pal or {}).get("ultimo_check_data") or "")[:10]
    chk_cav = str((trk_cav or {}).get("ultima_data_eod") or "")[:10]
    # Cavalli ancorati all'ultima candela SPY (a Wall Street ancora aperta può restare indietro di un giorno):
    # se il giro EOD è stato eseguito oggi dopo le 18:35 IT lo consideriamo valido per la seduta target
    chk_cav = max(chk_cav, _data_giro_eod_serale_iso(trk_cav))
    chk_pal = max(chk_pal, _data_giro_eod_serale_iso(trk_pal, chiave="radar_eod"))
    if chk_pal < target_iso or chk_cav < target_iso:
        # Attende che entrambi i check EOD della seduta siano registrati
        return False

    termo_d = (((trk_cav or {}).get("radar_eod") or {}).get("termometro_watchlist")) or (
        ((trk_pal or {}).get("radar_eod") or {}).get("termometro_watchlist")
    )
    if isinstance(termo_d, dict) and termo_d.get("disponibile"):
        _ma10_hb = float(termo_d.get("pct_ma10") or 0.0)
        _oggi_hb = float(termo_d.get("pct_oggi") or 0.0)
        if termo_d.get("in_gelo"):
            termo_txt = f"🧊 CAVALLI IN PAUSA — Media 10gg {_ma10_hb:.0f}% (riparte sopra 35% • oggi {_oggi_hb:.0f}%)"
        else:
            termo_txt = f"🟢 CAVALLI OPERATIVI — Media 10gg {_ma10_hb:.0f}% (pausa sotto 30% • oggi {_oggi_hb:.0f}%)"
    else:
        termo_txt = str((termo_d or {}).get("badge") or "N/D") if isinstance(termo_d, dict) else "N/D"

    # Sintesi posizioni aperte Palestra
    slots_p = list((trk_pal or {}).get("slots_attivi") or [])
    if (not slots_p) and isinstance((trk_pal or {}).get("trade_attivo"), dict) and trk_pal["trade_attivo"].get("ticker"):
        slots_p = [trk_pal["trade_attivo"]]
    max_sl_p = int((trk_pal or {}).get("max_slot") or 1)
    if slots_p:
        pal_pos_txt = ", ".join([f"{s.get('ticker')} (T{int(s.get('tranche_corrente') or 1)}/{int(s.get('tranche_max') or 3)} • {float(s.get('pnl_live_pct') or 0):+.1f}%)" for s in slots_p])
        pal_riga = f"{len(slots_p)}/{max_sl_p} slot attivi: <b>{pal_pos_txt}</b>"
    else:
        pal_riga = f"0/{max_sl_p} slot attivi (in attesa in cassa)"

    # Sintesi posizioni aperte Cavalli Pazzi
    ap_c = (trk_cav or {}).get("posizioni_aperte") or {}
    if isinstance(ap_c, dict) and ap_c:
        cav_pos_txt = ", ".join([f"{k}" for k in sorted(ap_c.keys())])
        cav_riga = f"{len(ap_c)}/2 in corsa: <b>{cav_pos_txt}</b>"
    else:
        cav_riga = "0/2 in corsa (nessun Super-Spark oggi)"

    # Sintesi opzionale AI Vision se presente in vision_cache.json
    riga_vis_hb = ""
    try:
        vis_cache_hb = _carica_json(VISION_CACHE_FILE.name, {})
        vis_res_hb = (vis_cache_hb or {}).get("risultati") or {}
        if isinstance(vis_res_hb, dict) and vis_res_hb:
            tks_hb = []
            rad_p = (trk_pal or {}).get("radar_eod") or {}
            for _r in (rad_p.get("panchina_pronta") or []) + (rad_p.get("rampa_lancio") or []):
                if isinstance(_r, dict) and _r.get("ticker"):
                    _tk_u = str(_r["ticker"]).upper().strip()
                    if _tk_u not in tks_hb:
                        tks_hb.append(_tk_u)
            pezzi_vis = []
            for _tk_u in tks_hb[:3]:
                _vr = vis_res_hb.get(_tk_u)
                if isinstance(_vr, dict) and _vr.get("ok"):
                    _em = "🟢" if _vr.get("semaforo") == "VERDE" else ("🔴" if _vr.get("semaforo") == "ROSSO" else "🟠")
                    pezzi_vis.append(f"<b>{_tk_u}</b> {_em} {int(_vr.get('voto') or 0)}/10")
            if pezzi_vis:
                riga_vis_hb = "\n• 👁️ Vision: " + ", ".join(pezzi_vis)
    except Exception:
        riga_vis_hb = ""

    _, cid_fabio = fabio_entry
    now_lbl = _now_italia().strftime("%d/%m/%Y %H:%M")
    msg_hb = (
        f"✅ <b>MATRIX PRO — Check Serale Tutto OK ({now_lbl})</b>\n"
        f"Controllo automatico EOD completato sulla seduta <b>{target_iso}</b>: "
        f"<b>nessuna operazione richiesta stasera</b> (condizioni di ingresso/uscita non presenti).\n"
        f"• 🌡️ Watchlist: <b>{termo_txt}</b>\n"
        f"• 🧪 Palestra: {pal_riga}\n"
        f"• 🐎 Cavalli Pazzi: {cav_riga}"
        f"{riga_vis_hb}"
    )
    if _invia_telegram(bot_token, cid_fabio, msg_hb):
        f_st["ultimo_heartbeat_eod"] = target_iso
        print(f"[HEARTBEAT EOD] Messaggio serale 'Tutto OK' inviato a Fabio per seduta {target_iso}.")
        return True
    return False


def _recupera_cavalli_se_mancante(bot_token, profili_attivi, now_it):
    """Paracadute anti-ritardo GitHub Actions: aggiorna la Stalla se l'ultima seduta USA manca."""
    target_iso = _ultima_seduta_usa_conclusa_iso(now_it)
    trk_raw = _carica_json(CAVALLI_TRACKER_FILE.name, {})
    ultima_reg = str(trk_raw.get("ultima_data_eod") or "") if isinstance(trk_raw, dict) else ""
    if ultima_reg >= target_iso:
        return False
    print(f"[CAVALLI] Recupero automatico seduta {target_iso} (ultima registrata: {ultima_reg or 'mai'}).")
    return esegui_stalla_cavalli_eod(bot_token, profili_attivi, forza=False, data_rif_iso=target_iso)


def _aggiorna_vision_cache_da_radar(radar_eod_snap, trk_pal, ohlc_map=None, modalita="EOD", max_titoli=12, data_rif_iso=None):
    """
    Analizza con AI Vision (vision_advisor.py) i soli titoli caldi della Palestra
    (Panchina Pronta, Slot attivi e In Avvicinamento) e aggiorna vision_cache.json.
    100% fail-safe: se manca GEMINI_API_KEY o la rete non risponde, ritorna {}.
    """
    try:
        sys.path.insert(0, str(BASE_DIR))
        import vision_advisor as va
        if not va.get_gemini_api_key():
            print("[VISION] GEMINI_API_KEY assente: salto analisi grafica.")
            return {}

        candidati = []
        visti = set()

        def _aggiungi(tk, gruppo, entry=None, target_15=None, t2=None, dna=None):
            tk_u = str(tk or "").upper().strip()
            if not tk_u or tk_u in visti or len(candidati) >= max_titoli:
                return
            visti.add(tk_u)
            df_c = ohlc_map.get(tk_u) if isinstance(ohlc_map, dict) else None
            candidati.append({
                "ticker": tk_u,
                "gruppo": gruppo,
                "df_ohlcv": df_c,
                "entry": entry,
                "target_15": target_15,
                "t2": t2,
                "dna": dna,
            })

        rad = radar_eod_snap if isinstance(radar_eod_snap, dict) else {}
        for r in (rad.get("panchina_pronta") or []):
            if isinstance(r, dict):
                _aggiungi(
                    r.get("ticker"),
                    "PANCHINA",
                    entry=r.get("entry_nat") or r.get("prezzo_nat"),
                    target_15=r.get("target_15_nat"),
                    t2=r.get("livello_t2_nat"),
                    dna=r.get("dna_pct"),
                )

        trk = trk_pal if isinstance(trk_pal, dict) else {}
        for s in (trk.get("slots_attivi") or []):
            if isinstance(s, dict):
                _aggiungi(
                    s.get("ticker"),
                    "SLOT_PALESTRA",
                    entry=s.get("pmc_nat") or s.get("entry_nat"),
                    target_15=s.get("target_15_nat"),
                    t2=s.get("livello_t2_nat"),
                    dna=s.get("dna_pct"),
                )

        for r in (rad.get("rampa_lancio") or []):
            if isinstance(r, dict):
                _aggiungi(
                    r.get("ticker"),
                    "AVVICINAMENTO",
                    dna=r.get("dna_pct"),
                )

        if not candidati:
            print("[VISION] Nessun candidato caldo da analizzare.")
            return {}

        print(f"[VISION] Avvio analisi {modalita} su {len(candidati)} titoli: {[c['ticker'] for c in candidati]}...")
        res_batch = va.analizza_batch_vision(candidati, max_workers=3, modalita=modalita)
        ok_map = {k: v for k, v in res_batch.items() if isinstance(v, dict) and v.get("ok")}
        if ok_map:
            cache = va.carica_vision_cache(VISION_CACHE_FILE)
            ris_correnti = cache.get("risultati") or {}
            ris_correnti.update(ok_map)
            cache["risultati"] = ris_correnti
            cache["modalita_ultimo_giro"] = modalita
            if data_rif_iso:
                cache["ultima_data_eod"] = str(data_rif_iso)[:10]
            va.salva_vision_cache(cache, VISION_CACHE_FILE)
        print(f"[VISION] Completato ({modalita}): {len(ok_map)}/{len(candidati)} verdetti salvati in {VISION_CACHE_FILE.name}.")
        return ok_map
    except Exception as ex:
        print(f"[VISION] Errore non bloccante: {ex}")
        return {}


def _aggiorna_vision_eod_a_bocce_ferme_se_serve(now_it=None):
    """
    Secondo passaggio automatico a borsa USA chiusa (dopo 22:05 IT, o 19:05 IT in orario ridotto):
    se vision_cache.json non ha ancora i verdetti EOD definitivi per la seduta target,
    aggiorna la cache da staffetta_tracker.json senza inviare Telegram.
    """
    dt_cur = now_it if now_it is not None else _now_italia()
    d_cur = dt_cur.date()
    hm = dt_cur.hour * 60 + dt_cur.minute
    _, orari_ridotti = _get_calendario_nyse_anno(d_cur.year)
    soglia_eod = (19 * 60 + 5) if (d_cur in orari_ridotti) else (22 * 60 + 5)
    if hm < soglia_eod and d_cur.weekday() < 5:
        return False

    target_iso = _ultima_seduta_usa_conclusa_iso(dt_cur)
    cache = _carica_json(VISION_CACHE_FILE.name, {})
    ult_eod = str((cache or {}).get("ultima_data_eod") or "")[:10] if isinstance(cache, dict) else ""
    ult_mod = str((cache or {}).get("modalita_ultimo_giro") or "").upper() if isinstance(cache, dict) else ""
    if ult_eod >= target_iso and ult_mod == "EOD":
        return False

    trk_pal = _carica_json(STAFFETTA_TRACKER_FILE.name, {})
    rad = (trk_pal or {}).get("radar_eod") if isinstance(trk_pal, dict) else None
    if not isinstance(rad, dict):
        return False
    res = _aggiorna_vision_cache_da_radar(rad, trk_pal, ohlc_map=None, modalita="EOD", data_rif_iso=target_iso)
    return bool(res)


# ==============================================================================
# 6b. ALERT TELEGRAM ACQUISTI INSIDER SEC FORM 4 (PALESTRA & CAVALLI)
# ==============================================================================

SEC_INSIDER_HEADERS = {
    "User-Agent": "MatrixProScanner/1.0 (fabio.matrix.scanner@gmail.com)",
    "Accept-Encoding": "gzip, deflate",
}
SOGLIA_MIN_INSIDER_USD = 100000.0
GIORNI_FINESTRA_INSIDER = 30


def _carica_mappa_ticker_scuderia():
    """Restituisce {TICKER: ['🏛️ PALESTRA', '🐎 CAVALLI']} dalle scuderie ufficiali."""
    mappa = {}

    def _aggiungi(tk, label):
        t = str(tk or "").strip().upper()
        if not t or t.startswith("^"):
            return
        lst = mappa.setdefault(t, [])
        if label not in lst:
            lst.append(label)

    # 1) Palestra da impostazioni.json (stringa lista_ticker_default separata da virgole/spazi)
    imp = _carica_json("impostazioni.json", {})
    if isinstance(imp, dict):
        wl_raw = imp.get("lista_ticker_default") or ""
        if isinstance(wl_raw, str) and wl_raw.strip():
            for tk in re.split(r"[,;\s\n]+", wl_raw):
                _aggiungi(tk, "🏛️ PALESTRA")
        else:
            lista_pal = imp.get("watchlist_personalizzata") or imp.get("lista_titoli") or []
            if isinstance(lista_pal, list):
                for tk in lista_pal:
                    _aggiungi(tk, "🏛️ PALESTRA")

    # 2) Cavalli Pazzi da cavalli_pazzi_tracker.json (con fallback alla costante del modulo)
    trk_cav = _carica_json(CAVALLI_TRACKER_FILE.name, {})
    scuderia = (trk_cav or {}).get("scuderia") if isinstance(trk_cav, dict) else None
    if isinstance(scuderia, dict) and scuderia:
        for tk in scuderia.keys():
            _aggiungi(tk, "🐎 CAVALLI")
    elif isinstance(scuderia, list) and scuderia:
        for item in scuderia:
            if isinstance(item, dict):
                _aggiungi(item.get("ticker") or item.get("Ticker"), "🐎 CAVALLI")
            else:
                _aggiungi(item, "🐎 CAVALLI")
    else:
        try:
            import cavalli_pazzi as _cp_mod
            for tk in getattr(_cp_mod, "SCUDERIA_CAVALLI_PAZZI", {}).keys():
                _aggiungi(tk, "🐎 CAVALLI")
        except Exception:
            pass

    return mappa


def _scarica_mappa_cik_sec():
    """Scarica la mappa ufficiale ticker -> CIK (10 cifre) da SEC EDGAR."""
    try:
        r = requests.get(
            "https://www.sec.gov/files/company_tickers.json",
            headers=SEC_INSIDER_HEADERS,
            timeout=15,
        )
        if r.status_code != 200:
            print(f"[INSIDER] Errore HTTP {r.status_code} su company_tickers.json SEC.")
            return {}
        data = r.json() or {}
        out = {}
        for _, rec in data.items():
            tk = str(rec.get("ticker") or "").strip().upper()
            cik = str(rec.get("cik_str") or "").strip()
            if tk and cik:
                out[tk] = cik.zfill(10)
        return out
    except Exception as e:
        print(f"[INSIDER] Errore download mappa CIK SEC: {e}")
        return {}


def _estrai_acquisti_sec_recenti(ticker, cik_10, giorni=GIORNI_FINESTRA_INSIDER, soglia_usd=SOGLIA_MIN_INSIDER_USD, max_docs=6):
    """Estrae e aggrega per (data, insider) i Form 4 Codice P recenti >= soglia_usd."""
    tk_up = str(ticker or "").strip().upper()
    if not tk_up or not cik_10:
        return []
    oggi_d = _now_italia().date()
    cutoff_tx = oggi_d - timedelta(days=int(giorni))
    cutoff_filing = oggi_d - timedelta(days=int(giorni) + 7)
    try:
        time.sleep(0.11)
        r_sub = requests.get(
            f"https://data.sec.gov/submissions/CIK{cik_10}.json",
            headers=SEC_INSIDER_HEADERS,
            timeout=10,
        )
        if r_sub.status_code != 200:
            return []
        sub = r_sub.json() or {}
        recent = (sub.get("filings") or {}).get("recent") or {}
        forms = recent.get("form") or []
        f_dates = recent.get("filingDate") or []
        accs = recent.get("accessionNumber") or []
        docs = recent.get("primaryDocument") or []

        # Aggrega eventuali tranche multiple dello stesso insider nello stesso giorno
        aggregati = {}
        analizzati = 0
        for form, f_date, acc, doc in zip(forms, f_dates, accs, docs):
            if str(form or "").strip().upper() != "4":
                continue
            try:
                fd_obj = date.fromisoformat(str(f_date)[:10])
            except Exception:
                continue
            if fd_obj < cutoff_filing:
                break
            if analizzati >= max_docs:
                break
            doc_clean = str(doc or "").split("/")[-1].strip()
            if not doc_clean.lower().endswith(".xml"):
                continue
            analizzati += 1
            acc_nodash = str(acc or "").replace("-", "").strip()
            url_xml = f"https://www.sec.gov/Archives/edgar/data/{int(cik_10)}/{acc_nodash}/{doc_clean}"
            try:
                time.sleep(0.11)
                r_xml = requests.get(url_xml, headers=SEC_INSIDER_HEADERS, timeout=10)
                if r_xml.status_code != 200:
                    continue
                root = ET.fromstring(r_xml.content)
            except Exception:
                continue

            nome_ins = (root.findtext(".//reportingOwner/reportingOwnerId/rptOwnerName") or "Insider").strip()
            ruolo_parts = []
            officer_title = (root.findtext(".//reportingOwner/reportingOwnerRelationship/officerTitle") or "").strip()
            is_dir = (root.findtext(".//reportingOwner/reportingOwnerRelationship/isDirector") or "").strip() in ("1", "true", "True")
            is_10p = (root.findtext(".//reportingOwner/reportingOwnerRelationship/isTenPercentOwner") or "").strip() in ("1", "true", "True")
            if officer_title:
                ruolo_parts.append(officer_title)
            if is_dir and not officer_title:
                ruolo_parts.append("Director")
            if is_10p:
                ruolo_parts.append("10% Owner")
            ruolo_txt = " / ".join(ruolo_parts) if ruolo_parts else "Insider"

            for tx in root.findall(".//nonDerivativeTransaction"):
                code = (tx.findtext(".//transactionCoding/transactionCode") or "").strip().upper()
                if code != "P":
                    continue
                tx_date = (tx.findtext(".//transactionDate/value") or "").strip()[:10]
                if tx_date:
                    try:
                        if date.fromisoformat(tx_date) < cutoff_tx:
                            continue
                    except Exception:
                        pass
                try:
                    shares = float((tx.findtext(".//transactionAmounts/transactionShares/value") or "0").strip())
                except Exception:
                    shares = 0.0
                try:
                    price = float((tx.findtext(".//transactionAmounts/transactionPricePerShare/value") or "0").strip())
                except Exception:
                    price = 0.0
                if shares <= 0 or price <= 0:
                    continue
                imp_usd = shares * price
                k_agg = (tx_date or str(f_date)[:10], nome_ins.lower()[:28])
                if k_agg not in aggregati:
                    aggregati[k_agg] = {
                        "ticker": tk_up,
                        "data": tx_date or str(f_date)[:10],
                        "insider": nome_ins[:36],
                        "ruolo": ruolo_txt[:30],
                        "azioni": 0.0,
                        "importo_usd": 0.0,
                    }
                aggregati[k_agg]["azioni"] += shares
                aggregati[k_agg]["importo_usd"] += imp_usd

        risultati = []
        for k_agg, rec in aggregati.items():
            if rec["importo_usd"] < float(soglia_usd) or rec["azioni"] <= 0:
                continue
            p_med = rec["importo_usd"] / rec["azioni"]
            rec["prezzo_medio"] = round(p_med, 4)
            rec["chiave"] = f"{tk_up}|{rec['data']}|{k_agg[1]}"
            risultati.append(rec)
        return risultati
    except Exception:
        return []


def _estrai_snapshot_insider_90gg(ticker, cik_map=None):
    """Restituisce uno snapshot compatto degli acquisti SEC Form 4 (Codice P >= $50k) negli ultimi 90gg."""
    vuoto = {"has_insider": False, "buys_90gg": 0, "importo_usd": 0.0, "prezzo_medio": 0.0, "data_ultimo": ""}
    try:
        tk_u = str(ticker or "").strip().upper()
        if not tk_u:
            return vuoto
        cmap = cik_map if isinstance(cik_map, dict) else _scarica_mappa_cik_sec()
        cik_10 = cmap.get(tk_u)
        if not cik_10:
            return vuoto
        acqs = _estrai_acquisti_sec_recenti(tk_u, cik_10, giorni=90, soglia_usd=50000.0, max_docs=6)
        if not acqs:
            return vuoto
        imp_tot = sum(float(x.get("importo_usd") or 0.0) for x in acqs)
        az_tot = sum(float(x.get("azioni") or 0.0) for x in acqs)
        px_med = (imp_tot / az_tot) if az_tot > 0 else 0.0
        dt_ult = max(str(x.get("data") or "") for x in acqs)
        return {
            "has_insider": True,
            "buys_90gg": len(acqs),
            "importo_usd": round(imp_tot, 2),
            "prezzo_medio": round(px_med, 4),
            "data_ultimo": dt_ult,
        }
    except Exception:
        return vuoto


def esegui_controllo_insider_palestra_cavalli(bot_token, state, profili_attivi, forza=False, data_rif_iso=None):
    """Invia a Fabio su Telegram i nuovi acquisti reali SEC Form 4 (Codice P >= $100k) su Palestra e Cavalli."""
    info_fabio = profili_attivi.get("fabio") if isinstance(profili_attivi, dict) else None
    if not info_fabio:
        print("[INSIDER] Chat ID Fabio non configurato: uscita.")
        return False
    _, cid_fabio = info_fabio

    if not data_rif_iso:
        data_rif_iso = _now_italia().date().isoformat()
    if (not forza) and state.get("ultimo_check_insider_iso") == data_rif_iso:
        return False

    mappa_scuderia = _carica_mappa_ticker_scuderia()
    if not mappa_scuderia:
        print("[INSIDER] Nessun titolo trovato in Palestra/Cavalli.")
        return False

    cik_map = _scarica_mappa_cik_sec()
    if not cik_map:
        return False

    notificati = state.get("insider_notificati")
    if not isinstance(notificati, dict):
        notificati = {}
    is_foto_iniziale = len(notificati) == 0

    tickers_da_ctrl = sorted([tk for tk in mappa_scuderia.keys() if tk in cik_map])
    print(f"[INSIDER] Scansione SEC Form 4 su {len(tickers_da_ctrl)}/{len(mappa_scuderia)} titoli Palestra/Cavalli...")

    nuovi = []
    for tk in tickers_da_ctrl:
        acquisti = _estrai_acquisti_sec_recenti(
            tk,
            cik_map[tk],
            giorni=GIORNI_FINESTRA_INSIDER,
            soglia_usd=SOGLIA_MIN_INSIDER_USD,
        )
        for acq in acquisti:
            if acq["chiave"] not in notificati:
                acq["scuderie"] = " • ".join(mappa_scuderia.get(tk) or [])
                nuovi.append(acq)

    # Pota eventuali chiavi più vecchie di 120 giorni dallo stato
    cutoff_pota = (_now_italia().date() - timedelta(days=120)).isoformat()
    notificati = {k: v for k, v in notificati.items() if str(v or "") >= cutoff_pota}

    if not nuovi:
        print("[INSIDER] Nessun nuovo acquisto SEC Form 4 >= $100.000 rilevato.")
        if forza:
            msg_vuoto = (
                "🕵️ <b>FOTOGRAFIA INIZIALE INSIDER SEC</b>\n"
                f"Nessun acquisto reale (Codice P ≥ $100.000) rilevato negli ultimi {GIORNI_FINESTRA_INSIDER} giorni "
                f"sui {len(tickers_da_ctrl)} titoli di Palestra e Cavalli.\n\n"
                "ℹ️ <i>Il controllo resterà attivo ogni sera a mercati chiusi (22:12 IT).</i>"
            )
            _invia_telegram(bot_token, cid_fabio, msg_vuoto)
        state["insider_notificati"] = notificati
        state["ultimo_check_insider_iso"] = data_rif_iso
        return True

    # Scarica il prezzo attuale dei soli titoli con acquisti insider
    tickers_hit = sorted(list({x["ticker"] for x in nuovi}))
    mappa_ohlc, _ = _scarica_batch_ohlc(tickers_hit, period="5d")
    prezzi_att = {}
    for tk in tickers_hit:
        try:
            df_tk = mappa_ohlc.get(tk) if isinstance(mappa_ohlc, dict) else None
            if df_tk is not None and not df_tk.empty and "Close" in df_tk.columns:
                c_ok = df_tk["Close"].dropna()
                if not c_ok.empty:
                    prezzi_att[tk] = float(c_ok.iloc[-1])
        except Exception:
            pass

    nuovi.sort(key=lambda x: (x.get("data", ""), float(x.get("importo_usd", 0.0))), reverse=True)

    titolo_msg = (
        f"🕵️ <b>FOTOGRAFIA INIZIALE INSIDER SEC (ultimi {GIORNI_FINESTRA_INSIDER}gg)</b>"
        if is_foto_iniziale
        else "🕵️ <b>NUOVI ACQUISTI INSIDER SEC (Palestra &amp; Cavalli)</b>"
    )
    nota_finale = (
        "\nℹ️ <i>Solo acquisti reali sul mercato aperto (SEC Form 4 Codice P ≥ $100.000). "
        "Ogni acquisto viene segnalato una sola volta.</i>"
    )

    blocchi = []
    for x in nuovi:
        az_s = f"{x['azioni']:,.0f}" if x["azioni"] >= 10 else f"{x['azioni']:,.2f}"
        riga_px = ""
        p_now = prezzi_att.get(x["ticker"])
        if p_now and p_now > 0 and x["prezzo_medio"] > 0:
            dist_pct = ((p_now / x["prezzo_medio"]) - 1.0) * 100.0
            riga_px = f"\n📈 Attuale: <b>${p_now:,.2f}</b> (<code>{dist_pct:+.1f}%</code> dal prezzo insider)"
        blocco = (
            f"<b>{x['ticker']}</b> ({x['scuderie']}) • {x['data']}\n"
            f"👤 {x['insider']} ({x['ruolo']})\n"
            f"💰 <b>${x['importo_usd']:,.0f}</b> ({az_s} az. @ ${x['prezzo_medio']:,.2f})"
            f"{riga_px}"
        )
        blocchi.append(blocco)

    messaggi = []
    corrente = titolo_msg + "\n\n"
    for b in blocchi:
        if len(corrente) + len(b) + len(nota_finale) + 4 > 3600:
            messaggi.append(corrente.strip())
            corrente = titolo_msg + " (segue)\n\n"
        corrente += b + "\n\n"
    corrente += nota_finale.strip()
    messaggi.append(corrente.strip())

    tutti_ok = True
    for m in messaggi:
        if not _invia_telegram(bot_token, cid_fabio, m):
            tutti_ok = False

    if tutti_ok:
        for x in nuovi:
            notificati[x["chiave"]] = data_rif_iso
        state["insider_notificati"] = notificati
        state["ultimo_check_insider_iso"] = data_rif_iso
        print(f"[INSIDER] Inviati {len(nuovi)} acquisti insider a Fabio ({len(messaggi)} msg).")
        return True
    print("[INSIDER] Errore invio Telegram: chiavi non marcate come notificate.")
    return False


# ==============================================================================
# 7. ENTRYPOINT CLI (--mode auto|intraday|sabato|staffetta|vision|insider|test)
# ==============================================================================

def main():
    parser = argparse.ArgumentParser(description="MATRIX PRO — Monitor Telegram Headless")
    parser.add_argument(
        "--mode",
        choices=("auto", "intraday", "sabato", "staffetta", "vision", "insider", "test"),
        default="auto",
        help="Modalità di esecuzione (default: auto guidata da Europe/Rome).",
    )
    args = parser.parse_args()

    bot_token = str(os.environ.get("TELEGRAM_BOT_TOKEN") or "").strip()
    if not bot_token and args.mode not in ("staffetta", "vision"):
        print("[MONITOR] TELEGRAM_BOT_TOKEN non configurato: uscita pulita.")
        return 0

    profili_attivi = {}
    for u_key, prof in PROFILI_MONITOR.items():
        cid = str(os.environ.get(prof["env_chat_id"]) or "").strip()
        if cid:
            profili_attivi[u_key] = (prof, cid)

    if not profili_attivi and args.mode not in ("staffetta", "vision"):
        print("[MONITOR] Nessun TELEGRAM_CHAT_ID_* configurato: uscita pulita.")
        return 0

    now_it = _now_italia()
    oggi_d = now_it.date()
    hm = now_it.hour * 60 + now_it.minute

    if args.mode == "vision":
        trk_pal = _carica_json(STAFFETTA_TRACKER_FILE.name, {})
        rad = (trk_pal or {}).get("radar_eod") if isinstance(trk_pal, dict) else None
        _aggiorna_vision_cache_da_radar(rad, trk_pal, ohlc_map=None, modalita="EOD", data_rif_iso=_ultima_seduta_usa_conclusa_iso(now_it))
        return 0

    if args.mode == "test":
        for u_key, (prof, cid) in profili_attivi.items():
            msg_test = (
                f"✅ <b>MATRIX PRO Monitor Telegram attivo!</b>\n"
                f"Ciao {prof['nome']}, collegamento verificato il <b>{now_it.strftime('%d/%m/%Y %H:%M')}</b> (ora italiana).\n"
                f"Riceverai in automatico: Protezione Profitti Spot (T1/T2), Gain Spot &gt;= € 100 netti e Report del Sabato."
            )
            ok = _invia_telegram(bot_token, cid, msg_test)
            print(f"[TEST] {u_key}: {'OK' if ok else 'ERRORE'}")
        return 0

    if args.mode == "insider":
        state_ins = _carica_json(STATE_FILE.name, {})
        if not isinstance(state_ins, dict):
            state_ins = {}
        if esegui_controllo_insider_palestra_cavalli(
            bot_token,
            state_ins,
            profili_attivi,
            forza=True,
            data_rif_iso=oggi_d.isoformat(),
        ):
            _salva_stato(state_ins)
        return 0

    if args.mode == "staffetta":
        esegui_palestra_staffetta_eod(bot_token, profili_attivi, forza=True)
        esegui_stalla_cavalli_eod(bot_token, profili_attivi, forza=True)
        return 0

    mode_eff = args.mode
    orario_ridotto_oggi = False
    if mode_eff == "auto":
        # Sabato 09:00–12:00 italiane -> Report Settimanale (+ eventuale recupero Palestra del venerdì)
        if oggi_d.weekday() == 5:
            if 9 * 60 <= hm <= 12 * 60:
                mode_eff = "sabato"
            else:
                _recupera_palestra_se_mancante(bot_token, profili_attivi, now_it)
                _recupera_cavalli_se_mancante(bot_token, profili_attivi, now_it)
                print(f"[AUTO] Sabato {now_it.strftime('%H:%M')} fuori finestra Report (09:00-12:00): uscita.")
                return 0
        # Domenica -> solo eventuale recupero Palestra e Cavalli Pazzi se mancasse il venerdì
        elif oggi_d.weekday() == 6:
            _recupera_palestra_se_mancante(bot_token, profili_attivi, now_it)
            _recupera_cavalli_se_mancante(bot_token, profili_attivi, now_it)
            print("[AUTO] Domenica (mercati chiusi): uscita.")
            return 0
        # Lun–Ven -> verifica festività USA e finestra Wall Street (15:30–22:35 o 19:35 ridotto)
        else:
            chiusure, orari_ridotti = _get_calendario_nyse_anno(oggi_d.year)
            if oggi_d in chiusure:
                _recupera_palestra_se_mancante(bot_token, profili_attivi, now_it)
                _recupera_cavalli_se_mancante(bot_token, profili_attivi, now_it)
                print(f"[AUTO] Borsa USA chiusa oggi ({chiusure[oggi_d]}): uscita.")
                return 0
            orario_ridotto_oggi = oggi_d in orari_ridotti
            fine_hm = 19 * 60 + 35 if orario_ridotto_oggi else 22 * 60 + 35
            if 15 * 60 + 30 <= hm <= fine_hm:
                mode_eff = "intraday"
            else:
                # Paracadute anti-ritardo GitHub Actions (es. cron notturno alle 04:26 o dopo le 22:35)
                _recupera_palestra_se_mancante(bot_token, profili_attivi, now_it)
                _recupera_cavalli_se_mancante(bot_token, profili_attivi, now_it)
                st_para = _carica_json(STATE_FILE.name, {})
                if isinstance(st_para, dict) and _invia_heartbeat_serale_tutto_ok(bot_token, st_para, profili_attivi, _ultima_seduta_usa_conclusa_iso(now_it)):
                    _salva_stato(st_para)
                if orario_ridotto_oggi and hm > fine_hm:
                    print(f"[AUTO] Giornata NYSE a orario ridotto (chiusura 19:00 IT): EOD già gestito in fascia 18:35-19:35, salto il giro serale ({now_it.strftime('%H:%M')}).")
                else:
                    print(f"[AUTO] {now_it.strftime('%H:%M')} italiane fuori fascia Wall Street: uscita.")
                return 0
    elif mode_eff == "intraday":
        _, orari_ridotti = _get_calendario_nyse_anno(oggi_d.year)
        orario_ridotto_oggi = oggi_d in orari_ridotti

    state = _carica_json(STATE_FILE.name, {})
    if not isinstance(state, dict):
        state = {}

    if mode_eff == "intraday":
        mod = esegui_intraday(bot_token, state, profili_attivi)
        # Aggiornamento automatico Palestra Virtuale € 1.000 una sola volta al giorno dalle 21:35 IT (18:35 ridotto)
        # così l'eventuale segnale arriva a Wall Street ancora aperta con spread stretti
        inizio_eod = 18 * 60 + 35 if orario_ridotto_oggi else 21 * 60 + 35
        if hm >= inizio_eod:
            esegui_palestra_staffetta_eod(bot_token, profili_attivi, forza=False, data_rif_iso=oggi_d.isoformat())
            esegui_stalla_cavalli_eod(bot_token, profili_attivi, forza=False, data_rif_iso=oggi_d.isoformat())
            _aggiorna_vision_eod_a_bocce_ferme_se_serve(now_it)
            inizio_insider = 19 * 60 + 5 if orario_ridotto_oggi else 22 * 60 + 5
            if hm >= inizio_insider:
                if esegui_controllo_insider_palestra_cavalli(
                    bot_token,
                    state,
                    profili_attivi,
                    forza=False,
                    data_rif_iso=oggi_d.isoformat(),
                ):
                    mod = True
            if _invia_heartbeat_serale_tutto_ok(bot_token, state, profili_attivi, oggi_d.isoformat()):
                mod = True
    elif mode_eff == "sabato":
        mod = esegui_report_sabato(bot_token, state, profili_attivi, forza=(args.mode == "sabato"))
        _recupera_palestra_se_mancante(bot_token, profili_attivi, now_it)
        _recupera_cavalli_se_mancante(bot_token, profili_attivi, now_it)
    else:
        mod = False

    if mod:
        _salva_stato(state)
        print(f"[MONITOR] Stato aggiornato in {STATE_FILE.name}.")
    else:
        print("[MONITOR] Nessuna nuova notifica da salvare.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
