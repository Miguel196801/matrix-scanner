# -*- coding: utf-8 -*-
"""
Modulo indipendente: Nuova Palestra Staffetta Tom Nash (+15%) — Modello A5 DNA.

Filosofia validata su dati reali 2025–2026 (12/12 staffette chiuse in profitto):
- Universo esclusivo: Fortezze Tom Nash v2 (S-Score >= 70 + Scudo Tom Nash attivo)
  con DNA 120gg >= 7.0% (esclude i titoli "lumaca").
- 1 Solo Slot (budget default € 3.000 configurabile) suddiviso in 3 munizioni (33/33/34%):
  * 1ª Entrata (T1): Rimbalzo da Sconto reale (DD60 <= -12% oppure RSI_min10 <= 38 e DD60 <= -8%),
    filtro anti-pallone (Close <= SMA50 * 1.10), candela verde di svolta sopra EMA 10 con
    38 <= RSI 14 <= 62 in risalita (RSI > RSI 3g fa), VIX <= 35 e utili > 10 giorni.
  * ZERO Stop Loss sul prezzo: si media subito in chiusura a -1.0x DNA (T2) e -2.0x DNA (T3)
    con DNA bloccato tra 7% e 15% (para-urti di sicurezza).
  * Unico Stop Sacro: STOP FONDAMENTALE (se lo Scudo Tom Nash del titolo si spegne,
    le mediazioni T2/T3 vengono bloccate e parte allerta rossa).
  * Modalità Corsa (Stop Profit a scalini su EMA 10): appena il titolo chiude >= +15.0%
    sul PMC si attiva la Modalità Corsa con Pavimento Blindato a +13.0% sul PMC; ogni sera
    successiva lo Stop Profit sale automaticamente con EMA 10 (-1%) senza mai scendere,
    massimizzando i grandi trend (+30%/+80%) e proteggendo almeno +13% in cassaforte.
"""

import math
from datetime import datetime
import numpy as np
import pandas as pd


# ==============================================================================
# COSTANTI OPERATIVE — MODELLO A5 DNA (NUOVA PALESTRA STAFFETTA)
# ==============================================================================
SCHEMA_VERSION_PALESTRA = "v2_a5_dna"
VALUTA_PALESTRA = "USD"
CAPITALE_DEFAULT_PALESTRA_USD = 3000.0
CAPITALE_DEFAULT_PALESTRA_EUR = CAPITALE_DEFAULT_PALESTRA_USD  # Alias retrocompatibile
COMMISSIONE_ORDINE_FINECO_USD = 12.95    # $ 12,95 default Conto Corrente Fineco (switchabile live a $ 2,95 Conto Trading)
ZAINETTO_MINUS_DEFAULT_USD = 10000.0     # Zainetto Minusvalenze iniziale (0% tasse finché > 0, poi 26% automatico)
COMMISSIONE_TR_ORDINE_EUR = 1.0          # Alias retrocompatibile legacy
COMMISSIONI_TR_ROUNDTRIP_EUR = 2.0       # Alias retrocompatibile legacy
ALIQUOTA_FISCALE_IT = 0.26

MIN_SSCORE_STAFFETTA = 70
MIN_GIORNI_UTILI = 11                    # Blocco trimestrali <= 10 giorni sulla 1ª entrata T1
VIX_MAX_NUOVA_T1 = 35.0                  # Scudo panico macro per apertura nuova T1

DNA_MIN_VELOCITA_PCT = 7.0               # Scarta titoli "lumaca" (DNA 120g < 7%)
DNA_CLAMP_MIN_PCT = 7.0                  # Paraurti minimo mediazione DNA
DNA_CLAMP_MAX_PCT = 15.0                 # Paraurti massimo mediazione DNA

DD60_SCONTO_STD_PCT = -12.0              # Sconto standard dai massimi 60 sedute
DD60_SCONTO_RSI_PCT = -8.0               # Sconto alternativo se RSI ha toccato ipervenduto
RSI_MIN10_IPERVENDUTO = 38.0             # Soglia RSI minimo negli ultimi 10 giorni
MAX_SOPRA_SMA50_PCT = 10.0               # Filtro anti-pallone: Close <= SMA 50 * 1.10
RSI_ENTRY_MIN = 38.0
RSI_ENTRY_MAX = 62.0

TARGET_STAFFETTA_PCT = 15.0              # Chiusura >= +15.0% su PMC attiva la Modalità Corsa
PAVIMENTO_CORSA_PCT = 13.0               # Pavimento minimo blindato (+13.0% garantiti su PMC)
MARGINE_STOP_EMA10 = 0.99                # Stop Profit dinamico a scalini su EMA 10 (-1%, solo a salire)
SOGLIA_PRONTO_CAMBIO_PCT = 10.0          # Avviso "Pronto al Cambio Staffetta" da +10%
PESI_TRANCHE = (1.0 / 3.0, 1.0 / 3.0, 1.0 / 3.0)

TARGET_PEDINA_DEFAULT_EUR = 3000.0
SOGLIA_MIN_FONTE_A_EUR = 100.0


def _safe_float(val, default=None):
    """Converte in float gestendo None, NaN e infiniti."""
    try:
        f = float(val)
        if math.isnan(f) or math.isinf(f):
            return default
        return f
    except Exception:
        return default


def _ripartizione_pac_spot_ro(pos):
    """Calcola in sola lettura (q_pac, q_spot) di una posizione in portafoglio."""
    q_tot = max(0.0, _safe_float(pos.get("Quantita"), 0.0) or 0.0)
    if "Quantita_PAC" in pos or "Quantita_Spot" in pos:
        q_pac = max(0.0, _safe_float(pos.get("Quantita_PAC"), 0.0) or 0.0)
        q_spot = max(0.0, _safe_float(pos.get("Quantita_Spot"), 0.0) or 0.0)
        if abs((q_pac + q_spot) - q_tot) > 1e-4 and q_tot > 0:
            if q_pac <= q_tot:
                q_spot = max(0.0, q_tot - q_pac)
            else:
                q_pac = q_tot
                q_spot = 0.0
        return q_pac, q_spot
    tipo_s = str(pos.get("Tipo", "Spot")).strip().upper()
    if tipo_s.startswith("PAC") and "SPOT" not in tipo_s:
        return q_tot, 0.0
    return 0.0, q_tot


# ==============================================================================
# INDICATORI TECNICI & DNA 120 GIORNI (A BOCCE FERME)
# ==============================================================================
def _calcola_indicatori_a5(df):
    """
    Prepara copia pulita del DataFrame OHLCV con EMA 10, SMA 50, SMA 200,
    Drawdown 60gg, Volumi 20gg, RSI 14 e DNA 120gg (shift 1 a bocce ferme).
    """
    if df is None or not isinstance(df, pd.DataFrame) or df.empty:
        return None
    req = {"Open", "High", "Low", "Close", "Volume"}
    if not req.issubset(set(df.columns)):
        return None
    d = df.dropna(subset=["Open", "High", "Low", "Close", "Volume"]).copy()
    if len(d) < 55:
        return None

    for col in ("Open", "High", "Low", "Close", "Volume"):
        d[col] = pd.to_numeric(d[col], errors="coerce")
    d = d.dropna(subset=["Open", "High", "Low", "Close", "Volume"])
    if len(d) < 55:
        return None

    d["EMA_10"] = d["Close"].ewm(span=10, adjust=False).mean()
    d["SMA_50"] = d["Close"].rolling(window=50, min_periods=30).mean()
    d["SMA_200"] = d["Close"].rolling(window=200, min_periods=100).mean()
    d["HI_60"] = d["High"].shift(1).rolling(window=60, min_periods=20).max()
    d["DD60_PCT"] = ((d["Close"] / d["HI_60"].replace(0.0, np.nan)) - 1.0) * 100.0

    d["VOL_20"] = d["Volume"].shift(1).rolling(window=20, min_periods=10).mean()
    d["VOL_RATIO"] = d["Volume"] / d["VOL_20"].replace(0.0, np.nan)

    # RSI 14 classico (identico al backtest validato 2025–2026)
    delta = d["Close"].diff()
    gain = delta.where(delta > 0.0, 0.0).rolling(window=14).mean()
    loss = (-delta.where(delta < 0.0, 0.0)).rolling(window=14).mean()
    rs = gain / loss.replace(0.0, np.nan)
    d["RSI_14"] = (100.0 - (100.0 / (1.0 + rs))).fillna(50.0)
    d["RSI_3G"] = d["RSI_14"].shift(3)
    d["RSI_MIN10"] = d["RSI_14"].shift(1).rolling(window=10, min_periods=5).min()

    # DNA 120gg a bocce ferme: P95((High - Low) / Low) + 2%
    d["RANGE_PCT"] = (d["High"] - d["Low"]) / d["Low"].replace(0.0, np.nan)
    d["DNA_RAW"] = (d["RANGE_PCT"].shift(1).rolling(window=120, min_periods=40).quantile(0.95) + 0.02) * 100.0
    d["DNA_CLAMP"] = d["DNA_RAW"].clip(lower=DNA_CLAMP_MIN_PCT, upper=DNA_CLAMP_MAX_PCT)
    return d


def calcola_dna_fortezza(df):
    """Restituisce (dna_raw_pct, dna_clamped_pct) sull'ultima seduta disponibile."""
    d = _calcola_indicatori_a5(df)
    if d is None or d.empty:
        return None, None
    raw_v = _safe_float(d["DNA_RAW"].iloc[-1], None)
    if raw_v is None:
        return None, None
    cl_v = max(DNA_CLAMP_MIN_PCT, min(DNA_CLAMP_MAX_PCT, raw_v))
    return round(raw_v, 1), round(cl_v, 1)


def _estrai_giorni_utili_info(info_dict):
    """Tenta di ricavare i giorni mancanti ai prossimi utili da yf .info (se disponibili)."""
    if not isinstance(info_dict, dict):
        return None
    for k in ("earningsTimestamp", "earningsTimestampStart"):
        ts = _safe_float(info_dict.get(k), None)
        if ts and ts > 1_000_000_000:
            try:
                dt_e = datetime.fromtimestamp(ts).date()
                gg = (dt_e - datetime.now().date()).days
                if 0 <= gg <= 180:
                    return int(gg)
            except Exception:
                pass
    return None


def _valuta_riga_trigger_a5(r, prev_r):
    """
    Valuta sulla singola seduta se il titolo soddisfa la regola di 1ª Entrata T1 (Modello A5):
    - DNA_RAW >= 7.0%
    - Sconto reale: DD60 <= -12.0% oppure (RSI_MIN10 <= 38.0 e DD60 <= -8.0%)
    - Anti-pallone: Close <= SMA 50 * 1.10
    - Svolta: Close > Open, Close > Close_ieri, Close > EMA 10, 38 <= RSI <= 62, RSI > RSI_3g_fa
    Restituisce dict dettagliato con flag booleani e punteggio di priorità.
    """
    out = {
        "dna_ok": False,
        "sconto_ok": False,
        "anti_pallone_ok": False,
        "svolta_ok": False,
        "pronto_t1": False,
        "score_raw": 0.0,
        "staffetta_score": 0,
        "motivo_attesa": "",
    }
    try:
        campi_req = ("EMA_10", "SMA_50", "DD60_PCT", "RSI_14", "RSI_3G", "RSI_MIN10", "DNA_RAW")
        if any(pd.isna(r[k]) for k in campi_req):
            return out

        dna_raw = float(r["DNA_RAW"])
        if dna_raw < DNA_MIN_VELOCITA_PCT:
            return out
        out["dna_ok"] = True

        c = float(r["Close"])
        o = float(r["Open"])
        c_prev = float(prev_r["Close"])
        ema10 = float(r["EMA_10"])
        sma50 = float(r["SMA_50"])
        dd60 = float(r["DD60_PCT"])
        rsi = float(r["RSI_14"])
        rsi3 = float(r["RSI_3G"])
        rsi_m = float(r["RSI_MIN10"])
        vol_r = float(r["VOL_RATIO"]) if pd.notna(r["VOL_RATIO"]) else 1.0

        anti_pallone = bool(sma50 <= 0 or c <= sma50 * (1.0 + MAX_SOPRA_SMA50_PCT / 100.0))
        in_sconto = bool((dd60 <= DD60_SCONTO_STD_PCT) or (rsi_m <= RSI_MIN10_IPERVENDUTO and dd60 <= DD60_SCONTO_RSI_PCT))
        candela_verde = bool((c > o) and (c > c_prev))
        sopra_ema10 = bool(c > ema10)
        rsi_ok = bool((RSI_ENTRY_MIN <= rsi <= RSI_ENTRY_MAX) and (rsi > rsi3))
        svolta = bool(candela_verde and sopra_ema10 and rsi_ok)

        out["anti_pallone_ok"] = anti_pallone
        out["sconto_ok"] = in_sconto
        out["svolta_ok"] = svolta

        if in_sconto and anti_pallone and svolta:
            sc_raw = abs(dd60) * 1.5 + max(0.0, rsi - rsi_m) + min(25.0, max(0.0, vol_r) * 5.0)
            out["pronto_t1"] = True
            out["score_raw"] = round(sc_raw, 2)
            # Normalizzazione leggibile 0..100 per la scheda UI
            out["staffetta_score"] = int(max(55, min(100, round(48.0 + sc_raw * 0.72))))
        elif in_sconto and anti_pallone:
            # In sconto reale, ma manca ancora la candela di svolta
            manca = []
            if not candela_verde:
                manca.append("candela verde")
            if not sopra_ema10:
                dist_e10 = ((ema10 / c) - 1.0) * 100.0 if c > 0 else 0.0
                manca.append(f"Close > EMA10 ({dist_e10:+.1f}%)")
            if not rsi_ok:
                if rsi < RSI_ENTRY_MIN:
                    manca.append(f"RSI risalita >= {RSI_ENTRY_MIN:.0f}")
                elif rsi > RSI_ENTRY_MAX:
                    manca.append(f"RSI <= {RSI_ENTRY_MAX:.0f}")
                else:
                    manca.append("RSI > 3gg fa")
            out["motivo_attesa"] = "In sconto reale — attende: " + ", ".join(manca)
        elif in_sconto and not anti_pallone:
            dist_50 = ((c / sma50) - 1.0) * 100.0 if sma50 > 0 else 0.0
            out["motivo_attesa"] = f"Bloccato da Anti-Pallone (+{dist_50:.1f}% sopra SMA 50)"
        return out
    except Exception:
        return out


# ==============================================================================
# PIANO PEDINA AUTOFINANZIATA (READ-ONLY — RETROCOMPATIBILE CON SCANNER.PY)
# ==============================================================================
def calcola_piano_pedina_staffetta(
    portafoglio,
    salute_map,
    liq_libera=0.0,
    esclusioni=None,
    target_eur=TARGET_PEDINA_DEFAULT_EUR,
    campione_attivo=None,
):
    """
    Calcola in sola lettura la disponibilità per la 1ª tranche T1 (1/3 del budget Palestra)
    o per l'intero slot senza mai toccare quote PAC o titoli in perdita.
    """
    res_base = {
        "attiva": False,
        "stato": "NON_ATTIVABILE",
        "target_eur": float(target_eur or TARGET_PEDINA_DEFAULT_EUR),
        "totale_disponibile_eur": 0.0,
        "fonti": [],
        "messaggio": "🎓 Modalità Vetrina / Simulazione sulla carta (nessuna vendita richiesta).",
    }
    if not campione_attivo:
        return res_base

    # Per la 1ª entrata T1 basta 1/3 del capitale Palestra (es. € 1.000 su € 3.000)
    t1_needed = round(float(target_eur or TARGET_PEDINA_DEFAULT_EUR) / 3.0, 2)
    cassa = max(0.0, _safe_float(liq_libera, 0.0) or 0.0)
    fonti = []
    tot_disp = 0.0
    if cassa >= 1.0:
        fonti.append({"ticker": "EUR", "pct_vendita": 100, "netto_eur": round(cassa, 2), "tasse_eur": 0.0, "nota": "Cassa libera"})
        tot_disp += cassa

    if tot_disp >= t1_needed:
        return {
            "attiva": True,
            "stato": "PRONTA_DA_CASSA",
            "target_eur": float(target_eur),
            "totale_disponibile_eur": round(tot_disp, 2),
            "fonti": fonti,
            "messaggio": f"✅ Cassa libera sufficiente per la 1ª tranche T1 (€ {t1_needed:,.0f}).",
        }
    return {
        "attiva": True,
        "stato": "NON_ATTIVABILE",
        "target_eur": float(target_eur),
        "totale_disponibile_eur": round(tot_disp, 2),
        "fonti": fonti,
        "messaggio": f"🧪 Modalità Simulazione sulla carta — accumula liquidità verso € {float(target_eur):,.0f} (T1 = € {t1_needed:,.0f}).",
    }


# ==============================================================================
# MOTORE RADAR GIORNALIERO — MODELLO A5 DNA (PANCHINA PRONTA + AVVICINAMENTO)
# ==============================================================================
def valuta_staffetta_tom_nash(
    watchlist_tickers,
    ohlc_map,
    spy_df,
    info_getter,
    s_score_fn,
    tom_nash_fn,
    metriche_scan=None,
    pattern_alerts=None,
    spy_stato="verde",
    eurusd_rate=1.10,
    portafoglio=None,
    salute_map=None,
    liq_libera=0.0,
    esclusioni=None,
    cooldown_tickers=None,
    target_pedina_eur=TARGET_PEDINA_DEFAULT_EUR,
    vix_val=None,
):
    """
    Scansiona la Watchlist secondo il Modello A5 DNA:
    1) Cancello 1: S-Score >= 70 + Scudo Tom Nash attivo + DNA 120gg >= 7% + Utili > 10gg
    2) Cancello 2: Sconto reale + Anti-Pallone SMA 50 + Candela verde di svolta sopra EMA 10 + RSI 38..62 ↑
    Restituisce:
    - campione: N.1 assoluto pronto oggi per T1 (o None)
    - panchina_pronta: Top 3 candidati pronti oggi (ordinati per punteggio)
    - rampa_lancio: fino a 5 Fortezze veloci GIÀ in sconto reale in attesa della candela di svolta
    - stats: contatori trasparenti dei cancelli
    """
    spy_st = str(spy_stato or "verde").strip().lower()
    conv_default = float(eurusd_rate) if float(eurusd_rate or 0) > 0 else 1.10
    cd_set = {str(t).strip().upper() for t in (cooldown_tickers or []) if str(t).strip()}

    # Estrae VIX corrente (se non passato esplicitamente)
    vix_now = _safe_float(vix_val, None)
    if vix_now is None and isinstance(ohlc_map, dict):
        vdf = ohlc_map.get("^VIX")
        if vdf is not None and isinstance(vdf, pd.DataFrame) and not vdf.empty and "Close" in vdf.columns:
            vc = pd.to_numeric(vdf["Close"], errors="coerce").dropna()
            if not vc.empty:
                vix_now = float(vc.iloc[-1])
    panico_vix = bool(vix_now is not None and vix_now > VIX_MAX_NUOVA_T1)

    stats_cancelli = {
        "totale_analizzati": 0,
        "passa_cancello1_fondamentali": 0,
        "passa_cancello1_dna": 0,
        "passa_cancello2_sconto": 0,
        "passa_cancello2_sma200": 0,          # Alias retrocompatibile (= passa_cancello1_dna)
        "passa_cancello2_qualita_candela": 0, # Alias retrocompatibile (= passa_cancello2_sconto)
        "esclusi_trimestrali": 0,
        "super_segnali_trovati": 0,
    }

    campioni = []
    in_avvicinamento = []
    fortezze_valide = []
    visti = set()

    for tk_raw in (watchlist_tickers or []):
        tk = str(tk_raw or "").strip().upper()
        if not tk or tk in visti or tk in cd_set or tk in ("SPY", "QQQ", "^VIX"):
            continue
        visti.add(tk)

        df_raw = (ohlc_map or {}).get(tk) if isinstance(ohlc_map, dict) else None
        d = _calcola_indicatori_a5(df_raw)
        if d is None or len(d) < 3:
            continue
        stats_cancelli["totale_analizzati"] += 1

        # Cancello 1A: Fondamentali Tom Nash v2 + S-Score >= 70
        inf = {}
        try:
            inf = info_getter(tk) or {} if callable(info_getter) else {}
        except Exception:
            inf = {}

        met = (metriche_scan or {}).get(tk) if isinstance(metriche_scan, dict) else {}
        if not isinstance(met, dict):
            met = {}

        s_sc = met.get("S_Score")
        if s_sc is None and callable(s_score_fn):
            try:
                s_sc = int(s_score_fn(inf) or 50)
            except Exception:
                s_sc = 50
        else:
            s_sc = int(s_sc or 50)

        if s_sc < MIN_SSCORE_STAFFETTA:
            continue

        tn = tom_nash_fn(inf, s_score=s_sc) if callable(tom_nash_fn) else {}
        if not bool(tn.get("scudo_tom_nash")):
            continue
        stats_cancelli["passa_cancello1_fondamentali"] += 1

        # Verifica trimestrali (blocco <= 10 giorni solo sulla 1ª entrata T1)
        gg_ut = met.get("Giorni_Utili")
        if gg_ut is None:
            gg_ut = _estrai_giorni_utili_info(inf)
        blocco_utili = bool(gg_ut is not None and 0 <= int(gg_ut) < MIN_GIORNI_UTILI)

        # Valutazione tecnica Modello A5 DNA sull'ultima seduta
        oggi = d.iloc[-1]
        ieri = d.iloc[-2]
        ev_a5 = _valuta_riga_trigger_a5(oggi, ieri)
        if not ev_a5["dna_ok"]:
            continue
        stats_cancelli["passa_cancello1_dna"] += 1
        stats_cancelli["passa_cancello2_sma200"] += 1
        fortezze_valide.append(tk)

        p_now = float(oggi["Close"])
        p_prev = float(ieri["Close"])
        var_oggi = round(((p_now / p_prev) - 1.0) * 100.0, 2) if p_prev > 0 else 0.0
        dna_raw = round(float(oggi["DNA_RAW"]), 1)
        dna_cl = round(float(oggi["DNA_CLAMP"]), 1)
        dd60 = round(float(oggi["DD60_PCT"]), 1)
        rsi_now = round(float(oggi["RSI_14"]), 1)
        rsi_m10 = round(float(oggi["RSI_MIN10"]), 1)
        ema10_now = round(float(oggi["EMA_10"]), 2)
        sma50_now = round(float(oggi["SMA_50"]), 2) if pd.notna(oggi["SMA_50"]) else p_now
        sma200_now = round(float(oggi["SMA_200"]), 2) if pd.notna(oggi["SMA_200"]) else p_now
        vol_r = round(float(oggi["VOL_RATIO"]), 2) if pd.notna(oggi["VOL_RATIO"]) else 1.0

        dist_sma50 = round(((p_now / sma50_now) - 1.0) * 100.0, 1) if sma50_now > 0 else 0.0
        dist_sma200 = round(((p_now / sma200_now) - 1.0) * 100.0, 1) if sma200_now > 0 else 0.0

        currency = str(inf.get("currency") or "USD").upper()
        conv = conv_default if currency == "USD" else 1.0
        elite_tn = bool(tn.get("elite_tn"))
        bonus_m = int(tn.get("bonus_multipli") or 0)

        if ev_a5["sconto_ok"] and ev_a5["anti_pallone_ok"]:
            stats_cancelli["passa_cancello2_sconto"] += 1
            stats_cancelli["passa_cancello2_qualita_candela"] += 1

        # Livelli operativi Modello A5 DNA
        t2_nat = round(p_now * (1.0 - dna_cl / 100.0), 2)
        t3_nat = round(p_now * (1.0 - (2.0 * dna_cl) / 100.0), 2)
        target_nat = round(p_now * (1.0 + TARGET_STAFFETTA_PCT / 100.0), 2)

        if ev_a5["pronto_t1"] and (not panico_vix):
            if blocco_utili:
                stats_cancelli["esclusi_trimestrali"] += 1
                in_avvicinamento.append({
                    "ticker": tk,
                    "rampa_score": round(ev_a5["score_raw"], 1),
                    "prezzo_nat": round(p_now, 2),
                    "prezzo_eur": round(p_now / conv, 2),
                    "var_oggi_pct": var_oggi,
                    "rsi": rsi_now,
                    "rsi_min10": rsi_m10,
                    "dd60_pct": dd60,
                    "dna_pct": dna_cl,
                    "ema10_nat": ema10_now,
                    "currency": currency,
                    "s_score": s_sc,
                    "elite_tn": elite_tn,
                    "dist_sma50_pct": dist_sma50,
                    "dist_sma200_pct": dist_sma200,
                    "giorni_utili": int(gg_ut),
                    "motivo": f"⏸️ Segnale pronto ma bloccato da Trimestrale tra {int(gg_ut)} gg (attendi dopo utili)",
                })
                continue

            stats_cancelli["super_segnali_trovati"] += 1
            sc_tot = float(ev_a5["score_raw"]) + (15.0 if elite_tn else 0.0)
            st_score = int(max(60, min(100, round(52.0 + sc_tot * 0.65))))
            dettaglio = (
                f"Sconto {dd60:+.1f}% da max 60gg (RSI {rsi_m10:.0f}→{rsi_now:.0f}) • "
                f"Svolta verde sopra EMA 10 ({ema10_now:.2f}) • DNA {dna_cl:.1f}%"
            )
            campioni.append({
                "ticker": tk,
                "score_raw": round(sc_tot, 2),
                "staffetta_score": st_score,
                "segnale_principale": "Rimbalzo da Sconto (A5 DNA)",
                "tutti_segnali": ["Rimbalzo da Sconto (A5 DNA)"],
                "dettaglio": dettaglio,
                "s_score": s_sc,
                "elite_tn": elite_tn,
                "bonus_multipli": bonus_m,
                "badge_multipli": str(tn.get("badge_multipli") or ""),
                "currency": currency,
                "prezzo_nat": round(p_now, 2),
                "prezzo_eur": round(p_now / conv, 2),
                "var_oggi_pct": var_oggi,
                "dna_raw_pct": dna_raw,
                "dna_pct": dna_cl,
                "dd60_pct": dd60,
                "rsi": rsi_now,
                "rsi_min10": rsi_m10,
                "vol_ratio": vol_r,
                "ema10_nat": ema10_now,
                "sma50_nat": sma50_now,
                "dist_sma50_pct": dist_sma50,
                "dist_sma200_pct": dist_sma200,
                "t2_nat": t2_nat,
                "t2_eur": round(t2_nat / conv, 2),
                "t2_pct": round(-dna_cl, 1),
                "t3_nat": t3_nat,
                "t3_eur": round(t3_nat / conv, 2),
                "t3_pct": round(-2.0 * dna_cl, 1),
                "target_nat": target_nat,
                "target_eur": round(target_nat / conv, 2),
                "giorni_utili": int(gg_ut) if gg_ut is not None else None,
                # Alias retrocompatibili per eventuali componenti legacy
                "max_entry_nat": round(p_now * 1.03, 2),
                "stop_nat": 0.0,
                "stop_eur": 0.0,
                "stop_pct": 0.0,
                "rr": 0.0,
                "rs_20g_pct": 0.0,
                "closing_range_pct": 0,
                "up_down_vol": vol_r,
            })
        elif ev_a5["sconto_ok"] and ev_a5["anti_pallone_ok"]:
            # Titoli GIA' in sconto reale ma in attesa della candela verde sopra EMA 10
            sc_avv = abs(dd60) * 1.5 + (15.0 if elite_tn else 0.0) + max(0.0, 45.0 - rsi_m10) * 0.5
            in_avvicinamento.append({
                "ticker": tk,
                "rampa_score": round(sc_avv, 1),
                "prezzo_nat": round(p_now, 2),
                "prezzo_eur": round(p_now / conv, 2),
                "var_oggi_pct": var_oggi,
                "rsi": rsi_now,
                "rsi_min10": rsi_m10,
                "dd60_pct": dd60,
                "dna_pct": dna_cl,
                "ema10_nat": ema10_now,
                "currency": currency,
                "s_score": s_sc,
                "elite_tn": elite_tn,
                "dist_sma50_pct": dist_sma50,
                "dist_sma200_pct": dist_sma200,
                "giorni_utili": int(gg_ut) if gg_ut is not None else None,
                "motivo": ev_a5["motivo_attesa"] or "In sconto reale — attende candela verde sopra EMA 10",
            })

    campioni.sort(key=lambda x: (-x["score_raw"], -x["s_score"], x["ticker"]))
    in_avvicinamento.sort(key=lambda x: (-x["rampa_score"], -x["s_score"], x["ticker"]))

    campione_top = campioni[0] if campioni else None
    panchina_top3 = campioni[:3]
    rampa_top5 = in_avvicinamento[:5]

    pedina = calcola_piano_pedina_staffetta(
        portafoglio=portafoglio,
        salute_map=salute_map,
        liq_libera=liq_libera,
        esclusioni=esclusioni,
        target_eur=target_pedina_eur,
        campione_attivo=campione_top,
    )

    if panico_vix:
        stato_box = "ATTESA_REGIME_ROSSO"
        motivo_box = f"VIX in panico ({vix_now:.1f} > {VIX_MAX_NUOVA_T1:.0f}) — nuove entrate T1 sospese fino al rientro della volatilità."
    elif campione_top is not None:
        stato_box = "SEGNALE_ATTIVO"
        motivo_box = (
            f"N.1 Pronto in Panchina: {campione_top['ticker']} "
            f"(Sconto {campione_top['dd60_pct']:+.1f}%, DNA {campione_top['dna_pct']:.1f}%)"
        )
    else:
        stato_box = "ATTESA_NESSUN_SEGNALE"
        motivo_box = (
            "Nessuna Fortezza Tom Nash veloce (DNA ≥ 7%) ha acceso oggi la candela verde di svolta sopra EMA 10 "
            "da zona di sconto reale. Controlla i titoli in avvicinamento qui sotto!"
        )

    return {
        "modello": SCHEMA_VERSION_PALESTRA,
        "stato_box": stato_box,
        "motivo_box": motivo_box,
        "spy_stato": spy_st,
        "vix_now": round(vix_now, 2) if vix_now is not None else None,
        "campione": campione_top,
        "panchina_pronta": panchina_top3,
        "altri_campioni_count": max(0, len(campioni) - 1),
        "rampa_lancio": rampa_top5,
        "fortezze_valide": sorted(fortezze_valide),
        "pedina": pedina,
        "stats": stats_cancelli,
    }


# ==============================================================================
# S-SCORE E SCUDO TOM NASH STANDALONE (ZERO STREAMLIT — PER GITHUB ACTIONS)
# ==============================================================================
def calcola_s_score_standalone(info_dict):
    """Replica al centesimo calcola_s_score() di scanner.py senza dipendere da Streamlit."""
    info = info_dict if isinstance(info_dict, dict) else {}
    if not info:
        return 50
    score = 50
    cr = _safe_float(info.get("currentRatio"), 1.0)
    if cr is None:
        cr = 1.0
    if cr > 2.0:
        score += 15
    elif cr > 1.5:
        score += 10
    elif cr < 1.0:
        score -= 15

    de = _safe_float(info.get("debtToEquity"), 50.0)
    if de is None:
        de = 50.0
    if de < 30:
        score += 15
    elif de < 50:
        score += 10
    elif de > 100:
        score -= 15

    pm = _safe_float(info.get("profitMargins"), 0.0)
    if pm is None:
        pm = 0.0
    om = _safe_float(info.get("operatingMargins"), None)
    if pm > 0.20:
        score += 15
    elif pm > 0.10:
        score += 10
    elif pm < 0:
        if om is not None and om > 0.05:
            score -= 5
        else:
            score -= 20

    rg = _safe_float(info.get("revenueGrowth"), 0.0)
    if rg is None:
        rg = 0.0
    if rg > 0.25:
        score += 15
    elif rg > 0.10:
        score += 10
    elif rg < 0:
        score -= 15

    return int(max(0, min(100, score)))


def valuta_fondamentali_tom_nash_standalone(info_dict, s_score=None):
    """Replica _valuta_fondamentali_tom_nash() di scanner.py (Scudo Tom Nash v2 + Elite TN)."""
    info = info_dict if isinstance(info_dict, dict) else {}
    rev_g = _safe_float(info.get("revenueGrowth"), None)
    earn_g = _safe_float(info.get("earningsGrowth"), None)
    fwd_pe = _safe_float(info.get("forwardPE"), None)
    trail_pe = _safe_float(info.get("trailingPE"), None)
    op_m = _safe_float(info.get("operatingMargins"), None)
    fcf = _safe_float(info.get("freeCashflow"), None)
    mcap = _safe_float(info.get("marketCap"), None)

    s_sc_int = int(s_score if s_score is not None else calcola_s_score_standalone(info))
    crescita_reale = bool((rev_g is not None and rev_g >= 0.05) or (earn_g is not None and earn_g >= 0.05))
    qualita_operativa_std = bool(
        (op_m is not None and op_m > 0.0)
        and ((earn_g is not None and earn_g >= 0.05) or (op_m >= 0.12 and s_sc_int >= 65))
    )
    leader_saas_fcf = bool(
        (fcf is not None and fcf > 0.0)
        and (rev_g is not None and rev_g >= 0.20)
        and (mcap is not None and mcap >= 20_000_000_000.0)
    )
    qualita_operativa_ok = bool(qualita_operativa_std or leader_saas_fcf)

    bonus_multipli = 0
    badge_multipli = ""
    if (
        crescita_reale
        and qualita_operativa_ok
        and fwd_pe is not None and 0.0 < fwd_pe < 65.0
        and trail_pe is not None and 0.0 < trail_pe < 250.0
    ):
        if fwd_pe <= trail_pe * 0.80:
            bonus_multipli = 8
        elif fwd_pe <= trail_pe * 0.90:
            bonus_multipli = 5
        if bonus_multipli > 0:
            badge_multipli = f"💎 Sconto Multipli (Fwd P/E {fwd_pe:.1f}x vs {trail_pe:.1f}x)"

    multiplo_sano = bool(
        fwd_pe is not None and 0.0 < fwd_pe < 65.0
        and (trail_pe is None or trail_pe <= 0.0 or fwd_pe < trail_pe * 0.95)
    )
    crescita_forte = bool((rev_g is not None and rev_g >= 0.15) and s_sc_int >= 65)
    scudo_attivo = bool(
        (crescita_reale and qualita_operativa_std and (multiplo_sano or crescita_forte))
        or leader_saas_fcf
    )
    elite_tn = bool(scudo_attivo and s_sc_int >= 80 and bonus_multipli >= 5)
    return {
        "scudo_tom_nash": scudo_attivo,
        "bonus_multipli": bonus_multipli,
        "badge_multipli": badge_multipli,
        "elite_tn": elite_tn,
        "badge_elite_tn": "💎 ELITE TN" if elite_tn else "",
    }


# ==============================================================================
# TRACKER PALESTRA VIRTUALE $ 3.000 (FINECO USD) — MODELLO A5 DNA (3 TRANCHE + COMPOUND)
# ==============================================================================
def stato_iniziale_palestra(
    capitale_iniziale=CAPITALE_DEFAULT_PALESTRA_USD,
    commissione_usd=COMMISSIONE_ORDINE_FINECO_USD,
    zainetto_minus_usd=ZAINETTO_MINUS_DEFAULT_USD,
):
    """Restituisce la struttura JSON pulita iniziale per staffetta_tracker.json (v2_a5_dna • Fineco USD)."""
    cap = round(float(capitale_iniziale or CAPITALE_DEFAULT_PALESTRA_USD), 2)
    comm = round(max(0.0, float(commissione_usd if commissione_usd is not None else COMMISSIONE_ORDINE_FINECO_USD)), 2)
    zain = round(max(0.0, float(zainetto_minus_usd if zainetto_minus_usd is not None else ZAINETTO_MINUS_DEFAULT_USD)), 2)
    return {
        "schema_version": SCHEMA_VERSION_PALESTRA,
        "valuta": VALUTA_PALESTRA,
        "capitale_iniziale": cap,
        "capitale_attuale": cap,
        "cassa_libera": cap,
        "commissione_ordine_usd": comm,
        "pool_minusvalenze": zain,
        "tasse_pagate_tot": 0.0,
        "commissioni_tot": 0.0,
        "trade_attivo": None,
        "storico": [],
        "ultimo_check_data": "",
        "radar_eod": None,
    }


def _normalizza_tracker_palestra(tracker_data):
    """
    Normalizza e mette in sicurezza la struttura letta da staffetta_tracker.json.
    - Auto-migrazione pulita da vecchio tracker v1 vuoto (€ 1.000) -> v2_a5_dna $ 3.000 Fineco USD.
    - Auto-migrazione trasparente da v2 EUR -> Fineco Multicurrency USD ($ 12,95 + Zainetto $ 10.000)
      preservando integralmente l'eventuale trade aperto (es. META) e lo storico.
    """
    base = stato_iniziale_palestra(CAPITALE_DEFAULT_PALESTRA_USD)
    if not isinstance(tracker_data, dict):
        return base

    schema = str(tracker_data.get("schema_version") or "").strip()
    valuta_raw = str(tracker_data.get("valuta") or "").strip().upper()
    tr_raw = tracker_data.get("trade_attivo")
    has_trade = bool(isinstance(tr_raw, dict) and tr_raw.get("ticker"))
    stor_raw = tracker_data.get("storico")
    has_storico = bool(isinstance(stor_raw, list) and len(stor_raw) > 0)
    cap_in_raw = _safe_float(tracker_data.get("capitale_iniziale"), CAPITALE_DEFAULT_PALESTRA_USD) or CAPITALE_DEFAULT_PALESTRA_USD

    # Auto-migrazione pulita da v1 € 1.000 vuoto -> v2_a5_dna $ 3.000 Fineco USD
    if schema != SCHEMA_VERSION_PALESTRA and (not has_trade) and (not has_storico) and abs(cap_in_raw - 1000.0) < 1.0:
        out = dict(base)
        out["ultimo_check_data"] = ""
        rad = tracker_data.get("radar_eod")
        if isinstance(rad, dict) and rad.get("modello") == SCHEMA_VERSION_PALESTRA:
            out["radar_eod"] = dict(rad)
        return out

    out = dict(base)
    out["schema_version"] = SCHEMA_VERSION_PALESTRA
    out["valuta"] = VALUTA_PALESTRA
    out["capitale_iniziale"] = round(cap_in_raw, 2)
    out["capitale_attuale"] = round(_safe_float(tracker_data.get("capitale_attuale"), out["capitale_iniziale"]) or out["capitale_iniziale"], 2)

    comm_raw = _safe_float(tracker_data.get("commissione_ordine_usd"), None)
    out["commissione_ordine_usd"] = round(max(0.0, comm_raw), 2) if comm_raw is not None else COMMISSIONE_ORDINE_FINECO_USD

    pool_raw = _safe_float(tracker_data.get("pool_minusvalenze"), None)
    if valuta_raw != VALUTA_PALESTRA and (pool_raw is None or pool_raw <= 0.0):
        # Prima migrazione da EUR -> Fineco USD: attiva lo Zainetto Minusvalenze predefinito ($ 10.000)
        out["pool_minusvalenze"] = ZAINETTO_MINUS_DEFAULT_USD
    else:
        out["pool_minusvalenze"] = round(max(0.0, pool_raw if pool_raw is not None else ZAINETTO_MINUS_DEFAULT_USD), 2)

    out["tasse_pagate_tot"] = round(max(0.0, _safe_float(tracker_data.get("tasse_pagate_tot"), 0.0) or 0.0), 2)
    out["commissioni_tot"] = round(max(0.0, _safe_float(tracker_data.get("commissioni_tot"), 0.0) or 0.0), 2)
    out["trade_attivo"] = dict(tr_raw) if has_trade else None

    if out["trade_attivo"] is not None:
        c_ris = _safe_float(out["trade_attivo"].get("cassa_riserva_eur"), None)
        if c_ris is not None:
            out["cassa_libera"] = round(max(0.0, c_ris), 2)
        else:
            out["cassa_libera"] = round(max(0.0, _safe_float(tracker_data.get("cassa_libera"), 0.0) or 0.0), 2)
    else:
        out["cassa_libera"] = out["capitale_attuale"]

    out["storico"] = [dict(x) for x in stor_raw if isinstance(x, dict)] if isinstance(stor_raw, list) else []
    out["ultimo_check_data"] = str(tracker_data.get("ultimo_check_data") or "").strip()
    rad = tracker_data.get("radar_eod")
    out["radar_eod"] = dict(rad) if isinstance(rad, dict) else None
    return out


def _giorni_trascorsi(data_start_iso, data_end_iso):
    """Calcola i giorni di calendario tra due date YYYY-MM-DD."""
    try:
        d1 = datetime.strptime(str(data_start_iso)[:10], "%Y-%m-%d")
        d2 = datetime.strptime(str(data_end_iso)[:10], "%Y-%m-%d")
        return max(0, (d2 - d1).days)
    except Exception:
        return 0


def _calcola_netto_chiusura_tranche(
    pmc_nat,
    exit_nat,
    investito_eur,
    comm_entrata_tot=COMMISSIONE_ORDINE_FINECO_USD,
    pool_mv=0.0,
    comm_vendita=None,
):
    """
    Calcola (pnl_pct, lordo_usd, tasse_usd, netto_usd, incasso_netto_usd, nuovo_pool_mv)
    tenendo conto delle commissioni Fineco USD (parametriche $ 12,95 / $ 2,95 per ordine)
    e dello Zainetto Minusvalenze (0% tasse finché ha capienza, poi 26% automatico).
    """
    pmc = _safe_float(pmc_nat, 0.0) or 0.0
    ex = _safe_float(exit_nat, pmc) or pmc
    inv = _safe_float(investito_eur, 0.0) or 0.0
    comm_v = COMMISSIONE_ORDINE_FINECO_USD if comm_vendita is None else max(0.0, float(comm_vendita))
    pnl_pct = (((ex / pmc) - 1.0) * 100.0) if pmc > 0 else 0.0
    val_lordo_vend = inv * (1.0 + pnl_pct / 100.0)
    # Plusvalenza fiscale = ricavo vendita - investito - commissioni acquisto - commissione vendita Fineco
    gain_fiscale = val_lordo_vend - inv - float(comm_entrata_tot or 0.0) - comm_v
    tasse = 0.0
    nuovo_pool = max(0.0, float(pool_mv or 0.0))
    if gain_fiscale > 0.0:
        usato = min(nuovo_pool, gain_fiscale)
        nuovo_pool -= usato
        tasse = (gain_fiscale - usato) * ALIQUOTA_FISCALE_IT
    else:
        nuovo_pool += abs(gain_fiscale)
    netto_usd = gain_fiscale - tasse
    incasso_netto_usd = max(0.0, val_lordo_vend - comm_v - tasse)
    return (
        round(pnl_pct, 2),
        round(val_lordo_vend - inv, 2),
        round(tasse, 2),
        round(netto_usd, 2),
        round(incasso_netto_usd, 2),
        round(nuovo_pool, 2),
    )


def calcola_kpi_palestra(tracker_data, ohlc_map=None, eurusd_rate=1.10):
    """
    Calcola tutti i KPI live della Nuova Palestra Modello A5 DNA:
    capitale iniziale, realizzato, valore totale live (cassa riserva + valore posizione netta),
    P&L netto, Win Rate, durata media e dettagli delle 3 tranche del trade aperto.
    """
    st = _normalizza_tracker_palestra(tracker_data)
    cap_init = st["capitale_iniziale"]
    cap_att = st["capitale_attuale"]
    storico = st["storico"]
    tr = dict(st["trade_attivo"]) if isinstance(st["trade_attivo"], dict) else None

    trade_live = None
    valore_totale = cap_att
    if tr is not None:
        tk = str(tr.get("ticker") or "").strip().upper()
        pmc_nat = _safe_float(tr.get("pmc_nat"), _safe_float(tr.get("entry_nat"), 0.0)) or 0.0
        primo_nat = _safe_float(tr.get("primo_entry_nat"), pmc_nat) or pmc_nat
        p_live_nat = _safe_float(tr.get("prezzo_live_nat"), pmc_nat) or pmc_nat
        ema10_live = _safe_float(tr.get("ema10_nat"), p_live_nat) or p_live_nat
        df_tk = (ohlc_map or {}).get(tk) if isinstance(ohlc_map, dict) else None
        if df_tk is not None and isinstance(df_tk, pd.DataFrame) and not df_tk.empty and "Close" in df_tk.columns:
            c_s = pd.to_numeric(df_tk["Close"], errors="coerce").dropna()
            if not c_s.empty:
                p_live_nat = round(float(c_s.iloc[-1]), 2)
                ema10_live = round(float(c_s.ewm(span=10, adjust=False).mean().iloc[-1]), 2)

        cur = str(tr.get("currency") or "USD").upper()
        conv = float(eurusd_rate) if (cur == "USD" and float(eurusd_rate or 0) > 0) else 1.0
        inv_eur = _safe_float(tr.get("investito_eur"), _safe_float(tr.get("taglia_eur"), cap_att)) or cap_att
        cassa_ris = _safe_float(tr.get("cassa_riserva_eur"), st.get("cassa_libera", 0.0)) or 0.0
        tranche_n = int(tr.get("tranche_corrente") or 1)
        comm_att = float(st.get("commissione_ordine_usd") if st.get("commissione_ordine_usd") is not None else COMMISSIONE_ORDINE_FINECO_USD)
        comm_ent = _safe_float(tr.get("comm_entrata_eur"), float(tranche_n) * comm_att) or (float(tranche_n) * comm_att)
        dna_cl = _safe_float(tr.get("dna_pct"), 10.0) or 10.0

        pnl_pct, _, _, pnl_net, incasso_net, _ = _calcola_netto_chiusura_tranche(
            pmc_nat=pmc_nat,
            exit_nat=p_live_nat,
            investito_eur=inv_eur,
            comm_entrata_tot=comm_ent,
            pool_mv=st.get("pool_minusvalenze", 0.0),
            comm_vendita=comm_att,
        )
        valore_totale = round(cassa_ris + incasso_net, 2)

        t15_nat = round(pmc_nat * (1.0 + TARGET_STAFFETTA_PCT / 100.0), 2)
        pav13_nat = round(pmc_nat * (1.0 + PAVIMENTO_CORSA_PCT / 100.0), 2)
        t2_nat = _safe_float(tr.get("livello_t2_nat"), round(primo_nat * (1.0 - dna_cl / 100.0), 2))
        t3_nat = _safe_float(tr.get("livello_t3_nat"), round(primo_nat * (1.0 - 2.0 * dna_cl / 100.0), 2))
        dist_t15 = round(((t15_nat / p_live_nat) - 1.0) * 100.0, 1) if p_live_nat > 0 else 0.0
        drop_da_t1 = round(((p_live_nat / primo_nat) - 1.0) * 100.0, 1) if primo_nat > 0 else 0.0
        in_corsa_flag = bool(tr.get("in_corsa", False))
        sp_nat_raw = _safe_float(tr.get("stop_profit_nat"), None)
        sp_nat = round(max(pav13_nat, sp_nat_raw), 2) if (in_corsa_flag and sp_nat_raw is not None) else (pav13_nat if in_corsa_flag else None)
        sp_pct = round(((sp_nat / pmc_nat) - 1.0) * 100.0, 1) if (sp_nat and pmc_nat > 0) else None
        pronto_cambio = bool(pnl_pct >= SOGLIA_PRONTO_CAMBIO_PCT)

        trade_live = {
            **tr,
            "pmc_nat": round(pmc_nat, 2),
            "pmc_eur": round(pmc_nat / conv, 2),
            "primo_entry_nat": round(primo_nat, 2),
            "prezzo_live_nat": p_live_nat,
            "prezzo_live_eur": round(p_live_nat / conv, 2),
            "ema10_live_nat": ema10_live,
            "investito_eur": round(inv_eur, 2),
            "cassa_riserva_eur": round(cassa_ris, 2),
            "tranche_corrente": tranche_n,
            "dna_pct": round(dna_cl, 1),
            "livello_t2_nat": round(float(t2_nat), 2),
            "livello_t3_nat": round(float(t3_nat), 2),
            "target_15_nat": t15_nat,
            "target_15_eur": round(t15_nat / conv, 2),
            "pavimento_13_nat": pav13_nat,
            "in_corsa": in_corsa_flag,
            "stop_profit_nat": sp_nat,
            "stop_profit_eur": round(sp_nat / conv, 2) if sp_nat else None,
            "stop_profit_pct": sp_pct,
            "pnl_live_pct": pnl_pct,
            "pnl_live_netto_eur": pnl_net,
            "dist_target15_pct": dist_t15,
            "drop_da_t1_pct": drop_da_t1,
            "pronto_cambio": pronto_cambio,
            "stop_fondamentale_attivo": bool(tr.get("stop_fondamentale_attivo", False)),
            "scudo_attivo_live": bool(tr.get("scudo_attivo_live", True)),
        }

    pnl_tot_eur = round(valore_totale - cap_init, 2)
    pnl_tot_pct = round(((valore_totale / cap_init) - 1.0) * 100.0, 2) if cap_init > 0 else 0.0

    n_chiusi = len(storico)
    n_vinti = sum(1 for x in storico if (_safe_float(x.get("pnl_netto_eur"), 0.0) or 0.0) > 0.0)
    win_rate = round((n_vinti / n_chiusi) * 100.0, 1) if n_chiusi > 0 else 0.0
    giorni_vals = [int(x.get("giorni_durata") or 0) for x in storico if x.get("giorni_durata") is not None]
    durata_media = round(sum(giorni_vals) / len(giorni_vals), 1) if giorni_vals else 0.0

    return {
        "schema_version": SCHEMA_VERSION_PALESTRA,
        "valuta": VALUTA_PALESTRA,
        "commissione_ordine_usd": float(st.get("commissione_ordine_usd") if st.get("commissione_ordine_usd") is not None else COMMISSIONE_ORDINE_FINECO_USD),
        "pool_minusvalenze": float(st.get("pool_minusvalenze") or 0.0),
        "tasse_pagate_tot": float(st.get("tasse_pagate_tot") or 0.0),
        "commissioni_tot": float(st.get("commissioni_tot") or 0.0),
        "capitale_iniziale": cap_init,
        "capitale_realizzato": cap_att,
        "cassa_libera": round(st.get("cassa_libera", cap_att), 2),
        "valore_totale_live": valore_totale,
        "pnl_tot_eur": pnl_tot_eur,
        "pnl_tot_pct": pnl_tot_pct,
        "n_chiusi": n_chiusi,
        "n_vinti": n_vinti,
        "win_rate_pct": win_rate,
        "durata_media_gg": durata_media,
        "trade_live": trade_live,
        "storico": storico,
        "ultimo_check_data": st["ultimo_check_data"],
    }


def aggiorna_palestra_virtuale(
    tracker_data,
    staffetta_res,
    ohlc_map,
    eurusd_rate=1.10,
    data_oggi=None,
    forza=False,
    info_getter=None,
    s_score_fn=None,
    tom_nash_fn=None,
):
    """
    Aggiorna automaticamente (End-of-Day) la Nuova Palestra Virtuale Modello A5 DNA:
    1) Se esiste trade_attivo:
       - Verifica lo Scudo Tom Nash live (Stop Fondamentale): se spento, blocca T2/T3 e notifica.
       - Controlla eventuale mediazione T2 (-1x DNA) o T3 (-2x DNA) immediata in chiusura.
       - Controlla uscita secca +15.0% sul PMC (anche intraday -> ordine Take Profit limite),
         calcola tasse 26% + TR € 1, aggiorna capitale in compound e libera lo slot.
       - Se ancora aperto ma P&L >= +10% (prima volta), segnala "Pronto al Cambio" col N.1 in Panchina.
    2) Se lo slot è libero e c'è un N.1 Pronto in staffetta_res:
       - Apre automaticamente la 1ª Tranche T1 (1/3 del capitale in compound) e conserva 2/3 in cassa riserva.
    """
    oggi_iso = str(data_oggi or datetime.now().strftime("%Y-%m-%d"))[:10]
    st = _normalizza_tracker_palestra(tracker_data)
    if (not forza) and st.get("ultimo_check_data") == oggi_iso:
        return st, False, []

    eventi = []
    modificato = False
    tr = st.get("trade_attivo")
    conv_default = float(eurusd_rate) if float(eurusd_rate or 0) > 0 else 1.10
    comm_att = float(st.get("commissione_ordine_usd") if st.get("commissione_ordine_usd") is not None else COMMISSIONE_ORDINE_FINECO_USD)

    # 1) Gestione trade virtuale aperto
    if isinstance(tr, dict) and tr.get("ticker"):
        tk = str(tr.get("ticker")).strip().upper()
        df_raw = (ohlc_map or {}).get(tk) if isinstance(ohlc_map, dict) else None
        if df_raw is not None and isinstance(df_raw, pd.DataFrame) and not df_raw.empty and "Close" in df_raw.columns:
            df_c = df_raw.dropna(subset=["Close"]).copy()
            if not df_c.empty:
                c_s = pd.to_numeric(df_c["Close"], errors="coerce").dropna()
                h_s = pd.to_numeric(df_c["High"], errors="coerce").dropna() if "High" in df_c.columns else c_s
                l_s = pd.to_numeric(df_c["Low"], errors="coerce").dropna() if "Low" in df_c.columns else c_s
                close_now = round(float(c_s.iloc[-1]), 2)
                high_now = round(float(h_s.iloc[-1]), 2) if not h_s.empty else close_now
                low_now = round(float(l_s.iloc[-1]), 2) if not l_s.empty else close_now
                ema10_now = round(float(c_s.ewm(span=10, adjust=False).mean().iloc[-1]), 2)

                cur = str(tr.get("currency") or "USD").upper()
                conv = conv_default if cur == "USD" else 1.0
                primo_nat = _safe_float(tr.get("primo_entry_nat"), _safe_float(tr.get("entry_nat"), close_now)) or close_now
                pmc_nat = _safe_float(tr.get("pmc_nat"), primo_nat) or primo_nat
                inv_eur = _safe_float(tr.get("investito_eur"), _safe_float(tr.get("taglia_eur"), st["capitale_attuale"] / 3.0)) or (st["capitale_attuale"] / 3.0)
                cap_ciclo = _safe_float(tr.get("capitale_ciclo_eur"), st["capitale_attuale"]) or st["capitale_attuale"]
                cassa_ris = _safe_float(tr.get("cassa_riserva_eur"), max(0.0, cap_ciclo - inv_eur - comm_att)) or 0.0
                tranche_n = int(tr.get("tranche_corrente") or 1)
                comm_ent = _safe_float(tr.get("comm_entrata_eur"), float(tranche_n) * comm_att) or (float(tranche_n) * comm_att)
                dna_cl = _safe_float(tr.get("dna_pct"), 10.0) or 10.0
                qty_eff = _safe_float(tr.get("quantita_effettiva"), inv_eur / pmc_nat if pmc_nat > 0 else 0.0) or 0.0

                # Verifica Stop Fondamentale (solo se abbiamo info valide)
                scudo_ok = bool(tr.get("scudo_attivo_live", True))
                if callable(info_getter):
                    try:
                        inf_tk = info_getter(tk) or {}
                        if isinstance(inf_tk, dict) and len(inf_tk) >= 5:
                            s_fn = s_score_fn if callable(s_score_fn) else calcola_s_score_standalone
                            tn_fn = tom_nash_fn if callable(tom_nash_fn) else valuta_fondamentali_tom_nash_standalone
                            s_live = int(s_fn(inf_tk) or 50)
                            tn_live = tn_fn(inf_tk, s_score=s_live)
                            scudo_ok = bool(s_live >= MIN_SSCORE_STAFFETTA and tn_live.get("scudo_tom_nash"))
                            tr["s_score"] = s_live
                            tr["scudo_attivo_live"] = scudo_ok
                            if not scudo_ok and not bool(tr.get("stop_fondamentale_attivo")):
                                tr["stop_fondamentale_attivo"] = True
                                eventi.append({
                                    "tipo": "STOP_FONDAMENTALE",
                                    "ticker": tk,
                                    "data": oggi_iso,
                                    "prezzo_nat": close_now,
                                    "pmc_nat": round(pmc_nat, 2),
                                    "s_score": s_live,
                                    "currency": cur,
                                })
                            elif scudo_ok:
                                tr["stop_fondamentale_attivo"] = False
                    except Exception:
                        pass

                stop_fond = bool(tr.get("stop_fondamentale_attivo", False))
                in_corsa = bool(tr.get("in_corsa", False))

                # Controllo Mediazione T2 (-1x DNA) o T3 (-2x DNA) immediata in chiusura (solo prima della Modalità Corsa)
                if (not in_corsa) and tranche_n < 3 and (not stop_fond) and str(tr.get("data_ingresso") or "")[:10] < oggi_iso:
                    soglia_drop = -dna_cl if tranche_n == 1 else -(2.0 * dna_cl)
                    drop_pct = ((close_now / primo_nat) - 1.0) * 100.0 if primo_nat > 0 else 0.0
                    tr_target_eur = cap_ciclo * PESI_TRANCHE[tranche_n]
                    if drop_pct <= soglia_drop and cassa_ris >= 50.0:
                        agg_eur = round(min(tr_target_eur - comm_att, cassa_ris - comm_att), 2)
                        if agg_eur >= 50.0:
                            cassa_ris = round(max(0.0, cassa_ris - agg_eur - comm_att), 2)
                            comm_ent = round(comm_ent + comm_att, 2)
                            qty_eff += agg_eur / close_now
                            inv_eur = round(inv_eur + agg_eur, 2)
                            pmc_nat = round(inv_eur / qty_eff, 4) if qty_eff > 0 else close_now
                            tranche_n += 1
                            lista_tr = list(tr.get("tranche_eseguite") or [])
                            lista_tr.append({
                                "n": tranche_n,
                                "data": oggi_iso,
                                "prezzo_nat": close_now,
                                "importo_eur": agg_eur,
                                "comm_eur": comm_att,
                            })
                            tr["tranche_eseguite"] = lista_tr
                            tr["tranche_corrente"] = tranche_n
                            tr["investito_eur"] = inv_eur
                            tr["cassa_riserva_eur"] = cassa_ris
                            tr["comm_entrata_eur"] = comm_ent
                            tr["quantita_effettiva"] = round(qty_eff, 6)
                            tr["pmc_nat"] = round(pmc_nat, 2)
                            tr["pmc_eur"] = round(pmc_nat / conv, 2)
                            tr["target_15_nat"] = round(pmc_nat * (1.0 + TARGET_STAFFETTA_PCT / 100.0), 2)
                            tr["target_15_eur"] = round(tr["target_15_nat"] / conv, 2)
                            st["cassa_libera"] = cassa_ris
                            modificato = True
                            eventi.append({
                                "tipo": f"MEDIAZIONE_T{tranche_n}",
                                "ticker": tk,
                                "data": oggi_iso,
                                "tranche_n": tranche_n,
                                "prezzo_nat": close_now,
                                "importo_eur": agg_eur,
                                "pmc_nat": round(pmc_nat, 2),
                                "target_15_nat": tr["target_15_nat"],
                                "dna_pct": dna_cl,
                                "drop_pct": round(drop_pct, 1),
                                "cassa_riserva_eur": cassa_ris,
                                "currency": cur,
                            })

                # Aggiornamento campi live del trade
                t15_nat = round(pmc_nat * (1.0 + TARGET_STAFFETTA_PCT / 100.0), 2)
                tr["prezzo_live_nat"] = close_now
                tr["prezzo_live_eur"] = round(close_now / conv, 2)
                tr["ema10_nat"] = ema10_now
                tr["target_15_nat"] = t15_nat
                tr["target_15_eur"] = round(t15_nat / conv, 2)
                tr["max_price_nat"] = round(max(_safe_float(tr.get("max_price_nat"), primo_nat) or primo_nat, high_now, close_now), 2)
                pnl_pct_now, _, _, netto_now, _, _ = _calcola_netto_chiusura_tranche(
                    pmc_nat=pmc_nat, exit_nat=close_now, investito_eur=inv_eur,
                    comm_entrata_tot=comm_ent, pool_mv=st["pool_minusvalenze"], comm_vendita=comm_att,
                )
                tr["pnl_live_pct"] = pnl_pct_now
                tr["ultimo_agg"] = oggi_iso
                st["cassa_libera"] = round(cassa_ris, 2)
                modificato = True

                # Gestione Uscita / Modalità Corsa (Pavimento +13% + Stop Profit a scalini su EMA 10)
                pav13_nat = round(pmc_nat * (1.0 + PAVIMENTO_CORSA_PCT / 100.0), 2)
                stesso_giorno_corsa = (str(tr.get("data_inizio_corsa") or "")[:10] == oggi_iso)
                if in_corsa:
                    sp_curr = round(max(pav13_nat, _safe_float(tr.get("stop_profit_nat"), pav13_nat) or pav13_nat), 2)
                    # Verifica eventuale chiusura automatica sul pavimento / stop profit a scalini
                    if (not stesso_giorno_corsa) and low_now <= sp_curr:
                        exit_p = sp_curr
                        pnl_pct_f, lordo_f, tasse_f, netto_f, incasso_net_f, nuovo_pool = _calcola_netto_chiusura_tranche(
                            pmc_nat=pmc_nat,
                            exit_nat=exit_p,
                            investito_eur=inv_eur,
                            comm_entrata_tot=comm_ent,
                            pool_mv=st["pool_minusvalenze"],
                            comm_vendita=comm_att,
                        )
                        nuovo_cap = round(cassa_ris + incasso_net_f, 2)
                        giorni_d = _giorni_trascorsi(tr.get("data_ingresso"), oggi_iso)
                        esito_code = "TRAILING_EMA10" if pnl_pct_f > (PAVIMENTO_CORSA_PCT + 1.5) else "TARGET_15"
                        mot_lbl = (
                            f"Stop Profit EMA 10 eseguito ({exit_p:.2f} | {pnl_pct_f:+.1f}% su PMC • {tranche_n}/3 tranche)"
                            if esito_code == "TRAILING_EMA10"
                            else f"Pavimento Blindato +13% eseguito ({exit_p:.2f} | {pnl_pct_f:+.1f}% su PMC • {tranche_n}/3 tranche)"
                        )
                        comm_tot_ch = round(comm_ent + comm_att, 2)
                        chiuso_rec = {
                            "ticker": tk,
                            "segnale": tr.get("segnale", "Rimbalzo da Sconto (A5 DNA)"),
                            "elite_tn": bool(tr.get("elite_tn")),
                            "data_ingresso": tr.get("data_ingresso", oggi_iso),
                            "data_uscita": oggi_iso,
                            "giorni_durata": giorni_d,
                            "currency": cur,
                            "tranche_usate": tranche_n,
                            "dna_pct": dna_cl,
                            "entry_nat": round(primo_nat, 2),
                            "pmc_nat": round(pmc_nat, 2),
                            "exit_nat": exit_p,
                            "investito_eur": round(inv_eur, 2),
                            "pnl_pct": pnl_pct_f,
                            "pnl_lordo_eur": lordo_f,
                            "tasse_eur": tasse_f,
                            "commissioni_eur": comm_tot_ch,
                            "pnl_netto_eur": netto_f,
                            "capitale_dopo": nuovo_cap,
                            "pool_minusvalenze_dopo": nuovo_pool,
                            "commissione_ordine_usd": comm_att,
                            "esito": esito_code,
                            "motivo_uscita": mot_lbl,
                        }
                        st["storico"].insert(0, chiuso_rec)
                        st["capitale_attuale"] = nuovo_cap
                        st["cassa_libera"] = nuovo_cap
                        st["pool_minusvalenze"] = nuovo_pool
                        st["tasse_pagate_tot"] = round(float(st.get("tasse_pagate_tot") or 0.0) + tasse_f, 2)
                        st["commissioni_tot"] = round(float(st.get("commissioni_tot") or 0.0) + comm_tot_ch, 2)
                        st["trade_attivo"] = None
                        tr = None
                        eventi.append({
                            "tipo": "CHIUSURA_TRAILING_EMA10" if esito_code == "TRAILING_EMA10" else "CHIUSURA_TARGET_15",
                            **chiuso_rec,
                        })
                    else:
                        # Resta in corsa: alza lo Stop Profit a scalini dietro EMA 10 (-1%, solo a salire!)
                        sp_nuovo = round(max(sp_curr, ema10_now * MARGINE_STOP_EMA10), 2)
                        tr["stop_profit_nat"] = sp_nuovo
                        tr["stop_profit_eur"] = round(sp_nuovo / conv, 2)
                        ult_not = _safe_float(tr.get("ultimo_sp_notificato"), sp_curr) or sp_curr
                        if sp_nuovo >= round(ult_not * 1.01, 2):
                            tr["ultimo_sp_notificato"] = sp_nuovo
                            sp_gain_pct = round(((sp_nuovo / pmc_nat) - 1.0) * 100.0, 1) if pmc_nat > 0 else PAVIMENTO_CORSA_PCT
                            eventi.append({
                                "tipo": "ALZA_STOP_PROFIT",
                                "ticker": tk,
                                "data": oggi_iso,
                                "prezzo_nat": close_now,
                                "pmc_nat": round(pmc_nat, 2),
                                "stop_profit_nat": sp_nuovo,
                                "stop_profit_pct": sp_gain_pct,
                                "ema10_nat": ema10_now,
                                "pnl_pct": pnl_pct_now,
                                "currency": cur,
                            })
                elif close_now >= t15_nat:
                    # Chiusura >= +15% su PMC: accende Modalità Corsa con Pavimento +13% blindato!
                    sp_init = round(max(pav13_nat, ema10_now * MARGINE_STOP_EMA10), 2)
                    sp_gain_pct = round(((sp_init / pmc_nat) - 1.0) * 100.0, 1) if pmc_nat > 0 else PAVIMENTO_CORSA_PCT
                    tr["in_corsa"] = True
                    tr["data_inizio_corsa"] = oggi_iso
                    tr["stop_profit_nat"] = sp_init
                    tr["stop_profit_eur"] = round(sp_init / conv, 2)
                    tr["ultimo_sp_notificato"] = sp_init
                    tr["fase"] = "CORSA_EMA10"
                    eventi.append({
                        "tipo": "ATTIVA_CORSA_15",
                        "ticker": tk,
                        "data": oggi_iso,
                        "prezzo_nat": close_now,
                        "pmc_nat": round(pmc_nat, 2),
                        "stop_profit_nat": sp_init,
                        "stop_profit_pct": sp_gain_pct,
                        "ema10_nat": ema10_now,
                        "pnl_pct": pnl_pct_now,
                        "pnl_netto_eur": netto_now,
                        "currency": cur,
                    })
                elif pnl_pct_now >= SOGLIA_PRONTO_CAMBIO_PCT and not bool(tr.get("avviso_vicino_target_inviato")):
                    tr["avviso_vicino_target_inviato"] = True
                    panch = (staffetta_res or {}).get("panchina_pronta") or []
                    n1_panch = panch[0]["ticker"] if panch else "Nessuno oggi (attesa in cassa)"
                    eventi.append({
                        "tipo": "VICINO_TARGET_15",
                        "ticker": tk,
                        "data": oggi_iso,
                        "prezzo_nat": close_now,
                        "pmc_nat": round(pmc_nat, 2),
                        "target_15_nat": t15_nat,
                        "pnl_pct": pnl_pct_now,
                        "pnl_netto_eur": netto_now,
                        "n1_panchina": n1_panch,
                        "currency": cur,
                    })

    # 2) Apertura automatica 1ª Tranche T1 se slot libero e c'è un N.1 Pronto in Panchina
    if st.get("trade_attivo") is None and isinstance(staffetta_res, dict):
        camp = staffetta_res.get("campione")
        st_box = str(staffetta_res.get("stato_box") or "")
        if st_box == "SEGNALE_ATTIVO" and isinstance(camp, dict) and camp.get("ticker") and st["capitale_attuale"] >= 300.0:
            tk_new = str(camp["ticker"]).strip().upper()
            # Evita riapertura nello stesso giorno sullo stesso ticker appena chiuso
            appena_chiuso_oggi = any(
                x.get("ticker") == tk_new and x.get("data_uscita") == oggi_iso
                for x in (st.get("storico") or [])
            )
            if not appena_chiuso_oggi:
                cap_ciclo = round(float(st["capitale_attuale"]), 2)
                inv1 = round((cap_ciclo * PESI_TRANCHE[0]) - comm_att, 2)
                cassa_ris = round(max(0.0, cap_ciclo - inv1 - comm_att), 2)
                en_nat = round(float(camp["prezzo_nat"]), 2)
                cur_n = str(camp.get("currency") or "USD").upper()
                conv_n = conv_default if cur_n == "USD" else 1.0
                dna_n = round(float(camp.get("dna_pct") or 10.0), 1)
                t2_nat = round(en_nat * (1.0 - dna_n / 100.0), 2)
                t3_nat = round(en_nat * (1.0 - 2.0 * dna_n / 100.0), 2)
                t15_nat = round(en_nat * (1.0 + TARGET_STAFFETTA_PCT / 100.0), 2)

                nuovo_tr = {
                    "ticker": tk_new,
                    "data_ingresso": oggi_iso,
                    "ultimo_agg": oggi_iso,
                    "segnale": str(camp.get("segnale_principale") or "Rimbalzo da Sconto (A5 DNA)"),
                    "staffetta_score": int(camp.get("staffetta_score") or 75),
                    "s_score": int(camp.get("s_score") or 70),
                    "elite_tn": bool(camp.get("elite_tn")),
                    "currency": cur_n,
                    "dna_pct": dna_n,
                    "dd60_pct": float(camp.get("dd60_pct") or 0.0),
                    "capitale_ciclo_eur": cap_ciclo,
                    "taglia_eur": inv1,
                    "investito_eur": inv1,
                    "cassa_riserva_eur": cassa_ris,
                    "comm_entrata_eur": comm_att,
                    "quantita_effettiva": round(inv1 / en_nat, 6) if en_nat > 0 else 0.0,
                    "tranche_corrente": 1,
                    "tranche_eseguite": [{
                        "n": 1,
                        "data": oggi_iso,
                        "prezzo_nat": en_nat,
                        "importo_eur": inv1,
                        "comm_eur": comm_att,
                    }],
                    "primo_entry_nat": en_nat,
                    "entry_nat": en_nat,
                    "entry_eur": round(en_nat / conv_n, 2),
                    "pmc_nat": en_nat,
                    "pmc_eur": round(en_nat / conv_n, 2),
                    "prezzo_live_nat": en_nat,
                    "prezzo_live_eur": round(en_nat / conv_n, 2),
                    "livello_t2_nat": t2_nat,
                    "livello_t3_nat": t3_nat,
                    "target_15_nat": t15_nat,
                    "target_15_eur": round(t15_nat / conv_n, 2),
                    "ema10_nat": float(camp.get("ema10_nat") or en_nat),
                    "max_price_nat": en_nat,
                    "scudo_attivo_live": True,
                    "stop_fondamentale_attivo": False,
                    "in_corsa": False,
                    "stop_profit_nat": None,
                    "ultimo_sp_notificato": None,
                    "avviso_vicino_target_inviato": False,
                    "dettaglio": str(camp.get("dettaglio") or ""),
                    "fase": "TRANCHE_1",
                    "pnl_live_pct": 0.0,
                }
                st["trade_attivo"] = nuovo_tr
                st["cassa_libera"] = cassa_ris
                modificato = True
                eventi.append({
                    "tipo": "APERTURA_T1",
                    **nuovo_tr,
                })

    if st.get("ultimo_check_data") != oggi_iso:
        st["ultimo_check_data"] = oggi_iso
        modificato = True

    return st, modificato, eventi


# ==============================================================================
# SIMULATORE 12 MESI SINGOLA FORTEZZA (PER GRAFICO IN APP STILE CAVALLI PAZZI)
# ==============================================================================
def simula_12m_fortezza_palestra(
    df_ohlc,
    capitale_iniziale=CAPITALE_DEFAULT_PALESTRA_USD,
    giorni_sim=252,
    commissione_sim=COMMISSIONE_ORDINE_FINECO_USD,
    pool_minus_sim=ZAINETTO_MINUS_DEFAULT_USD,
):
    """
    Simula gli ultimi ~12 mesi (252 sedute) del Modello A5 DNA su una singola Fortezza (Fineco USD):
    - T1 su Rimbalzo da Sconto + Anti-Pallone + Candela Verde sopra EMA 10 + RSI 38..62 ↑
    - Mediazione T2 (-1x DNA) e T3 (-2x DNA) immediata in chiusura
    - Modalità Corsa: appena chiude >= +15% su PMC, attiva Pavimento Blindato +13%
      e alza lo Stop Profit ogni sera su EMA 10 (-1%, solo a salire!) fino all'esecuzione.
    - Applica commissione Fineco parametrica ($ 12,95 / $ 2,95) e Zainetto Minusvalenze (0% tasse finché > 0).
    Restituisce dict completo per grafico Plotly + metriche.
    """
    d = _calcola_indicatori_a5(df_ohlc)
    if d is None or len(d) < 70:
        return None
    if getattr(d.index, "tz", None) is not None:
        d.index = d.index.tz_localize(None)

    start_idx = max(55, len(d) - int(giorni_sim))
    cap = float(capitale_iniziale or CAPITALE_DEFAULT_PALESTRA_USD)
    comm_s = max(0.0, float(commissione_sim if commissione_sim is not None else COMMISSIONE_ORDINE_FINECO_USD))
    cassa = cap
    pool_mv = max(0.0, float(pool_minus_sim if pool_minus_sim is not None else ZAINETTO_MINUS_DEFAULT_USD))
    pos = None
    chiusi = []
    punti_t1 = []
    punti_t2 = []
    punti_t3 = []
    punti_corsa = []
    punti_exit = []
    # Tracciati a scalini per il grafico (separati con None tra un ciclo e l'altro)
    pmc_x = []
    pmc_y = []
    stop_x = []
    stop_y = []
    pmc_badges = []

    for i in range(start_idx, len(d)):
        dt = d.index[i]
        dt_iso = dt.strftime("%Y-%m-%d")
        r = d.iloc[i]
        prev_r = d.iloc[i - 1]
        c, lo = float(r["Close"]), float(r["Low"])
        ema10 = float(r["EMA_10"]) if pd.notna(r["EMA_10"]) else c

        if pos is not None:
            pos["cur"] = c
            if pos["in_corsa"]:
                # Registra il livello di Stop Profit attivo oggi prima dell'eventuale esecuzione
                stop_x.append(dt)
                stop_y.append(round(pos["stop_profit"], 2))
                # Verifica esecuzione Stop Profit blindato (+13% o scalino EMA 10 salito)
                if lo <= pos["stop_profit"]:
                    exit_p = round(pos["stop_profit"], 2)
                    # Chiude la linea PMC e aggiunge la nuvoletta finale del ciclo
                    pmc_x.append(dt)
                    pmc_y.append(round(pos["pmc"], 2))
                    pmc_x.append(None)
                    pmc_y.append(None)
                    stop_x.append(None)
                    stop_y.append(None)
                    pmc_badges.append({
                        "dt": dt, "dt_iso": dt_iso, "pmc": round(pos["pmc"], 2),
                        "tr": pos["tr"], "aperto": False,
                    })
                    pnl_p, _, _, netto, inc_net, pool_mv = _calcola_netto_chiusura_tranche(
                        pmc_nat=pos["pmc"], exit_nat=exit_p, investito_eur=pos["inv"],
                        comm_entrata_tot=pos["comm"], pool_mv=pool_mv, comm_vendita=comm_s,
                    )
                    cassa = round(cassa + inc_net, 2)
                    dur = (dt - pos["ts_in"]).days
                    es_lbl = f"🔥 EMA10 ({pnl_p:+.1f}%)" if pnl_p > (PAVIMENTO_CORSA_PCT + 1.5) else f"🛡️ Pav ({pnl_p:+.1f}%)"
                    chiusi.append({
                        "in": pos["in_dt"], "out": dt_iso, "gg": dur, "tr": pos["tr"],
                        "pmc": round(pos["pmc"], 2), "exit": exit_p, "pnl_pct": pnl_p,
                        "esito": es_lbl, "netto": netto,
                    })
                    punti_exit.append({
                        "dt": dt, "dt_iso": dt_iso, "prezzo": exit_p,
                        "netto": netto, "pnl_pct": pnl_p, "tr": pos["tr"], "gg": dur, "esito": es_lbl,
                    })
                    pos = None
                else:
                    # Resta in corsa: aggiorna linea PMC e alza Stop Profit ogni sera con EMA 10 (-1%, solo a salire)
                    pmc_x.append(dt)
                    pmc_y.append(round(pos["pmc"], 2))
                    pos["stop_profit"] = max(pos["stop_profit"], ema10 * MARGINE_STOP_EMA10)
            else:
                # Mediazione T2 / T3 (solo prima della Modalità Corsa)
                if pos["tr"] < 3:
                    soglia = -pos["dna"] if pos["tr"] == 1 else -(2.0 * pos["dna"])
                    drop_pct = ((c / pos["primo_in"]) - 1.0) * 100.0
                    if drop_pct <= soglia:
                        tr_t = pos["cap_ciclo"] * PESI_TRANCHE[pos["tr"]]
                        agg = round(min(tr_t - comm_s, cassa - comm_s), 2)
                        if agg >= 50.0:
                            cassa -= (agg + comm_s)
                            pos["comm"] += comm_s
                            pos["qty"] += agg / c
                            pos["inv"] += agg
                            pos["pmc"] = pos["inv"] / pos["qty"]
                            pos["tr"] += 1
                            pt = {"dt": dt, "dt_iso": dt_iso, "prezzo": round(c, 2), "pmc": round(pos["pmc"], 2), "tr": pos["tr"]}
                            if pos["tr"] == 2:
                                punti_t2.append(pt)
                            else:
                                punti_t3.append(pt)

                # Registra il PMC aggiornato della giornata (scende a gradino su T2/T3)
                pmc_x.append(dt)
                pmc_y.append(round(pos["pmc"], 2))

                # Attivazione Modalità Corsa su chiusura >= +15% su PMC -> Pavimento blindato +13%
                target_p = pos["pmc"] * (1.0 + TARGET_STAFFETTA_PCT / 100.0)
                if c >= target_p:
                    pav_p = pos["pmc"] * (1.0 + PAVIMENTO_CORSA_PCT / 100.0)
                    pos["in_corsa"] = True
                    pos["stop_profit"] = max(pav_p, ema10 * MARGINE_STOP_EMA10)
                    punti_corsa.append({
                        "dt": dt, "dt_iso": dt_iso, "prezzo": round(c, 2),
                        "stop_profit": round(pos["stop_profit"], 2),
                    })
                    # Primo punto della scala Stop Profit nel giorno di attivazione Corsa
                    stop_x.append(dt)
                    stop_y.append(round(pos["stop_profit"], 2))

        if pos is None and cassa >= 300.0:
            ev = _valuta_riga_trigger_a5(r, prev_r)
            if ev["pronto_t1"]:
                cap_c = cassa
                inv1 = round(cap_c * PESI_TRANCHE[0] - comm_s, 2)
                cassa -= (inv1 + comm_s)
                dna_c = round(float(r["DNA_CLAMP"]), 1)
                pos = {
                    "in_dt": dt_iso, "ts_in": dt, "primo_in": c, "pmc": c, "cur": c,
                    "qty": inv1 / c, "inv": inv1, "cap_ciclo": cap_c, "comm": comm_s,
                    "tr": 1, "dna": dna_c, "in_corsa": False, "stop_profit": 0.0,
                }
                punti_t1.append({"dt": dt, "dt_iso": dt_iso, "prezzo": round(c, 2), "dna": dna_c})
                pmc_x.append(dt)
                pmc_y.append(round(pos["pmc"], 2))

    val_ap = 0.0
    pos_aperta = None
    if pos is not None:
        # Aggiunge nuvoletta PMC anche sull'ultimo giorno della posizione attualmente aperta
        dt_last = d.index[-1]
        pmc_badges.append({
            "dt": dt_last, "dt_iso": dt_last.strftime("%Y-%m-%d"), "pmc": round(pos["pmc"], 2),
            "tr": pos["tr"], "aperto": True,
        })
        pnl_ap, _, _, net_ap, inc_ap, _ = _calcola_netto_chiusura_tranche(
            pmc_nat=pos["pmc"], exit_nat=pos["cur"], investito_eur=pos["inv"],
            comm_entrata_tot=pos["comm"], pool_mv=pool_mv, comm_vendita=comm_s,
        )
        val_ap = inc_ap
        pos_aperta = {
            "in": pos["in_dt"], "tr": pos["tr"], "pmc": round(pos["pmc"], 2),
            "cur": round(pos["cur"], 2), "pnl_pct": pnl_ap, "netto": net_ap,
            "in_corsa": bool(pos.get("in_corsa")),
            "stop_profit": round(pos["stop_profit"], 2) if pos.get("in_corsa") else None,
        }

    eq_fin = round(cassa + val_ap, 2)
    netto_tot = round(eq_fin - cap, 2)
    pct_tot = round((netto_tot / cap) * 100.0, 1) if cap > 0 else 0.0
    dur_med = round(sum(x["gg"] for x in chiusi) / len(chiusi), 1) if chiusi else 0.0
    dna_att = round(float(d["DNA_CLAMP"].iloc[-1]), 1) if pd.notna(d["DNA_CLAMP"].iloc[-1]) else 10.0

    return {
        "df_sim": d.iloc[start_idx:].copy(),
        "capitale_iniziale": cap,
        "capitale_finale": eq_fin,
        "netto_eur": netto_tot,
        "netto_pct": pct_tot,
        "commissione_sim": round(comm_s, 2),
        "pool_minus_residuo": round(pool_mv, 2),
        "dna_attuale_pct": dna_att,
        "n_chiusi": len(chiusi),
        "durata_media_gg": dur_med,
        "chiusi": chiusi,
        "pos_aperta": pos_aperta,
        "punti_t1": punti_t1,
        "punti_t2": punti_t2,
        "punti_t3": punti_t3,
        "punti_corsa": punti_corsa,
        "punti_exit": punti_exit,
        "pmc_x": pmc_x,
        "pmc_y": pmc_y,
        "stop_x": stop_x,
        "stop_y": stop_y,
        "pmc_badges": pmc_badges,
    }
