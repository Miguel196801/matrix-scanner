# -*- coding: utf-8 -*-
"""
Modulo indipendente: Staffetta Grafica Tom Nash (+15%) per MATRIX PRO.

Obiettivo:
- Applicare i 4 Super Segnali Grafici istituzionali ad alta esplosività ESCLUSIVAMENTE
  alle aziende che superano lo Scudo Tom Nash v2 (zero compromessi sulla qualità).
- Completamente disaccoppiato dal motore Core, dai PAC e dal Tracker (zero modifiche a
  pattern_engine.py e regia_tracker.py; zero chiamate API di rete extra).
- Include la logica read-only della "Pedina € 1.000 Autofinanziata" (attivata solo
  quando scatta un Super Segnale reale in mercato favorevole).
"""

import math
from datetime import datetime
import numpy as np
import pandas as pd


# Costanti operative della Staffetta (+15% con Stop stretto -5%..-6.8% => R/R >= 2.2)
MIN_SSCORE_STAFFETTA = 70
MIN_GIORNI_UTILI = 11
MIN_CLOSING_RANGE = 0.65
MIN_UP_DOWN_VOL_RATIO = 1.20
MIN_RS_20G_GIALLO_PCT = 5.0
TARGET_STAFFETTA_PCT = 15.0
MAX_ENTRY_EXTRA_PCT = 3.0
STOP_MIN_PCT = 5.0
STOP_MAX_PCT = 6.8  # Garantisce R/R >= 15.0 / 6.8 = 2.21 >= 2.20
TARGET_PEDINA_DEFAULT_EUR = 1000.0
SOGLIA_MIN_FONTE_A_EUR = 100.0

FIGURE_STAFFETTA_PATTERN = {
    "VCP (Contrazione Volatilità)",
    "Flat Base",
    "Cup & Handle",
    "Triangolo Ascendente",
    "Bull Flag",
}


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


def _calcola_indicatori_staffetta(df):
    """Prepara copia pulita del DataFrame OHLCV con medie, ATR e volumi."""
    if df is None or not isinstance(df, pd.DataFrame) or df.empty:
        return None
    req = {"Open", "High", "Low", "Close", "Volume"}
    if not req.issubset(set(df.columns)):
        return None
    d = df.dropna(subset=["Open", "High", "Low", "Close", "Volume"]).copy()
    if len(d) < 205:
        return None

    for col in ("Open", "High", "Low", "Close", "Volume"):
        d[col] = pd.to_numeric(d[col], errors="coerce")
    d = d.dropna(subset=["Open", "High", "Low", "Close", "Volume"])
    if len(d) < 205:
        return None

    d["EMA_10"] = d["Close"].ewm(span=10, adjust=False).mean()
    d["EMA_20"] = d["Close"].ewm(span=20, adjust=False).mean()
    d["EMA_21"] = d["Close"].ewm(span=21, adjust=False).mean()
    d["SMA_50"] = d["Close"].rolling(window=50).mean()
    d["SMA_200"] = d["Close"].rolling(window=200).mean()
    d["Vol_Media_20"] = d["Volume"].rolling(window=20).mean()

    # True Range e ATR 14
    prev_c = d["Close"].shift(1)
    tr = pd.concat(
        [
            d["High"] - d["Low"],
            (d["High"] - prev_c).abs(),
            (d["Low"] - prev_c).abs(),
        ],
        axis=1,
    ).max(axis=1)
    d["ATR_14"] = tr.rolling(window=14).mean()

    # RSI 14
    delta = d["Close"].diff()
    gain = delta.clip(lower=0.0).rolling(window=14).mean()
    loss = (-delta.clip(upper=0.0)).rolling(window=14).mean()
    rs = gain / loss.replace(0.0, np.nan)
    d["RSI_14"] = (100.0 - (100.0 / (1.0 + rs))).fillna(50.0)
    return d


def _calcola_forza_relativa_spy(df_tk, spy_df):
    """
    Calcola la Forza Relativa del titolo contro SPY:
    - rs_20g_pct: differenza rendimento 20 sedute (Titolo - SPY)
    - rs_60g_pct: differenza rendimento 60 sedute (Titolo - SPY)
    - rs_line_near_high60: True se la RS Line (Close / SPY) è >= 97% del suo massimo a 60 sedute
    - rs_line_breakout: True se la RS Line oggi è ai nuovi massimi (o entro -1% dal max 60gg)
    """
    out = {
        "rs_20g_pct": 0.0,
        "rs_60g_pct": 0.0,
        "rs_line_ratio_max60": 0.0,
        "rs_line_near_high60": False,
        "rs_line_breakout": False,
    }
    try:
        if df_tk is None or spy_df is None or df_tk.empty or spy_df.empty:
            return out
        c_tk = pd.to_numeric(df_tk["Close"], errors="coerce").dropna()
        c_sp = pd.to_numeric(spy_df["Close"], errors="coerce").dropna()
        # Normalizza gli indici a data pura per l'allineamento sicuro
        s1 = c_tk.copy()
        s2 = c_sp.copy()
        s1.index = pd.to_datetime(s1.index).tz_localize(None).normalize()
        s2.index = pd.to_datetime(s2.index).tz_localize(None).normalize()
        s1 = s1[~s1.index.duplicated(keep="last")]
        s2 = s2[~s2.index.duplicated(keep="last")]
        coppia = pd.concat([s1.rename("tk"), s2.rename("spy")], axis=1).dropna()
        if len(coppia) < 25:
            return out

        tk_now = float(coppia["tk"].iloc[-1])
        sp_now = float(coppia["spy"].iloc[-1])
        tk_20 = float(coppia["tk"].iloc[-21])
        sp_20 = float(coppia["spy"].iloc[-21])
        if tk_20 > 0 and sp_20 > 0:
            r_tk_20 = ((tk_now / tk_20) - 1.0) * 100.0
            r_sp_20 = ((sp_now / sp_20) - 1.0) * 100.0
            out["rs_20g_pct"] = round(r_tk_20 - r_sp_20, 2)

        if len(coppia) >= 61:
            tk_60 = float(coppia["tk"].iloc[-61])
            sp_60 = float(coppia["spy"].iloc[-61])
            if tk_60 > 0 and sp_60 > 0:
                r_tk_60 = ((tk_now / tk_60) - 1.0) * 100.0
                r_sp_60 = ((sp_now / sp_60) - 1.0) * 100.0
                out["rs_60g_pct"] = round(r_tk_60 - r_sp_60, 2)

        rs_line = coppia["tk"] / coppia["spy"].replace(0.0, np.nan)
        rs_win = rs_line.tail(min(60, len(rs_line))).dropna()
        if not rs_win.empty:
            rs_now = float(rs_win.iloc[-1])
            rs_max = float(rs_win.max())
            if rs_max > 0:
                ratio = rs_now / rs_max
                out["rs_line_ratio_max60"] = round(ratio, 4)
                out["rs_line_near_high60"] = bool(ratio >= 0.97)
                out["rs_line_breakout"] = bool(ratio >= 0.99)
    except Exception:
        pass
    return out


def _calcola_up_down_volume_ratio(df, finestra=20):
    """Calcola il rapporto tra volumi nei giorni rialzisti e volumi nei giorni ribassisti su 20 sedute."""
    if len(df) < finestra + 1:
        return 1.0
    sub = df.tail(finestra + 1)
    diff_c = sub["Close"].diff().iloc[1:]
    vols = sub["Volume"].iloc[1:]
    up_v = float(vols[diff_c >= 0.0].sum())
    dn_v = float(vols[diff_c < 0.0].sum())
    if dn_v <= 0:
        return 2.5 if up_v > 0 else 1.0
    return round(up_v / dn_v, 2)


def _calcola_closing_range(row):
    """Restituisce la posizione della chiusura nella candela (0.0 = minimo, 1.0 = massimo)."""
    hi = float(row["High"])
    lo = float(row["Low"])
    cl = float(row["Close"])
    rng = hi - lo
    if rng <= 1e-9:
        return 0.5
    return round(max(0.0, min(1.0, (cl - lo) / rng)), 3)


def _rileva_pocket_pivot(df, rs_info, vol_ratio):
    """
    Super Segnale 1 — Pocket Pivot Istituzionale (Gil Morales / Chris Kacher):
    - Candela verde (Close > Open e Close > Close_ieri).
    - Vicina a EMA 10, EMA 20 o SMA 50 (appoggio o uscita dalla base, non estesa).
    - Volume odierno > massimo volume di tutte le sedute rosse degli ultimi 10 giorni (e >= 1.15x media 20gg).
    - Forza relativa costruttiva vs SPY (rs_20g >= 0% oppure RS Line vicino ai massimi 60gg).
    """
    if len(df) < 55:
        return None
    oggi = df.iloc[-1]
    ieri = df.iloc[-2]
    p_now = float(oggi["Close"])
    o_now = float(oggi["Open"])
    lo_now = float(oggi["Low"])
    p_prev = float(ieri["Close"])
    v_now = float(oggi["Volume"])
    if p_now <= o_now or p_now <= p_prev or vol_ratio < 1.15:
        return None

    ema10 = float(oggi["EMA_10"])
    ema20 = float(oggi["EMA_20"])
    sma50 = float(oggi["SMA_50"])
    # Verifica vicinanza a una delle 3 medie chiave (minimo o chiusura ieri vicino alla media, oggi non esteso)
    vicino_media = False
    for m_val in (ema10, ema20, sma50):
        if m_val > 0:
            dist_lo = ((lo_now - m_val) / m_val) * 100.0
            dist_prev = ((p_prev - m_val) / m_val) * 100.0
            if (-3.0 <= dist_lo <= 3.5) or (-3.0 <= dist_prev <= 3.5):
                vicino_media = True
                break
    if not vicino_media:
        return None

    # Evita titoli già troppo estesi rispetto a EMA 20 / SMA 50
    if ema20 > 0 and ((p_now / ema20) - 1.0) * 100.0 > 7.0:
        return None
    if sma50 > 0 and ((p_now / sma50) - 1.0) * 100.0 > 12.0:
        return None

    # Massimo volume delle sedute rosse (Close < Close precedente) nei 10 giorni precedenti
    win11 = df.iloc[-12:-1]
    diff_10 = win11["Close"].diff().iloc[1:]
    vol_10 = win11["Volume"].iloc[1:]
    vol_rossi = vol_10[diff_10 < 0.0]
    if vol_rossi.empty:
        # Nessuna seduta rossa negli ultimi 10gg: richiede almeno 1.45x la media 20gg
        if vol_ratio < 1.45:
            return None
        max_vol_rosso = float(oggi["Vol_Media_20"])
    else:
        max_vol_rosso = float(vol_rossi.max())
        if v_now <= max_vol_rosso:
            return None

    # Conferma RS costruttiva
    if rs_info["rs_20g_pct"] < 0.0 and not rs_info["rs_line_near_high60"]:
        return None

    rapporto_rosso = round(v_now / max(1.0, max_vol_rosso), 2)
    base_score = 78.0
    if rapporto_rosso >= 1.30:
        base_score += 5.0
    if rs_info["rs_line_near_high60"]:
        base_score += 5.0
    if p_now > sma50:
        base_score += 3.0

    stop_tec = min(lo_now, float(df["Low"].iloc[-5:].min()), ema20 * 0.985)
    return {
        "segnale": "🔥 Pocket Pivot Istituzionale",
        "codice": "POCKET_PIVOT",
        "base_score": base_score,
        "stop_tec": stop_tec,
        "dettaglio": (
            f"Volume {vol_ratio:.2f}x ({rapporto_rosso:.2f}x max sedute rosse 10gg) "
            f"con spinta da EMA10/20/SMA50"
        ),
    }


def _rileva_pattern_rs_breakout(df, ticker, pattern_alerts, rs_info, vol_ratio):
    """
    Super Segnale 2 — VCP / Flat Base / Cup & Handle + RS Breakout:
    - Riaggancia il breakout fresco già validato da pattern_engine.py + RS Line ai massimi 60gg.
    - In alternativa rileva un breakout fresco pulito da base stretta 20gg (<= 14%) con volumi >= 1.35x e RS Line sui massimi.
    """
    p_now = float(df["Close"].iloc[-1])
    tk_u = str(ticker).strip().upper()
    if not rs_info["rs_line_near_high60"]:
        return None

    # 1) Aggancio diretto ai breakout freschi di pattern_engine.py (zero duplicazione di lavoro)
    al_trovato = None
    if isinstance(pattern_alerts, dict):
        for cat in ("buy_nuovo", "buy_nuovo_raw", "buy_incremento"):
            for al in (pattern_alerts.get(cat) or []):
                if isinstance(al, dict) and str(al.get("ticker", "")).strip().upper() == tk_u:
                    fig = str(al.get("figura") or "")
                    st_tr = str(al.get("stato_trigger") or "").upper()
                    dist_y = _safe_float(al.get("dist_y_pct"), -99.0)
                    if fig in FIGURE_STAFFETTA_PATTERN and ("BREAKOUT" in st_tr or (0.0 <= dist_y <= 3.5)):
                        al_trovato = al
                        break
            if al_trovato:
                break

    if al_trovato is not None:
        fig_nome = str(al_trovato.get("figura") or "Pattern Breakout")
        conf_pat = _safe_float(al_trovato.get("confidenza"), 80.0)
        base_score = min(88.0, 72.0 + max(0.0, (conf_pat - 75.0) * 0.6))
        if rs_info["rs_line_breakout"]:
            base_score += 5.0
        return {
            "segnale": f"🎯 {fig_nome} + RS Breakout",
            "codice": "PATTERN_RS_BREAKOUT",
            "base_score": base_score,
            "stop_tec": _safe_float(al_trovato.get("stop_price"), p_now * 0.94),
            "dettaglio": f"{al_trovato.get('motivo', fig_nome)} + RS Line ai massimi 60gg",
        }

    # 2) Breakout fresco da base stretta 20gg (escursione <= 14%) + Vol >= 1.35x + RS Line ai massimi
    base20 = df.iloc[-21:-1]
    hi20 = float(base20["High"].max())
    lo20 = float(base20["Low"].min())
    if hi20 <= 0 or lo20 <= 0:
        return None
    amp20 = ((hi20 - lo20) / hi20) * 100.0
    dist_hi = ((p_now / hi20) - 1.0) * 100.0
    if amp20 <= 14.0 and (0.0 <= dist_hi <= 3.5) and vol_ratio >= 1.35:
        base_score = 77.0 + (4.0 if rs_info["rs_line_breakout"] else 0.0) + (3.0 if vol_ratio >= 1.60 else 0.0)
        return {
            "segnale": "🎯 Base Stretta + RS Breakout",
            "codice": "PATTERN_RS_BREAKOUT",
            "base_score": base_score,
            "stop_tec": max(lo20, p_now * 0.935),
            "dettaglio": f"Rottura base stretta 20gg ({amp20:.1f}%) con volumi {vol_ratio:.2f}x + RS Line ai massimi",
        }
    return None


def _rileva_pullback_ema10_21(df, vol_ratio):
    """
    Super Segnale 3 — Pullback Chirurgico su EMA 10 / EMA 21 con Dry-Up Volumi:
    - Impulso recente >= +12% (dal minimo a 35gg al picco tra 3 e 15 sedute fa).
    - Scarico ordinato con appoggio vicino a EMA 10 / EMA 21 e dry-up volumi (<= 0.75x media 20gg).
    - Prima candela verde di ripartenza oggi (Close > Open e Close > High di ieri).
    """
    if len(df) < 40:
        return None
    oggi = df.iloc[-1]
    ieri = df.iloc[-2]
    p_now = float(oggi["Close"])
    o_now = float(oggi["Open"])
    hi_prev = float(ieri["High"])
    ema10 = float(oggi["EMA_10"])
    ema21 = float(oggi["EMA_21"])

    # Candela verde di ripartenza sopra il massimo di ieri e sopra EMA 21
    if not (p_now > o_now and p_now > hi_prev and p_now > ema21):
        return None

    # Impulso precedente forte >= +12%
    fin_picco = df.iloc[-16:-2]
    hi_picco = float(fin_picco["High"].max())
    lo_35 = float(df.iloc[-36:-5]["Low"].min())
    if lo_35 <= 0 or ((hi_picco / lo_35) - 1.0) * 100.0 < 12.0:
        return None

    # Ritracciamento ordinato verso EMA 10 / EMA 21 negli ultimi 3 giorni
    lo_rec3 = float(df.iloc[-4:-1]["Low"].min())
    tocca_ema = (
        (ema10 > 0 and -2.5 <= ((lo_rec3 - ema10) / ema10) * 100.0 <= 2.0)
        or (ema21 > 0 and -2.5 <= ((lo_rec3 - ema21) / ema21) * 100.0 <= 2.0)
    )
    if not tocca_ema:
        return None

    # Dry-up dei volumi durante lo scarico (media ultime 3 sedute prima di oggi <= 0.75x media 20gg)
    vol_scarico = float(df.iloc[-4:-1]["Volume"].mean())
    vol_med20 = float(oggi["Vol_Media_20"])
    if vol_med20 <= 0 or (vol_scarico / vol_med20) > 0.75:
        return None

    # Evita di comprare troppo esteso sopra il picco
    if p_now > hi_picco * 1.03:
        return None

    dry_ratio = round(vol_scarico / vol_med20, 2)
    base_score = 77.0 + (4.0 if dry_ratio <= 0.65 else 0.0) + (4.0 if vol_ratio >= 1.15 else 0.0)
    return {
        "segnale": "⚡ Pullback EMA 10/21 + Ripartenza",
        "codice": "PULLBACK_EMA",
        "base_score": base_score,
        "stop_tec": min(lo_rec3, float(oggi["Low"])),
        "dettaglio": f"Scarico a volumi asciutti ({dry_ratio:.2f}x) su EMA 10/21 + ripartenza sopra max ieri",
    }


def _rileva_power_breakout_ep(df, closing_range, vol_ratio):
    """
    Super Segnale 4 — Power Breakout / Episodic Pivot:
    - Espansione >= +4.0% rispetto alla chiusura precedente.
    - Volumi >= 2.0x media 20gg.
    - Chiusura nel top 25% della candela (Closing Range >= 0.75).
    - Non esteso oltre +10.0% sopra la SMA 50.
    """
    oggi = df.iloc[-1]
    ieri = df.iloc[-2]
    p_now = float(oggi["Close"])
    p_prev = float(ieri["Close"])
    sma50 = float(oggi["SMA_50"])
    if p_prev <= 0 or sma50 <= 0:
        return None

    var_pct = ((p_now / p_prev) - 1.0) * 100.0
    dist_50 = ((p_now / sma50) - 1.0) * 100.0
    if var_pct < 4.0 or vol_ratio < 2.0 or closing_range < 0.75 or dist_50 > 10.0 or p_now < sma50:
        return None

    base_score = 80.0 + (5.0 if vol_ratio >= 2.5 else 0.0) + (3.0 if var_pct >= 6.0 else 0.0)
    stop_tec = min(float(oggi["Low"]), p_now * 0.94)
    return {
        "segnale": "🚀 Power Breakout / Episodic Pivot",
        "codice": "POWER_EP",
        "base_score": base_score,
        "stop_tec": stop_tec,
        "dettaglio": f"Espansione +{var_pct:.1f}% con volumi {vol_ratio:.2f}x e chiusura top {int(round((1-closing_range)*100))}%",
    }


def _calcola_livelli_operativi(prezzo_nat, stop_tec, atr_14, eurusd_rate, currency, ema10_val):
    """
    Calcola livelli Trade Republic con stop stretto -5.0%..-6.8% e target +15.0%
    (garantisce sempre R/R >= 2.20).
    """
    p = float(prezzo_nat)
    max_entry = round(p * (1.0 + MAX_ENTRY_EXTRA_PCT / 100.0), 2)
    target_15 = round(p * (1.0 + TARGET_STAFFETTA_PCT / 100.0), 2)

    # Stop stretto ancorato al supporto tecnico ma vincolato in [-6.8%, -5.0%]
    stop_min_p = p * (1.0 - STOP_MAX_PCT / 100.0)  # -6.8%
    stop_max_p = p * (1.0 - STOP_MIN_PCT / 100.0)  # -5.0%
    cand_s = float(stop_tec) - 0.25 * float(atr_14 or (p * 0.02))
    stop_nat = round(max(stop_min_p, min(stop_max_p, cand_s)), 2)

    rischio = max(0.01, p - stop_nat)
    rend = max(0.01, target_15 - p)
    rr = round(rend / rischio, 2)
    stop_pct = round(((stop_nat / p) - 1.0) * 100.0, 1)

    conv = float(eurusd_rate) if (str(currency).upper() == "USD" and float(eurusd_rate or 0) > 0) else 1.0
    return {
        "prezzo_nat": round(p, 2),
        "prezzo_eur": round(p / conv, 2),
        "max_entry_nat": max_entry,
        "max_entry_eur": round(max_entry / conv, 2),
        "stop_nat": stop_nat,
        "stop_eur": round(stop_nat / conv, 2),
        "stop_pct": stop_pct,
        "target_nat": target_15,
        "target_eur": round(target_15 / conv, 2),
        "target_pct": TARGET_STAFFETTA_PCT,
        "ema10_nat": round(float(ema10_val), 2),
        "ema10_eur": round(float(ema10_val) / conv, 2),
        "rr": rr,
        "currency": str(currency or "USD").upper(),
    }


def calcola_piano_pedina_staffetta(
    portafoglio,
    salute_map,
    liq_libera=0.0,
    esclusioni=None,
    target_eur=TARGET_PEDINA_DEFAULT_EUR,
    campione_attivo=None,
):
    """
    Calcola in SOLA LETTURA come autofinanziare la Pedina Staffetta (target € 1.000)
    SOLO in presenza di un Super Segnale attivo in mercato favorevole.

    Regole inderogabili di sicurezza:
    - MAI toccare quote PAC (attive o sospese).
    - MAI vendere posizioni in perdita (P&L < 0%).
    - MAI toccare titoli in '🚫 Esclusioni Switch'.
    - MAI svendere per briciole campioni protetti da Scudo Tom Nash (< +35%).
    """
    if campione_attivo is None:
        return {
            "attiva": False,
            "target_eur": round(float(target_eur), 2),
            "totale_disponibile_eur": round(max(0.0, float(liq_libera or 0.0)), 2),
            "fonti": [],
            "messaggio": "Pedina ferma: nessun Super Segnale Staffetta attivo oggi.",
        }

    escl_set = {str(x).strip().upper() for x in (esclusioni or []) if str(x).strip()}
    cassa = round(max(0.0, float(liq_libera or 0.0)), 2)
    fonti = []
    tot_disp = cassa
    if cassa >= 1.0:
        fonti.append({
            "tipo": "Cassa Libera",
            "ticker": "EUR",
            "pct_vendita": 0,
            "netto_eur": cassa,
            "tasse_eur": 0.0,
            "nota": "Liquidità già presente sul conto",
        })

    # Raccoglie candidati Spot puri in positivo, NON esclusi e NON PAC
    spot_rotab_base = []     # Priorità 1: Spot non protetti da Scudo Tom Nash in positivo (es. TTWO)
    spot_raccolto_50 = []    # Priorità 2: Raccolto parziale 50% Spot in forte profitto >= +35% (>= € 100 netti)
    protetti_non_toccati = []

    oggi = datetime.now()
    for pos in (portafoglio or []):
        tk = str(pos.get("Ticker") or "").strip().upper()
        if not tk:
            continue
        q_tot = _safe_float(pos.get("Quantita"), 0.0) or 0.0
        pmc = _safe_float(pos.get("Prezzo_Medio"), 0.0) or 0.0
        p_att = _safe_float(pos.get("Prezzo_Attuale_EUR"), 0.0) or 0.0
        if q_tot <= 0 or pmc <= 0:
            continue
        inf = (salute_map or {}).get(tk) or {}
        if p_att <= 0:
            val_inf = _safe_float(inf.get("val_att"), 0.0) or 0.0
            p_att = (val_inf / q_tot) if val_inf > 0 else pmc

        q_pac, q_spot = _ripartizione_pac_spot_ro(pos)
        if q_spot <= 1e-6:
            continue  # Protezione assoluta PAC

        pnl_pct = ((p_att / pmc) - 1.0) * 100.0
        if pnl_pct < 0.0:
            continue  # Mai vendere in perdita

        if tk in escl_set:
            protetti_non_toccati.append(f"{tk} (escluso)")
            continue

        scudo_tn = bool(inf.get("scudo_tom_nash"))
        val_spot_att = q_spot * p_att
        val_spot_car = q_spot * pmc
        gain_spot = max(0.0, val_spot_att - val_spot_car)

        # Priorità 2: Raccolto 50% Spot su forte profitto (>= +35%) con anti-briciole >= € 100 netti
        if pnl_pct >= 35.0:
            tasse_50 = round(gain_spot * 0.5 * 0.26, 2)
            netto_50 = round((val_spot_att * 0.5) - tasse_50 - 2.0, 2)
            if netto_50 >= SOGLIA_MIN_FONTE_A_EUR:
                spot_raccolto_50.append({
                    "tipo": "Raccolto Profitti 50% Spot",
                    "ticker": tk,
                    "pct_vendita": 50,
                    "pnl_pct": round(pnl_pct, 1),
                    "netto_eur": netto_50,
                    "tasse_eur": tasse_50,
                    "nota": f"Profitto {pnl_pct:+.1f}% (50% quota Spot)",
                })
            else:
                protetti_non_toccati.append(f"{tk} (+{pnl_pct:.0f}% ma 50% = € {netto_50:.0f} < € 100)")
            continue

        # Se ha Scudo Tom Nash attivo e P&L < +35%, NON va mai svenduto per briciole
        if scudo_tn:
            protetti_non_toccati.append(f"{tk} (Scudo Tom Nash +{pnl_pct:.1f}%)")
            continue

        # Priorità 1: Quota Spot in positivo SENZA Scudo Tom Nash (es. TTWO)
        gg_det = inf.get("giorni_detenzione")
        if gg_det is None and pos.get("Data_Acquisto"):
            try:
                gg_det = (oggi - datetime.strptime(str(pos.get("Data_Acquisto"))[:10], "%Y-%m-%d")).days
            except Exception:
                gg_det = 0
        tasse_100 = round(gain_spot * 0.26, 2)
        netto_100 = round(val_spot_att - tasse_100 - 2.0, 2)
        if netto_100 >= 100.0:
            nota_pac = f" (solo quota Spot, PAC intoccato)" if q_pac > 1e-6 else ""
            spot_rotab_base.append({
                "tipo": "Rotazione Spot Non Protetto",
                "ticker": tk,
                "pct_vendita": int(round((q_spot / q_tot) * 100.0)),
                "pnl_pct": round(pnl_pct, 1),
                "netto_eur": netto_100,
                "tasse_eur": tasse_100,
                "s_score": int(inf.get("s_score", 55) or 55),
                "nota": f"Spot {pnl_pct:+.1f}%, no Scudo Tom Nash{nota_pac}",
            })

    # Ordina i candidati: prima S-Score più basso / ricavo netto maggiore
    spot_rotab_base.sort(key=lambda x: (x.get("s_score", 55), -x["netto_eur"]))
    spot_raccolto_50.sort(key=lambda x: -x["netto_eur"])

    for cand in spot_rotab_base + spot_raccolto_50:
        if tot_disp >= target_eur - 1.0:
            break
        fonti.append(cand)
        tot_disp = round(tot_disp + cand["netto_eur"], 2)

    mancante = round(max(0.0, float(target_eur) - tot_disp), 2)
    if tot_disp >= target_eur:
        stato = "PRONTA_1000"
        msg = f"Pedina completa (€ {tot_disp:,.2f} netti disponibili, target € {target_eur:,.0f} raggiunto)."
    elif tot_disp >= 250.0:
        stato = "PARZIALE_SICURA"
        nota_prot = f" — protetti e NON toccati: {', '.join(protetti_non_toccati)}" if protetti_non_toccati else ""
        msg = (
            f"Pedina attivabile subito con € {tot_disp:,.2f} netti senza svendere campioni Tom Nash per briciole"
            f"{nota_prot}. Porterai la pedina a € {target_eur:,.0f} (mancano € {mancante:,.2f}) con i primi gain "
            f"o quando maturerà un vero profitto Spot."
        )
    else:
        stato = "NON_ATTIVABILE"
        # Su portafogli piccoli o senza provvista sufficiente nasconde le righe di vendita per massima chiarezza
        fonti = []
        msg = (
            "🎓 Modalità Vetrina / Simulazione (nessuna vendita richiesta — portafoglio sotto soglia Pedina € 1.000 "
            "oppure titoli protetti in PAC/Scudo Tom Nash). Segui la Palestra Virtuale senza toccare i tuoi titoli!"
        )

    return {
        "attiva": True,
        "stato": stato,
        "target_eur": round(float(target_eur), 2),
        "totale_disponibile_eur": tot_disp,
        "mancante_eur": mancante,
        "fonti": fonti,
        "protetti_non_toccati": protetti_non_toccati,
        "messaggio": msg,
    }


def valuta_staffetta_tom_nash(
    watchlist_tickers,
    ohlc_map,
    spy_df,
    info_getter,
    s_score_fn,
    tom_nash_fn,
    metriche_scan=None,
    pattern_alerts=None,
    spy_stato="giallo",
    eurusd_rate=1.10,
    portafoglio=None,
    salute_map=None,
    liq_libera=0.0,
    esclusioni=None,
    cooldown_tickers=None,
    target_pedina_eur=TARGET_PEDINA_DEFAULT_EUR,
):
    """
    Motore principale della Staffetta Grafica Tom Nash (+15%).
    Restituisce un dizionario pulito e serializzabile pronto per la UI e per i test headless.
    """
    spy_st = str(spy_stato or "giallo").strip().lower()
    regime_rosso = (spy_st == "rosso")
    regime_giallo = (spy_st == "giallo")
    cooldown_set = {str(x).strip().upper() for x in (cooldown_tickers or [])}
    metriche_d = metriche_scan if isinstance(metriche_scan, dict) else {}

    tks_unici = list(dict.fromkeys([str(t).strip().upper() for t in (watchlist_tickers or []) if str(t).strip()]))

    campioni = []
    rampa = []
    stats_cancelli = {
        "totale_analizzati": len(tks_unici),
        "passa_cancello1_fondamentali": 0,
        "passa_cancello2_sma200": 0,
        "passa_cancello2_qualita_candela": 0,
        "super_segnali_trovati": 0,
    }

    for tk in tks_unici:
        if tk in cooldown_set:
            continue
        df_raw = (ohlc_map or {}).get(tk)
        d = _calcola_indicatori_staffetta(df_raw)
        if d is None:
            continue

        # Cancello 1 — Fondamentali Tom Nash v2 + S-Score >= 70 + Utili > 10gg
        inf = {}
        try:
            inf = info_getter(tk) or {}
        except Exception:
            inf = {}
        met = metriche_d.get(tk) or {}
        s_sc = met.get("S_Score")
        if s_sc is None:
            try:
                s_sc = int(s_score_fn(inf) or 50)
            except Exception:
                s_sc = 50
        else:
            s_sc = int(s_sc or 50)

        if s_sc < MIN_SSCORE_STAFFETTA:
            continue

        gg_ut = met.get("Giorni_Utili")
        if gg_ut is not None and 0 <= int(gg_ut) < MIN_GIORNI_UTILI:
            continue

        tn = tom_nash_fn(inf, s_score=s_sc) if callable(tom_nash_fn) else {}
        if not bool(tn.get("scudo_tom_nash")):
            continue

        stats_cancelli["passa_cancello1_fondamentali"] += 1

        # Cancello 2 — Trend sopra SMA 200 (piatta o crescente) + Forza Relativa vs SPY
        oggi = d.iloc[-1]
        p_now = float(oggi["Close"])
        sma200_now = float(oggi["SMA_200"])
        sma200_20 = float(d["SMA_200"].iloc[-21]) if len(d) >= 221 and pd.notna(d["SMA_200"].iloc[-21]) else sma200_now
        sma50_now = float(oggi["SMA_50"])
        ema10_now = float(oggi["EMA_10"])
        ema21_now = float(oggi["EMA_21"])
        vol_med20 = float(oggi["Vol_Media_20"])
        vol_ratio = (float(oggi["Volume"]) / vol_med20) if vol_med20 > 0 else 0.0
        rsi_now = float(oggi["RSI_14"])
        atr_14 = float(oggi["ATR_14"]) if pd.notna(oggi["ATR_14"]) else (p_now * 0.02)

        if sma200_now <= 0 or p_now <= sma200_now or sma200_now < sma200_20 * 0.995:
            continue

        stats_cancelli["passa_cancello2_sma200"] += 1

        rs_info = _calcola_forza_relativa_spy(d, spy_df)
        closing_range = _calcola_closing_range(oggi)
        ud_vol_ratio = _calcola_up_down_volume_ratio(d, finestra=20)
        currency = str(inf.get("currency") or "USD").upper()
        elite_tn = bool(tn.get("elite_tn"))
        bonus_m = int(tn.get("bonus_multipli") or 0)

        # Verifica Cancello 2 Qualità Candela & Regime (per Campione Prontissimo)
        rs_regime_ok = (not regime_giallo) or (rs_info["rs_20g_pct"] >= MIN_RS_20G_GIALLO_PCT)
        qualita_candela_ok = (closing_range >= MIN_CLOSING_RANGE) and (ud_vol_ratio >= MIN_UP_DOWN_VOL_RATIO)
        if qualita_candela_ok:
            stats_cancelli["passa_cancello2_qualita_candela"] += 1

        # Cancello 3 — I 4 Super Segnali +15%
        segnali_tk = []
        if (not regime_rosso) and rs_regime_ok and qualita_candela_ok and rsi_now <= 75.0:
            for fn_s in (
                lambda: _rileva_pocket_pivot(d, rs_info, vol_ratio),
                lambda: _rileva_pattern_rs_breakout(d, tk, pattern_alerts, rs_info, vol_ratio),
                lambda: _rileva_pullback_ema10_21(d, vol_ratio),
                lambda: _rileva_power_breakout_ep(d, closing_range, vol_ratio),
            ):
                res_s = fn_s()
                if res_s:
                    segnali_tk.append(res_s)

        if segnali_tk:
            stats_cancelli["super_segnali_trovati"] += 1
            best_s = max(segnali_tk, key=lambda x: x["base_score"])
            # Calcolo Staffetta-Score 0-100 (confluenza + qualità fondamentale + RS)
            sc = float(best_s["base_score"])
            if len(segnali_tk) >= 2:
                sc += 8.0
            if elite_tn:
                sc += 6.0
            elif bonus_m > 0:
                sc += 3.0
            if s_sc >= 85:
                sc += 4.0
            if rs_info["rs_20g_pct"] >= 8.0:
                sc += 5.0
            elif rs_info["rs_20g_pct"] >= 4.0:
                sc += 3.0
            if ud_vol_ratio >= 1.50:
                sc += 3.0
            staffetta_score = int(max(0, min(100, round(sc))))

            livelli = _calcola_livelli_operativi(p_now, best_s["stop_tec"], atr_14, eurusd_rate, currency, ema10_now)
            nomi_seg = [s["segnale"] for s in segnali_tk]
            campioni.append({
                "ticker": tk,
                "staffetta_score": staffetta_score,
                "segnale_principale": best_s["segnale"],
                "tutti_segnali": nomi_seg,
                "dettaglio": best_s["dettaglio"],
                "s_score": s_sc,
                "elite_tn": elite_tn,
                "bonus_multipli": bonus_m,
                "badge_multipli": str(tn.get("badge_multipli") or ""),
                "rs_20g_pct": rs_info["rs_20g_pct"],
                "rs_60g_pct": rs_info["rs_60g_pct"],
                "rs_line_near_high60": rs_info["rs_line_near_high60"],
                "closing_range_pct": int(round(closing_range * 100.0)),
                "up_down_vol": ud_vol_ratio,
                "vol_ratio": round(vol_ratio, 2),
                "rsi": round(rsi_now, 1),
                "dist_sma50_pct": round(((p_now / sma50_now) - 1.0) * 100.0, 1) if sma50_now > 0 else 0.0,
                "dist_sma200_pct": round(((p_now / sma200_now) - 1.0) * 100.0, 1),
                **livelli,
            })
        else:
            # Valutazione "⏳ In Rampa di Lancio" (titoli Tom Nash v2 sopra SMA 200 vicini al trigger)
            hi20 = float(d["High"].iloc[-20:].max())
            dist_hi20 = ((p_now / hi20) - 1.0) * 100.0 if hi20 > 0 else -99.0
            dist_ema21 = ((p_now / ema21_now) - 1.0) * 100.0 if ema21_now > 0 else 99.0
            dist_sma50 = ((p_now / sma50_now) - 1.0) * 100.0 if sma50_now > 0 else 99.0

            # Controlla anche se è in Pre-Breakout su pattern_engine.py
            pre_pat_txt = ""
            if isinstance(pattern_alerts, dict):
                al_p = (pattern_alerts.get("per_ticker") or {}).get(tk)
                if isinstance(al_p, dict) and al_p.get("lato") == "BUY" and "PRE" in str(al_p.get("stato_trigger", "")).upper():
                    pre_pat_txt = f"Pre-Breakout {al_p.get('figura', '')} ({al_p.get('dist_y_pct', 0):+.1f}%)"

            motivo_rampa = ""
            vicinanza_sc = 0.0
            if pre_pat_txt:
                motivo_rampa = pre_pat_txt
                vicinanza_sc = 28.0
            elif -4.5 <= dist_hi20 <= 0.0 and (rs_info["rs_20g_pct"] >= 0.0 or rs_info["rs_line_near_high60"]):
                motivo_rampa = f"A {dist_hi20:+.1f}% dal breakout 20gg (${hi20:.2f})"
                vicinanza_sc = 24.0 + (4.5 + dist_hi20)
            elif -3.0 <= dist_ema21 <= 3.0 and rs_info["rs_20g_pct"] >= 0.0:
                motivo_rampa = f"In appoggio su EMA 21 ({dist_ema21:+.1f}%) — pronto a Pocket Pivot/Ripartenza"
                vicinanza_sc = 20.0
            elif -4.0 <= dist_sma50 <= 4.0 and (rs_info["rs_20g_pct"] >= 0.0 or ud_vol_ratio >= 1.05):
                motivo_rampa = f"In zona SMA 50 ({dist_sma50:+.1f}%) sopra SMA 200 (+{((p_now/sma200_now)-1)*100:.1f}%)"
                vicinanza_sc = 16.0

            if motivo_rampa and rsi_now <= 74.0:
                score_r = (
                    vicinanza_sc
                    + (s_sc * 0.35)
                    + (8.0 if elite_tn else 0.0)
                    + max(-5.0, min(15.0, rs_info["rs_20g_pct"]))
                    + (6.0 if ud_vol_ratio >= MIN_UP_DOWN_VOL_RATIO else 0.0)
                )
                conv_r = float(eurusd_rate) if (currency == "USD" and float(eurusd_rate or 0) > 0) else 1.0
                # Variazione percentuale della seduta odierna rispetto alla chiusura precedente
                p_prev_r = float(d["Close"].iloc[-2]) if len(d) >= 2 else p_now
                var_oggi_r = round(((p_now / p_prev_r) - 1.0) * 100.0, 2) if p_prev_r > 0 else 0.0
                rampa.append({
                    "ticker": tk,
                    "rampa_score": round(score_r, 1),
                    "prezzo_nat": round(p_now, 2),
                    "prezzo_eur": round(p_now / conv_r, 2),
                    "var_oggi_pct": var_oggi_r,
                    "rsi": round(float(rsi_now), 1),
                    "currency": currency,
                    "s_score": s_sc,
                    "elite_tn": elite_tn,
                    "bonus_multipli": bonus_m,
                    "rs_20g_pct": rs_info["rs_20g_pct"],
                    "up_down_vol": ud_vol_ratio,
                    "closing_range_pct": int(round(closing_range * 100.0)),
                    "dist_sma50_pct": round(dist_sma50, 1),
                    "dist_sma200_pct": round(((p_now / sma200_now) - 1.0) * 100.0, 1),
                    "trigger_watch": round(hi20, 2),
                    "motivo": motivo_rampa,
                })

    campioni.sort(key=lambda x: (-x["staffetta_score"], -x["rs_20g_pct"], -x["s_score"]))
    rampa.sort(key=lambda x: (-x["rampa_score"], -x["rs_20g_pct"], -x["s_score"]))

    campione_top = campioni[0] if campioni else None
    rampa_top3 = rampa[:3]

    # Calcolo Pedina € 1.000 Autofinanziata (SOLO se esiste un campione pronto in mercato favorevole)
    pedina = calcola_piano_pedina_staffetta(
        portafoglio=portafoglio,
        salute_map=salute_map,
        liq_libera=liq_libera,
        esclusioni=esclusioni,
        target_eur=target_pedina_eur,
        campione_attivo=campione_top,
    )

    if regime_rosso:
        stato_box = "ATTESA_REGIME_ROSSO"
        motivo_box = "Regime SPY ROSSO — nuovi ingressi Staffetta sospesi per protezione del capitale."
    elif campione_top is not None:
        stato_box = "SEGNALE_ATTIVO"
        motivo_box = f"Campione pronto: {campione_top['ticker']} ({campione_top['segnale_principale']})"
    else:
        stato_box = "ATTESA_NESSUN_SEGNALE"
        if regime_giallo:
            motivo_box = (
                "Mercato SPY GIALLO: nessun titolo Tom Nash v2 supera oggi tutti i 3 Cancelli "
                "(incl. RS 20gg >= +5% vs SPY, Closing Range >= 65% e Up/Down Vol >= 1,20x). Attendi senza forzare."
            )
        else:
            motivo_box = (
                "Nessun titolo Tom Nash v2 ha acceso oggi un Super Segnale completo (+15%) "
                "con Closing Range >= 65% e Up/Down Vol >= 1,20x. Monitora i titoli In Rampa di Lancio."
            )

    return {
        "stato_box": stato_box,
        "motivo_box": motivo_box,
        "spy_stato": spy_st,
        "campione": campione_top,
        "altri_campioni_count": max(0, len(campioni) - 1),
        "rampa_lancio": rampa_top3,
        "pedina": pedina,
        "stats": stats_cancelli,
    }


# ==============================================================================
# MOTORE PALESTRA VIRTUALE € 1.000 (ZERO STREAMLIT — USATO DA APP E GITHUB ACTIONS)
# ==============================================================================
COMMISSIONI_TR_ROUNDTRIP_EUR = 2.0  # € 1,00 acquisto + € 1,00 vendita Trade Republic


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
    ocf = _safe_float(info.get("operatingCashflow"), None)
    fcf = _safe_float(info.get("freeCashflow"), None)

    # Guardia anti-illusione contabile: se il margine operativo è in perdita reale (< -5%),
    # non assegna il bonus profitMargins e penalizza chi è in grave perdita operativa con cash-burn
    if om is not None and om < -0.05:
        if om < -0.20 and ((ocf is not None and ocf < 0) or (fcf is not None and fcf < 0)):
            score -= 15
    else:
        if pm > 0.15:
            score += 10
        elif pm > 0.05:
            score += 5

    rg = _safe_float(info.get("revenueGrowth"), 0.0)
    if rg is None:
        rg = 0.0
    if rg > 0.10:
        score += 10
    elif rg > 0:
        score += 5

    # Tetto massimo 60 se coesistono perdita operativa severa (< -20%) e doppio cash-burn (OCF < 0 e FCF < 0)
    if (om is not None and om < -0.20) and (ocf is not None and ocf < 0) and (fcf is not None and fcf < 0):
        score = min(score, 60)
    return int(max(0, min(100, score)))


def valuta_fondamentali_tom_nash_standalone(info_dict, s_score=50):
    """Replica al 100% _valuta_fondamentali_tom_nash() v2 di scanner.py per uso headless."""
    info = info_dict if isinstance(info_dict, dict) else {}
    rev_g = _safe_float(info.get("revenueGrowth"))
    earn_g = _safe_float(info.get("earningsGrowth"))
    op_m = _safe_float(info.get("operatingMargins"))
    fcf = _safe_float(info.get("freeCashflow"))
    mcap = _safe_float(info.get("marketCap"))
    trail_pe = _safe_float(info.get("trailingPE"))
    fwd_pe = _safe_float(info.get("forwardPE"))

    s_sc_int = int(s_score or 50)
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


def stato_iniziale_palestra(capitale_iniziale=1000.0):
    """Restituisce la struttura JSON pulita iniziale per staffetta_tracker.json."""
    cap = round(float(capitale_iniziale or 1000.0), 2)
    return {
        "capitale_iniziale": cap,
        "capitale_attuale": cap,
        "trade_attivo": None,
        "storico": [],
        "ultimo_check_data": "",
        "radar_eod": None,
    }


def _normalizza_tracker_palestra(tracker_data):
    """Normalizza e mette in sicurezza la struttura letta da staffetta_tracker.json."""
    base = stato_iniziale_palestra(1000.0)
    if not isinstance(tracker_data, dict):
        return base
    out = dict(base)
    out["capitale_iniziale"] = round(_safe_float(tracker_data.get("capitale_iniziale"), 1000.0) or 1000.0, 2)
    out["capitale_attuale"] = round(_safe_float(tracker_data.get("capitale_attuale"), out["capitale_iniziale"]) or out["capitale_iniziale"], 2)
    tr_att = tracker_data.get("trade_attivo")
    out["trade_attivo"] = dict(tr_att) if isinstance(tr_att, dict) and tr_att.get("ticker") else None
    stor = tracker_data.get("storico")
    out["storico"] = [dict(x) for x in stor if isinstance(x, dict)] if isinstance(stor, list) else []
    out["ultimo_check_data"] = str(tracker_data.get("ultimo_check_data") or "").strip()
    rad = tracker_data.get("radar_eod")
    out["radar_eod"] = dict(rad) if isinstance(rad, dict) else None
    return out


def _calcola_netto_palestra_eur(entry_nat, exit_nat, taglia_eur):
    """Calcola (pnl_pct, lordo_eur, tasse_eur, netto_eur) post tasse 26% e € 2 commissioni TR."""
    en = _safe_float(entry_nat, 0.0) or 0.0
    ex = _safe_float(exit_nat, en) or en
    tg = _safe_float(taglia_eur, 1000.0) or 1000.0
    pnl_pct = (((ex / en) - 1.0) * 100.0) if en > 0 else 0.0
    lordo = tg * (pnl_pct / 100.0)
    tasse = max(0.0, lordo * 0.26)
    netto = lordo - tasse - COMMISSIONI_TR_ROUNDTRIP_EUR
    return round(pnl_pct, 2), round(lordo, 2), round(tasse, 2), round(netto, 2)


def _giorni_trascorsi(data_start_iso, data_end_iso):
    """Calcola i giorni di calendario tra due date YYYY-MM-DD."""
    try:
        d1 = datetime.strptime(str(data_start_iso)[:10], "%Y-%m-%d")
        d2 = datetime.strptime(str(data_end_iso)[:10], "%Y-%m-%d")
        return max(0, (d2 - d1).days)
    except Exception:
        return 0


def calcola_kpi_palestra(tracker_data, ohlc_map=None, eurusd_rate=1.10):
    """
    Calcola tutti i KPI live della Palestra Virtuale € 1.000 (capitale, P&L netto,
    Win Rate %, durata media, stato live dell'eventuale trade aperto).
    """
    st = _normalizza_tracker_palestra(tracker_data)
    cap_init = st["capitale_iniziale"]
    cap_att = st["capitale_attuale"]
    storico = st["storico"]
    tr = dict(st["trade_attivo"]) if isinstance(st["trade_attivo"], dict) else None

    trade_live = None
    pnl_aperto_netto = 0.0
    if tr is not None:
        tk = str(tr.get("ticker") or "").strip().upper()
        en_nat = _safe_float(tr.get("entry_nat"), 0.0) or 0.0
        p_live_nat = _safe_float(tr.get("prezzo_live_nat"), en_nat) or en_nat
        ema10_live = _safe_float(tr.get("ema10_nat"), en_nat) or en_nat
        df_tk = (ohlc_map or {}).get(tk) if isinstance(ohlc_map, dict) else None
        if df_tk is not None and isinstance(df_tk, pd.DataFrame) and not df_tk.empty and "Close" in df_tk.columns:
            c_s = pd.to_numeric(df_tk["Close"], errors="coerce").dropna()
            if not c_s.empty:
                p_live_nat = round(float(c_s.iloc[-1]), 2)
                ema10_live = round(float(c_s.ewm(span=10, adjust=False).mean().iloc[-1]), 2)

        cur = str(tr.get("currency") or "USD").upper()
        conv = float(eurusd_rate) if (cur == "USD" and float(eurusd_rate or 0) > 0) else 1.0
        tg = _safe_float(tr.get("taglia_eur"), cap_att) or cap_att
        pnl_pct, _, _, pnl_net = _calcola_netto_palestra_eur(en_nat, p_live_nat, tg)
        pnl_aperto_netto = pnl_net
        t15_nat = _safe_float(tr.get("target_15_nat"), round(en_nat * 1.15, 2)) or round(en_nat * 1.15, 2)
        dist_t15 = round(((t15_nat / p_live_nat) - 1.0) * 100.0, 1) if p_live_nat > 0 else 0.0
        dist_ema10 = round(((p_live_nat / ema10_live) - 1.0) * 100.0, 1) if ema10_live > 0 else 0.0
        trade_live = {
            **tr,
            "prezzo_live_nat": p_live_nat,
            "prezzo_live_eur": round(p_live_nat / conv, 2),
            "ema10_live_nat": ema10_live,
            "pnl_live_pct": pnl_pct,
            "pnl_live_netto_eur": pnl_net,
            "dist_target15_pct": dist_t15,
            "dist_ema10_pct": dist_ema10,
        }

    valore_totale = round(cap_att + pnl_aperto_netto, 2)
    pnl_tot_eur = round(valore_totale - cap_init, 2)
    pnl_tot_pct = round(((valore_totale / cap_init) - 1.0) * 100.0, 2) if cap_init > 0 else 0.0

    n_chiusi = len(storico)
    n_vinti = sum(1 for x in storico if (_safe_float(x.get("pnl_netto_eur"), 0.0) or 0.0) > 0.0)
    win_rate = round((n_vinti / n_chiusi) * 100.0, 1) if n_chiusi > 0 else 0.0
    giorni_vals = [int(x.get("giorni_durata") or 0) for x in storico if x.get("giorni_durata") is not None]
    durata_media = round(sum(giorni_vals) / len(giorni_vals), 1) if giorni_vals else 0.0

    return {
        "capitale_iniziale": cap_init,
        "capitale_realizzato": cap_att,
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
):
    """
    Aggiorna automaticamente (End-of-Day) la Palestra Virtuale € 1.000:
    1) Se esiste trade_attivo:
       - Se chiusura <= Stop Loss -> chiude in STOP_LOSS (post € 2 TR), aggiorna capitale e libera la pedina.
       - Appena raggiunge +15.0% -> passa a fase TRAILING_EMA10 (alza stop protettivo e lascia correre).
       - In fase TRAILING_EMA10: se chiude sotto EMA 10 (o sotto stop protettivo) -> chiude in TRAILING_EMA10
         (post 26% tasse sulla plusvalenza + € 2 commissioni TR), aggiorna capitale in compound e libera pedina.
    2) Se pedina libera e c'è 1 Campione Prontissimo in staffetta_res:
       - Apre automaticamente 1 nuovo trade virtuale con l'intero capitale_attuale.

    Restituisce: (nuovo_tracker_dict, modificato_bool, eventi_list).
    """
    oggi_iso = str(data_oggi or datetime.now().strftime("%Y-%m-%d"))[:10]
    st = _normalizza_tracker_palestra(tracker_data)
    if (not forza) and st.get("ultimo_check_data") == oggi_iso:
        return st, False, []

    eventi = []
    modificato = False
    tr = st.get("trade_attivo")

    # 1) Gestione trade virtuale aperto
    if isinstance(tr, dict) and tr.get("ticker"):
        tk = str(tr.get("ticker")).strip().upper()
        df_raw = (ohlc_map or {}).get(tk) if isinstance(ohlc_map, dict) else None
        if df_raw is not None and isinstance(df_raw, pd.DataFrame) and not df_raw.empty and "Close" in df_raw.columns:
            df_c = df_raw.dropna(subset=["Close"]).copy()
            if not df_c.empty:
                c_s = pd.to_numeric(df_c["Close"], errors="coerce").dropna()
                h_s = pd.to_numeric(df_c["High"], errors="coerce").dropna() if "High" in df_c.columns else c_s
                close_now = round(float(c_s.iloc[-1]), 2)
                high_now = round(float(h_s.iloc[-1]), 2) if not h_s.empty else close_now
                ema10_now = round(float(c_s.ewm(span=10, adjust=False).mean().iloc[-1]), 2)

                en_nat = _safe_float(tr.get("entry_nat"), close_now) or close_now
                stop_nat = _safe_float(tr.get("stop_nat"), round(en_nat * 0.94, 2)) or round(en_nat * 0.94, 2)
                t15_nat = _safe_float(tr.get("target_15_nat"), round(en_nat * 1.15, 2)) or round(en_nat * 1.15, 2)
                fase = str(tr.get("fase") or "ATTIVO").upper()
                cur = str(tr.get("currency") or "USD").upper()
                conv = float(eurusd_rate) if (cur == "USD" and float(eurusd_rate or 0) > 0) else 1.0
                tg_eur = _safe_float(tr.get("taglia_eur"), st["capitale_attuale"]) or st["capitale_attuale"]

                tr["prezzo_live_nat"] = close_now
                tr["prezzo_live_eur"] = round(close_now / conv, 2)
                tr["ema10_nat"] = ema10_now
                tr["max_price_nat"] = round(max(_safe_float(tr.get("max_price_nat"), en_nat) or en_nat, high_now, close_now), 2)
                pnl_pct_now, lordo_now, tasse_now, netto_now = _calcola_netto_palestra_eur(en_nat, close_now, tg_eur)
                tr["pnl_live_pct"] = pnl_pct_now
                tr["ultimo_agg"] = oggi_iso
                modificato = True

                esito_chiusura = None
                motivo_chiusura = ""

                # Controllo passaggio a fase TRAILING_EMA10 appena tocca +15.0%
                appena_attivato_trailing = False
                if fase == "ATTIVO" and max(close_now, high_now) >= t15_nat:
                    fase = "TRAILING_EMA10"
                    tr["fase"] = fase
                    tr["data_attivazione_trailing"] = oggi_iso
                    # Protegge il guadagno alzando lo stop almeno a +8% (o EMA 10 se già sopra)
                    stop_prot = round(max(stop_nat, en_nat * 1.08), 2)
                    tr["stop_nat"] = stop_prot
                    tr["stop_eur"] = round(stop_prot / conv, 2)
                    stop_nat = stop_prot
                    appena_attivato_trailing = True
                    eventi.append({
                        "tipo": "ATTIVAZIONE_TRAILING_EMA10",
                        "ticker": tk,
                        "data": oggi_iso,
                        "prezzo_nat": close_now,
                        "ema10_nat": ema10_now,
                        "stop_prot_nat": stop_prot,
                        "pnl_pct": pnl_pct_now,
                        "pnl_netto_eur": netto_now,
                        "currency": cur,
                    })

                # Regola chiusura in fase ATTIVO (Stop Loss)
                if fase == "ATTIVO" and close_now <= stop_nat:
                    esito_chiusura = "STOP_LOSS"
                    motivo_chiusura = f"Chiusura sotto Stop Loss ({close_now:.2f} <= {stop_nat:.2f})"
                # Regola chiusura in fase TRAILING_EMA10 (prima chiusura sotto EMA 10 o sotto stop protettivo)
                elif fase == "TRAILING_EMA10" and (not appena_attivato_trailing):
                    if close_now < ema10_now:
                        esito_chiusura = "TRAILING_EMA10"
                        motivo_chiusura = f"Chiusura sotto EMA 10 ({close_now:.2f} < {ema10_now:.2f}) dopo +15%"
                    elif close_now <= stop_nat:
                        esito_chiusura = "TRAILING_EMA10"
                        motivo_chiusura = f"Chiusura su Stop Protettivo ({close_now:.2f} <= {stop_nat:.2f})"

                if esito_chiusura:
                    nuovo_cap = round(max(0.0, st["capitale_attuale"] + netto_now), 2)
                    giorni_d = _giorni_trascorsi(tr.get("data_ingresso"), oggi_iso)
                    chiuso_rec = {
                        "ticker": tk,
                        "segnale": tr.get("segnale", ""),
                        "elite_tn": bool(tr.get("elite_tn")),
                        "data_ingresso": tr.get("data_ingresso", oggi_iso),
                        "data_uscita": oggi_iso,
                        "giorni_durata": giorni_d,
                        "currency": cur,
                        "entry_nat": en_nat,
                        "exit_nat": close_now,
                        "max_price_nat": tr.get("max_price_nat", close_now),
                        "taglia_eur": tg_eur,
                        "pnl_pct": pnl_pct_now,
                        "pnl_lordo_eur": lordo_now,
                        "tasse_eur": tasse_now,
                        "commissioni_eur": COMMISSIONI_TR_ROUNDTRIP_EUR,
                        "pnl_netto_eur": netto_now,
                        "capitale_dopo": nuovo_cap,
                        "esito": esito_chiusura,
                        "motivo_uscita": motivo_chiusura,
                    }
                    st["storico"].insert(0, chiuso_rec)
                    st["capitale_attuale"] = nuovo_cap
                    st["trade_attivo"] = None
                    tr = None
                    eventi.append({
                        "tipo": "CHIUSURA_STOP" if esito_chiusura == "STOP_LOSS" else "CHIUSURA_TRAILING_EMA10",
                        **chiuso_rec,
                    })

    # 2) Apertura automatica se la pedina è libera e c'è 1 Campione Prontissimo in mercato favorevole
    if st.get("trade_attivo") is None and isinstance(staffetta_res, dict):
        camp = staffetta_res.get("campione")
        st_box = str(staffetta_res.get("stato_box") or "")
        if st_box == "SEGNALE_ATTIVO" and isinstance(camp, dict) and camp.get("ticker") and st["capitale_attuale"] >= 100.0:
            tk_new = str(camp["ticker"]).strip().upper()
            # Evita riapertura nello stesso giorno di chiusura sullo stesso ticker
            appena_chiuso_oggi = any(
                x.get("ticker") == tk_new and x.get("data_uscita") == oggi_iso
                for x in (st.get("storico") or [])
            )
            if not appena_chiuso_oggi:
                nuovo_tr = {
                    "ticker": tk_new,
                    "data_ingresso": oggi_iso,
                    "ultimo_agg": oggi_iso,
                    "segnale": str(camp.get("segnale_principale") or "Super Segnale"),
                    "staffetta_score": int(camp.get("staffetta_score") or 0),
                    "s_score": int(camp.get("s_score") or 0),
                    "elite_tn": bool(camp.get("elite_tn")),
                    "currency": str(camp.get("currency") or "USD").upper(),
                    "taglia_eur": st["capitale_attuale"],
                    "entry_nat": float(camp["prezzo_nat"]),
                    "entry_eur": float(camp["prezzo_eur"]),
                    "prezzo_live_nat": float(camp["prezzo_nat"]),
                    "prezzo_live_eur": float(camp["prezzo_eur"]),
                    "stop_nat": float(camp["stop_nat"]),
                    "stop_eur": float(camp["stop_eur"]),
                    "stop_pct": float(camp["stop_pct"]),
                    "target_15_nat": float(camp["target_nat"]),
                    "target_15_eur": float(camp["target_eur"]),
                    "ema10_nat": float(camp["ema10_nat"]),
                    "max_price_nat": float(camp["prezzo_nat"]),
                    "rr": float(camp.get("rr") or 2.2),
                    "rs_20g_pct": float(camp.get("rs_20g_pct") or 0.0),
                    "dettaglio": str(camp.get("dettaglio") or ""),
                    "fase": "ATTIVO",
                    "pnl_live_pct": 0.0,
                }
                st["trade_attivo"] = nuovo_tr
                modificato = True
                eventi.append({
                    "tipo": "APERTURA",
                    **nuovo_tr,
                })

    if st.get("ultimo_check_data") != oggi_iso:
        st["ultimo_check_data"] = oggi_iso
        modificato = True

    return st, modificato, eventi
