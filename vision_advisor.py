# -*- coding: utf-8 -*-
"""
Modulo satellite AI Vision per MATRIX PRO (vision_advisor.py).

Scopo:
- Genera in memoria grafici Daily a 6 mesi (126 sedute) con candele,
  EMA 10, SMA 50, SMA 200, volumi + media 20g e livelli Matrix
  (Entry T1, Target +15%, T2).
- Invia l'immagine PNG + le metriche numeriche esatte all'API REST
  Google Gemini (gemini-2.5-flash) per ottenere un verdetto JSON
  strutturato, rigoroso e selettivo (voto 1-10 + semaforo).
- Gestisce la cache giornaliera su vision_cache.json in modo sicuro.

Zero modifiche ai motori matematici esistenti (scanner.py, staffetta_tom_nash.py).
"""

import base64
import io
import json
import os
import time
import tomllib
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import requests
import yfinance as yf
from PIL import Image, ImageDraw, ImageFont

# Percorso predefinito della cache giornaliera
BASE_DIR = Path(__file__).resolve().parent
DEFAULT_CACHE_PATH = BASE_DIR / "vision_cache.json"

# Endpoint REST ufficiale Google Gemini (catena veloce anti-503 / anti-timeout)
GEMINI_MODEL_PRIMARY = "gemini-3.5-flash-lite"
GEMINI_MODEL_FALLBACK = "gemini-3.5-flash"
GEMINI_MODELS_CONFIG = [
    (GEMINI_MODEL_PRIMARY, {"thinkingLevel": "MINIMAL"}, 20),
    ("gemini-3.5-flash", {"thinkingLevel": "LOW"}, 25),
    ("gemini-3.6-flash", {"thinkingLevel": "LOW"}, 25),
]
GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/models"

# Palette scura ad alto contrasto per la leggibilità AI Vision
COL_BG = "#0f172a"
COL_PANEL = "#111c33"
COL_GRID = "#1e293b"
COL_TEXT = "#e2e8f0"
COL_MUTED = "#94a3b8"
COL_UP = "#22c55e"
COL_DOWN = "#ef4444"
COL_EMA10 = "#38bdf8"
COL_SMA50 = "#f59e0b"
COL_SMA200 = "#c084fc"
COL_ENTRY = "#facc15"
COL_TARGET = "#4ade80"
COL_T2 = "#60a5fa"
COL_VOL_MA = "#f8fafc"
COL_BOX = "#94a3b8"

# Schema JSON rigoroso per impedire risposte verbose o malformate
VISION_RESPONSE_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "voto": {
            "type": "INTEGER",
            "description": "Voto tecnico severo da 1 a 10 (8-10 VERDE, 5-7 ARANCIONE, 1-4 ROSSO).",
        },
        "semaforo": {
            "type": "STRING",
            "enum": ["VERDE", "ARANCIONE", "ROSSO"],
        },
        "pattern": {
            "type": "STRING",
            "description": "Nome sintetico del pattern o struttura grafica (max 6 parole).",
        },
        "ostacoli_target": {
            "type": "STRING",
            "description": "Ostacoli tra Entry e Target +15% (medie, resistenze, gap) o 'Strada libera'.",
        },
        "sintesi": {
            "type": "STRING",
            "description": "Spiegazione operativa telegrafica in 1 sola riga (max 140 caratteri).",
        },
    },
    "required": ["voto", "semaforo", "pattern", "ostacoli_target", "sintesi"],
}


def _now_italia_str() -> str:
    """Restituisce data/ora corrente nel fuso italiano."""
    try:
        tz = ZoneInfo("Europe/Rome")
        return datetime.now(tz).strftime("%Y-%m-%d %H:%M")
    except Exception:
        return datetime.now().strftime("%Y-%m-%d %H:%M")


def get_gemini_api_key() -> Optional[str]:
    """
    Recupera GEMINI_API_KEY in modo sicuro senza mai stamparla nei log.
    Ordine di ricerca:
    1. Variabile d'ambiente GEMINI_API_KEY (es. GitHub Actions).
    2. Streamlit st.secrets (es. Streamlit Cloud).
    3. File locale .streamlit/secrets.toml.
    """
    env_key = os.environ.get("GEMINI_API_KEY")
    if env_key and str(env_key).strip():
        return str(env_key).strip()

    try:
        import streamlit as st

        if "GEMINI_API_KEY" in st.secrets:
            sec_key = st.secrets.get("GEMINI_API_KEY")
            if sec_key and str(sec_key).strip():
                return str(sec_key).strip()
    except Exception:
        pass

    secrets_file = BASE_DIR / ".streamlit" / "secrets.toml"
    if secrets_file.exists():
        try:
            with open(secrets_file, "rb") as f:
                dati = tomllib.load(f)
            val = dati.get("GEMINI_API_KEY")
            if val and str(val).strip():
                return str(val).strip()
        except Exception:
            pass

    return None


def _carica_font(dimensione: int, grassetto: bool = False):
    """Carica un font leggibile cross-platform (Windows / Linux)."""
    candidati = []
    if grassetto:
        candidati.extend([
            r"C:\Windows\Fonts\arialbd.ttf",
            r"C:\Windows\Fonts\segoeuib.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        ])
    else:
        candidati.extend([
            r"C:\Windows\Fonts\arial.ttf",
            r"C:\Windows\Fonts\segoeui.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        ])
    for percorso in candidati:
        if os.path.exists(percorso):
            try:
                return ImageFont.truetype(percorso, dimensione)
            except Exception:
                pass
    return ImageFont.load_default()


def _normalizza_df(df: pd.DataFrame) -> pd.DataFrame:
    """Rimuove MultiIndex di yfinance e normalizza le colonne OHLCV."""
    if df is None or df.empty:
        return pd.DataFrame()
    out = df.copy()
    if isinstance(out.columns, pd.MultiIndex):
        out.columns = [c[0] for c in out.columns]
    colonne = ["Open", "High", "Low", "Close", "Volume"]
    for c in colonne:
        if c not in out.columns:
            return pd.DataFrame()
    out = out[colonne].dropna(subset=["Open", "High", "Low", "Close"])
    out.index = pd.to_datetime(out.index).tz_localize(None)
    return out


def _calcola_rsi(close: pd.Series, periodo: int = 14) -> pd.Series:
    """Calcola RSI 14 con media mobile esponenziale di Wilder."""
    delta = close.diff()
    gain = delta.clip(lower=0.0)
    loss = -delta.clip(upper=0.0)
    avg_gain = gain.ewm(alpha=1.0 / periodo, min_periods=periodo, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1.0 / periodo, min_periods=periodo, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0.0, np.nan)
    return 100.0 - (100.0 / (1.0 + rs))


def _disegna_linea_tratteggiata(draw: ImageDraw.ImageDraw, x1: int, y1: int, x2: int, y2: int, colore: str, dash: int = 9, gap: int = 6, spessore: int = 2):
    """Disegna una linea orizzontale tratteggiata sul canvas PIL."""
    x = x1
    while x < x2:
        x_end = min(x + dash, x2)
        draw.line([(x, y1), (x_end, y2)], fill=colore, width=spessore)
        x += dash + gap


def calcola_metriche_vision(
    df_ohlcv: pd.DataFrame,
    entry: Optional[float] = None,
    target_15: Optional[float] = None,
    t2: Optional[float] = None,
    dna: Optional[float] = None,
) -> dict:
    """Calcola indicatori tecnici esatti da passare in testo a Gemini Vision."""
    df = _normalizza_df(df_ohlcv)
    if df.empty or len(df) < 30:
        raise ValueError(f"Dati OHLCV insufficienti ({len(df)} barre).")

    df["EMA10"] = df["Close"].ewm(span=10, adjust=False).mean()
    df["SMA50"] = df["Close"].rolling(50).mean()
    df["SMA200"] = df["Close"].rolling(200).mean()
    df["RSI14"] = _calcola_rsi(df["Close"], 14)
    df["VOL_MA20"] = df["Volume"].rolling(20).mean()

    last = df.iloc[-1]
    prev = df.iloc[-2]
    open_val = float(last["Open"])
    close = float(last["Close"])
    high = float(last["High"])
    low = float(last["Low"])
    var_1g_pct = (close / float(prev["Close"]) - 1.0) * 100.0
    rng = max(high - low, 1e-9)
    clv_pct = ((close - low) / rng) * 100.0
    upper_wick_pct = ((high - max(open_val, close)) / rng) * 100.0
    lower_wick_pct = ((min(open_val, close) - low) / rng) * 100.0

    # Calcolo Box 30 sedute escludendo la barra corrente (anti look-ahead)
    df_box = df.iloc[-31:-1] if len(df) >= 31 else df.iloc[:-1]
    if df_box is not None and not df_box.empty:
        box_30g_high = float(df_box["High"].max())
        box_30g_low = float(df_box["Low"].min())
    else:
        box_30g_high = np.nan
        box_30g_low = np.nan

    if pd.notna(box_30g_high) and box_30g_high > 0:
        dist_box_high_pct = round((close / box_30g_high - 1.0) * 100.0, 2)
        if close > box_30g_high:
            breakout_box_30g = "ROTTURA_CONFERMATA"
        elif high > box_30g_high and close <= box_30g_high:
            breakout_box_30g = "FALSO_BREAKOUT_INTRADAY"
        else:
            breakout_box_30g = "DENTRO_BOX"
    else:
        dist_box_high_pct = None
        breakout_box_30g = None

    ema10 = float(last["EMA10"])
    sma50 = float(last["SMA50"]) if pd.notna(last["SMA50"]) else np.nan
    sma50_10g = float(df["SMA50"].iloc[-11]) if len(df) >= 11 and pd.notna(df["SMA50"].iloc[-11]) else np.nan
    sma200 = float(last["SMA200"]) if pd.notna(last["SMA200"]) else np.nan
    rsi14 = float(last["RSI14"]) if pd.notna(last["RSI14"]) else np.nan
    vol_ma20 = float(last["VOL_MA20"]) if pd.notna(last["VOL_MA20"]) and float(last["VOL_MA20"]) > 0 else np.nan
    rvol = float(last["Volume"]) / vol_ma20 if pd.notna(vol_ma20) else np.nan

    high_60g = float(df["High"].tail(60).max())
    sconto_60g_pct = (close / high_60g - 1.0) * 100.0

    entry_val = float(entry) if entry is not None else round(close, 2)
    target_val = float(target_15) if target_15 is not None else round(entry_val * 1.15, 2)
    if t2 is not None:
        t2_val = float(t2)
    else:
        dna_ref = float(dna) if dna is not None else 10.0
        t2_val = round(entry_val * (1.0 - max(dna_ref, 6.0) / 100.0), 2)

    ostacoli = []
    if pd.notna(sma50) and entry_val < sma50 <= target_val:
        dist = (sma50 / entry_val - 1.0) * 100.0
        ostacoli.append(f"SMA50 a ${sma50:.2f} (+{dist:.1f}%)")
    if pd.notna(sma200) and entry_val < sma200 <= target_val:
        dist = (sma200 / entry_val - 1.0) * 100.0
        ostacoli.append(f"SMA200 a ${sma200:.2f} (+{dist:.1f}%)")

    pendenza_sma50_10g = (
        ((sma50 / sma50_10g) - 1.0) * 100.0
        if pd.notna(sma50) and pd.notna(sma50_10g) and sma50_10g > 0
        else None
    )

    return {
        "ultima_data_candela": df.index[-1].strftime("%Y-%m-%d"),
        "close": round(close, 2),
        "var_1g_pct": round(var_1g_pct, 2),
        "clv_pct": round(clv_pct, 1),
        "ema10": round(ema10, 2),
        "dist_ema10_pct": round((close / ema10 - 1.0) * 100.0, 2),
        "sma50": round(sma50, 2) if pd.notna(sma50) else None,
        "dist_sma50_pct": round((close / sma50 - 1.0) * 100.0, 2) if pd.notna(sma50) else None,
        "pendenza_sma50_10g_pct": round(pendenza_sma50_10g, 2) if pendenza_sma50_10g is not None else None,
        "sma200": round(sma200, 2) if pd.notna(sma200) else None,
        "dist_sma200_pct": round((close / sma200 - 1.0) * 100.0, 2) if pd.notna(sma200) else None,
        "rsi14": round(rsi14, 1) if pd.notna(rsi14) else None,
        "rvol": round(rvol, 2) if pd.notna(rvol) else None,
        "sconto_60g_pct": round(sconto_60g_pct, 1),
        "dna": round(float(dna), 1) if dna is not None else None,
        "entry": round(entry_val, 2),
        "target_15": round(target_val, 2),
        "t2": round(t2_val, 2),
        "box_30g_high": round(box_30g_high, 2) if pd.notna(box_30g_high) else None,
        "box_30g_low": round(box_30g_low, 2) if pd.notna(box_30g_low) else None,
        "dist_box_high_pct": dist_box_high_pct,
        "breakout_box_30g": breakout_box_30g,
        "upper_wick_pct": round(upper_wick_pct, 1),
        "lower_wick_pct": round(lower_wick_pct, 1),
        "ostacoli_medie_prima_target": ostacoli,
    }


def genera_grafico_vision_png(df_ohlcv: pd.DataFrame, meta: dict) -> bytes:
    """Genera in memoria un PNG 1200x740 Daily a 6 mesi (ultime 126 sedute)."""
    df = _normalizza_df(df_ohlcv)
    df["EMA10"] = df["Close"].ewm(span=10, adjust=False).mean()
    df["SMA50"] = df["Close"].rolling(50).mean()
    df["SMA200"] = df["Close"].rolling(200).mean()
    df["VOL_MA20"] = df["Volume"].rolling(20).mean()
    df_6m = df.tail(126).copy()

    W, H = 1200, 740
    img = Image.new("RGB", (W, H), COL_BG)
    draw = ImageDraw.Draw(img)

    font_titolo = _carica_font(20, grassetto=True)
    font_sub = _carica_font(13, grassetto=False)
    font_axis = _carica_font(11, grassetto=False)
    font_tag = _carica_font(11, grassetto=True)

    left = 22
    right = 1090
    plot_w = right - left
    price_top = 82
    price_bottom = 532
    price_h = price_bottom - price_top
    vol_top = 560
    vol_bottom = 698
    vol_h = vol_bottom - vol_top

    draw.rectangle([left, price_top, right, price_bottom], fill=COL_PANEL, outline=COL_GRID, width=1)
    draw.rectangle([left, vol_top, right, vol_bottom], fill=COL_PANEL, outline=COL_GRID, width=1)

    tk = meta.get("ticker", "TITOLO")
    gruppo = meta.get("gruppo", "PALESTRA")
    draw.text((left, 16), f"{tk}  •  Daily 6 Mesi ({len(df_6m)} sedute)  [{gruppo}]", fill=COL_TEXT, font=font_titolo)

    dna_txt = f"DNA: {meta['dna']:.1f}%" if meta.get("dna") is not None else "DNA: N/D"
    rsi_txt = f"RSI: {meta['rsi14']:.1f}" if meta.get("rsi14") is not None else "RSI: N/D"
    rvol_txt = f"RVOL: {meta['rvol']:.2f}x" if meta.get("rvol") is not None else "RVOL: N/D"
    clv_txt = f"  |  CLV: {meta['clv_pct']:.0f}%" if meta.get("clv_pct") is not None else ""
    sub_txt = (
        f"Data: {meta['ultima_data_candela']}  |  Close: ${meta['close']:.2f} ({meta['var_1g_pct']:+.2f}%)  |  "
        f"{dna_txt}  |  {rsi_txt}  |  {rvol_txt}{clv_txt}  |  Sconto 60g: {meta['sconto_60g_pct']:.1f}%"
    )
    draw.text((left, 46), sub_txt, fill=COL_MUTED, font=font_sub)

    legenda = [
        ("EMA10", COL_EMA10),
        ("SMA50", COL_SMA50),
        ("SMA200", COL_SMA200),
        ("Entry", COL_ENTRY),
        ("TGT +15%", COL_TARGET),
        ("T2", COL_T2),
    ]
    lx = 690
    for nome, col in legenda:
        draw.rectangle([lx, 24, lx + 11, 32], fill=col)
        draw.text((lx + 15, 20), nome, fill=COL_TEXT, font=font_axis)
        lx += 70 if len(nome) <= 6 else 84

    vals_min = [float(df_6m["Low"].min()), float(meta["t2"]), float(meta["entry"])]
    vals_max = [float(df_6m["High"].max()), float(meta["target_15"]), float(meta["entry"])]
    for col_ma in ["EMA10", "SMA50", "SMA200"]:
        s = df_6m[col_ma].dropna()
        if not s.empty:
            vals_min.append(float(s.min()))
            vals_max.append(float(s.max()))
    p_min, p_max = min(vals_min), max(vals_max)
    margine = max((p_max - p_min) * 0.06, 0.5)
    y_min, y_max = p_min - margine, p_max + margine

    def py(prezzo: float) -> int:
        return int(round(price_bottom - ((prezzo - y_min) / (y_max - y_min)) * price_h))

    for i in range(7):
        val = y_min + (y_max - y_min) * (i / 6.0)
        yy = py(val)
        draw.line([(left, yy), (right, yy)], fill=COL_GRID, width=1)
        draw.text((right + 6, yy - 6), f"${val:.2f}", fill=COL_MUTED, font=font_axis)

    n = len(df_6m)
    step_x = plot_w / max(n, 1)
    cw = max(int(step_x * 0.62), 3)

    def px(idx: int) -> int:
        return int(round(left + (idx + 0.5) * step_x))

    mesi_visti = set()
    for i, dt in enumerate(df_6m.index):
        chiave = (dt.year, dt.month)
        if chiave not in mesi_visti:
            mesi_visti.add(chiave)
            xx = px(i)
            draw.line([(xx, price_top), (xx, price_bottom)], fill=COL_GRID, width=1)
            draw.line([(xx, vol_top), (xx, vol_bottom)], fill=COL_GRID, width=1)
            draw.text((xx - 16, vol_bottom + 7), dt.strftime("%b %y"), fill=COL_MUTED, font=font_axis)

    for i in range(n):
        row = df_6m.iloc[i]
        o, h, l, c = float(row["Open"]), float(row["High"]), float(row["Low"]), float(row["Close"])
        col = COL_UP if c >= o else COL_DOWN
        xx = px(i)
        draw.line([(xx, py(h)), (xx, py(l))], fill=col, width=1)
        y_o, y_c = py(o), py(c)
        top_b, bot_b = min(y_o, y_c), max(y_o, y_c)
        if bot_b == top_b:
            bot_b = top_b + 1
        draw.rectangle([xx - cw // 2, top_b, xx + cw // 2, bot_b], fill=col, outline=col)

    for col_ma, colore in [("EMA10", COL_EMA10), ("SMA50", COL_SMA50), ("SMA200", COL_SMA200)]:
        punti = [(px(i), py(float(df_6m[col_ma].iloc[i]))) for i in range(n) if pd.notna(df_6m[col_ma].iloc[i])]
        if len(punti) >= 2:
            draw.line(punti, fill=colore, width=2)

    for etichetta, valore, col in [
        ("TGT", meta["target_15"], COL_TARGET),
        ("ENTRY", meta["entry"], COL_ENTRY),
        ("T2", meta["t2"], COL_T2),
    ]:
        yy = py(float(valore))
        if price_top <= yy <= price_bottom:
            _disegna_linea_tratteggiata(draw, left, yy, right, yy, col, dash=9, gap=6, spessore=2)
            draw.rectangle([right + 3, yy - 8, W - 3, yy + 8], fill=col)
            draw.text((right + 6, yy - 6), f"{etichetta} ${valore:.2f}", fill="#0f172a", font=font_tag)

    # Box 30 sedute: linee tratteggiate sottili con etichetta a sinistra (evita sovrapposizioni coi tag destri)
    x_box_start = px(max(n - 31, 0))
    for etichetta_box, chiave_box, offset_y in [
        ("BOX H", "box_30g_high", -13),
        ("BOX L", "box_30g_low", 3),
    ]:
        val_box = meta.get(chiave_box)
        if val_box is not None:
            yy_box = py(float(val_box))
            if price_top <= yy_box <= price_bottom:
                _disegna_linea_tratteggiata(draw, x_box_start, yy_box, right, yy_box, COL_BOX, dash=4, gap=5, spessore=1)
                draw.text((x_box_start + 4, yy_box + offset_y), f"{etichetta_box} ${float(val_box):.2f}", fill=COL_BOX, font=font_axis)

    v_max = max(float(df_6m["Volume"].max()), 1.0)
    v_ma_s = df_6m["VOL_MA20"].dropna()
    v_scale = max(v_max, float(v_ma_s.max()) if not v_ma_s.empty else 0.0) * 1.12

    def vy(vol: float) -> int:
        return int(round(vol_bottom - (vol / v_scale) * vol_h))

    draw.text((left + 6, vol_top + 4), "Volumi Daily + Media 20g", fill=COL_MUTED, font=font_axis)
    for i in range(n):
        row = df_6m.iloc[i]
        o, c, v = float(row["Open"]), float(row["Close"]), float(row["Volume"])
        col = COL_UP if c >= o else COL_DOWN
        xx = px(i)
        draw.rectangle([xx - cw // 2, vy(v), xx + cw // 2, vol_bottom], fill=col)

    punti_vma = [(px(i), vy(float(df_6m["VOL_MA20"].iloc[i]))) for i in range(n) if pd.notna(df_6m["VOL_MA20"].iloc[i])]
    if len(punti_vma) >= 2:
        draw.line(punti_vma, fill=COL_VOL_MA, width=2)

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _scarica_news_recenti_yf(ticker: str, max_news: int = 5, max_giorni: int = 14) -> List[str]:
    """
    Recupera gratuitamente fino a 5 titoli news recenti (ultimi 14gg) da Yahoo Finance.
    100% fail-safe: in caso di errore o assenza dati ritorna [].
    """
    try:
        raw_news = yf.Ticker(ticker).news or []
        if not isinstance(raw_news, list) or not raw_news:
            return []
        oggi = datetime.now().date()
        risultato: List[str] = []
        for item in raw_news:
            if not isinstance(item, dict):
                continue
            content = item.get("content") if isinstance(item.get("content"), dict) else {}
            titolo = str(content.get("title") or item.get("title") or "").strip()
            if not titolo:
                continue
            data_str = ""
            raw_pub = content.get("pubDate") or item.get("providerPublishTime")
            if raw_pub is not None:
                try:
                    if isinstance(raw_pub, (int, float)):
                        dt_pub = datetime.fromtimestamp(float(raw_pub)).date()
                    else:
                        dt_pub = datetime.fromisoformat(str(raw_pub).replace("Z", "+00:00")).date()
                    if (oggi - dt_pub).days > max_giorni:
                        continue
                    data_str = dt_pub.strftime("%Y-%m-%d")
                except Exception:
                    data_str = ""
            tit_clip = titolo[:95]
            risultato.append(f"[{data_str}] {tit_clip}" if data_str else tit_clip)
            if len(risultato) >= max_news:
                break
        return risultato
    except Exception:
        return []


def _costruisci_prompt_vision(meta: dict) -> str:
    """Costruisce il prompt tecnico severo e selettivo per Gemini Vision."""
    dati_testo = json.dumps(
        {
            "ticker": meta.get("ticker"),
            "gruppo": meta.get("gruppo"),
            "ultima_data": meta.get("ultima_data_candela"),
            "close": meta.get("close"),
            "var_1g_pct": meta.get("var_1g_pct"),
            "clv_pct": meta.get("clv_pct"),
            "dist_ema10_pct": meta.get("dist_ema10_pct"),
            "sma50": meta.get("sma50"),
            "dist_sma50_pct": meta.get("dist_sma50_pct"),
            "pendenza_sma50_10g_pct": meta.get("pendenza_sma50_10g_pct"),
            "sma200": meta.get("sma200"),
            "dist_sma200_pct": meta.get("dist_sma200_pct"),
            "rsi14": meta.get("rsi14"),
            "rvol": meta.get("rvol"),
            "sconto_60g_pct": meta.get("sconto_60g_pct"),
            "entry": meta.get("entry"),
            "target_15": meta.get("target_15"),
            "t2": meta.get("t2"),
            "box_30g_high": meta.get("box_30g_high"),
            "box_30g_low": meta.get("box_30g_low"),
            "dist_box_high_pct": meta.get("dist_box_high_pct"),
            "breakout_box_30g": meta.get("breakout_box_30g"),
            "upper_wick_pct": meta.get("upper_wick_pct"),
            "lower_wick_pct": meta.get("lower_wick_pct"),
            "ostacoli_medie_prima_target": meta.get("ostacoli_medie_prima_target"),
            "news_recenti": meta.get("news_recenti") or [],
        },
        ensure_ascii=False,
    )
    is_cavalli = "CAVALL" in str(meta.get("gruppo") or "").upper()
    if is_cavalli:
        return (
            "Sei un analista tecnico istituzionale severo e selettivo che affianca la strategia "
            "breakout ad alto momentum 'MATRIX Cavalli Pazzi V5 Super-Spark' (lettura di fine seduta USA ore 21:37 IT).\n"
            "Esamina il grafico Daily a 6 mesi allegato insieme ai numeri ESATTI qui sotto "
            "(usa questi numeri, NON indovinare valori dai pixel):\n"
            f"{dati_testo}\n\n"
            "Checklist obbligatoria (priorità assoluta al controllo fine seduta):\n"
            "1. Candela debole / Liquidity Grab (PRIORITARIO): se upper_wick_pct >= 40 oppure clv_pct < 50, DECLASSA il semaforo "
            "a ROSSO (1-4) o ARANCIONE (5-6) segnalando esplicitamente in 'sintesi': 'Falso breakout / shadow di rifiuto'. "
            "Se breakout_box_30g == 'FALSO_BREAKOUT_INTRADAY' ma la candela chiude comunque forte (clv_pct >= 50 e upper_wick_pct < 40), "
            "NON declassare per questo solo motivo: segnalalo come cautela in 'sintesi'.\n"
            "2. Conferma Breakout: promuovi a VERDE (8-10) solo se il prezzo rompe o spinge con forza sopra il tetto "
            "del Box 30g (box_30g_high) con chiusura sui massimi (clv_pct >= 65), volumi veri (rvol >= 1.1x) e strada libera verso il target.\n"
            "3. Struttura 6 mesi e ostacoli: valuta massimi crescenti, compressione prima del breakout e ostacoli "
            "(SMA 50/200, tetto Box 30g, gap ribassisti) tra Entry e Target.\n"
            "4. News recenti (ultimi 14gg): se compaiono eventi gravi (offering/diluizione azioni, taglio guidance, "
            "indagini legali/SEC, downgrade pesanti), abbassa il semaforo a ROSSO (1-4) o ARANCIONE (5-6) segnalandolo in sintesi.\n\n"
            "Scala voti SEVERA (evita voti buonisti uguali per tutti):\n"
            "- 8-10 (VERDE): breakout pulito sopra il Box 30g con clv_pct >= 65 e rvol >= 1.1x, strada libera verso il target.\n"
            "- 5-7 (ARANCIONE): spinta interessante ma ancora dentro il Box, volumi bassi o shadow di rifiuto.\n"
            "- 1-4 (ROSSO): falso breakout (Liquidity Grab), lunga ombra superiore alle 21:37 o trend compromesso.\n"
            "Rispondi esclusivamente in italiano rispettando lo schema JSON richiesto."
        )
    return (
        "Sei un analista tecnico istituzionale severo e selettivo che affianca la strategia "
        "di rimbalzo su azioni di qualità 'MATRIX Palestra A5 DNA'.\n"
        "Esamina il grafico Daily a 6 mesi allegato insieme ai numeri ESATTI qui sotto "
        "(usa questi numeri, NON indovinare valori dai pixel):\n"
        f"{dati_testo}\n\n"
        "Checklist obbligatoria:\n"
        "1. Struttura 6 mesi: trend sano / doppio minimo / base pulita vs downtrend o massimi decrescenti.\n"
        "2. Ultime 3-5 candele: corpi pieni verdi / minimi crescenti vs shadow di rifiuto o candele rosse pesanti.\n"
        "3. Volumi: espansione su candele verdi o asciugatura sui ribassi vs scarico (considera RVOL basso se < 0.8x).\n"
        "4. Ostacoli tra Entry e Target +15%: SMA 50/200 discendenti, resistenze statiche o gap ribassisti.\n"
        "5. News recenti (ultimi 14gg): se nei titoli compaiono eventi gravi (offering/diluizione azioni, taglio guidance, "
        "indagini legali/SEC, downgrade pesanti), abbassa il semaforo a ROSSO (1-4) o ARANCIONE (5-6) segnalandolo in sintesi; "
        "se non ci sono news critiche, valuta normalmente grafico e numeri.\n"
        "6. Figure classiche di inversione/continuazione (Tazza con Manico / Cup & Handle, Testa-Spalle Rovesciato, Doppio Minimo a U): "
        "se riconosci una di queste figure, nominala esplicitamente in 'pattern' e distingui sempre: "
        "(a) se il prezzo è ancora sotto il bordo/resistenza -> voto ARANCIONE (6-7) indicando in 'sintesi' il livello esatto di breakout 'BUY pivot sopra $X'; "
        "(b) se il prezzo ha rotto in chiusura il bordo con volumi (RVOL >= 1.2x) e strada libera -> voto VERDE (8-9) segnalando 'Breakout confermato'.\n\n"
        "Scala voti SEVERA (evita voti buonisti uguali per tutti):\n"
        "- 8-10 (VERDE): base molto pulita, candela di conferma forte con RVOL >= 0.9x, strada libera verso +15%.\n"
        "- 5-7 (ARANCIONE): rimbalzo valido o base in formazione ma con medie/resistenze vicine o volumi bassi.\n"
        "- 1-4 (ROSSO): struttura debole, ancora sotto EMA 10 senza spinta o muro immediato prima del target.\n"
        "Rispondi esclusivamente in italiano rispettando lo schema JSON richiesto."
    )


def analizza_titolo_vision(
    ticker: str,
    df_ohlcv: Optional[pd.DataFrame] = None,
    entry: Optional[float] = None,
    target_15: Optional[float] = None,
    t2: Optional[float] = None,
    dna: Optional[float] = None,
    gruppo: str = "PALESTRA",
    modalita: str = "EOD",
    timeout: int = 25,
) -> dict:
    """
    Esegue l'analisi Vision completa per un singolo ticker.
    Non solleva mai eccezioni verso l'esterno: in caso di errore ritorna {'ok': False, ...}.
    """
    tk = str(ticker).upper().strip()
    api_key = get_gemini_api_key()
    if not api_key:
        return {"ok": False, "ticker": tk, "errore": "GEMINI_API_KEY non configurata."}

    try:
        if df_ohlcv is None or df_ohlcv.empty:
            df_raw = yf.download(tk, period="14mo", interval="1d", auto_adjust=True, progress=False)
            df_ohlcv = _normalizza_df(df_raw)
        meta = calcola_metriche_vision(df_ohlcv, entry=entry, target_15=target_15, t2=t2, dna=dna)
        meta["ticker"] = tk
        meta["gruppo"] = gruppo
        news_recenti = _scarica_news_recenti_yf(tk, max_news=5, max_giorni=14)
        meta["news_recenti"] = news_recenti

        png_bytes = genera_grafico_vision_png(df_ohlcv, meta)
        img_b64 = base64.b64encode(png_bytes).decode("ascii")
        prompt = _costruisci_prompt_vision(meta)

        payload = {
            "contents": [
                {
                    "parts": [
                        {"text": prompt},
                        {"inline_data": {"mime_type": "image/png", "data": img_b64}},
                    ]
                }
            ],
            "generationConfig": {
                "temperature": 0.1,
                "responseMimeType": "application/json",
                "responseSchema": VISION_RESPONSE_SCHEMA,
            },
        }

        ultimo_errore = ""
        risposta_json = None
        modello_usato = GEMINI_MODEL_PRIMARY

        for modello, thinking_cfg, mod_timeout in GEMINI_MODELS_CONFIG:
            url = f"{GEMINI_BASE_URL}/{modello}:generateContent"
            headers = {
                "Content-Type": "application/json",
                "x-goog-api-key": api_key,
            }
            payload_mod = {
                "contents": payload["contents"],
                "generationConfig": {
                    **payload["generationConfig"],
                    "thinkingConfig": thinking_cfg,
                },
            }
            # Sul modello primario fa fino a 2 tentativi con pausa 2s in caso di picco 503/429/timeout
            max_tentativi = 2 if modello == GEMINI_MODEL_PRIMARY else 1
            for tentativo in range(max_tentativi):
                try:
                    resp = requests.post(
                        url,
                        headers=headers,
                        json=payload_mod,
                        timeout=max(int(mod_timeout), int(timeout)),
                    )
                    # Se una chiave restituisce 401/403 con header, riprova una volta via query param
                    if resp.status_code in (401, 403):
                        resp = requests.post(
                            f"{url}?key={api_key}",
                            headers={"Content-Type": "application/json"},
                            json=payload_mod,
                            timeout=max(int(mod_timeout), int(timeout)),
                        )
                except requests.RequestException as e:
                    ultimo_errore = f"Errore rete/timeout su {modello}: {e}"
                    if tentativo + 1 < max_tentativi:
                        time.sleep(2.0)
                        continue
                    break

                if resp.status_code in (429, 503) and (tentativo + 1 < max_tentativi):
                    ultimo_errore = f"HTTP {resp.status_code} su {modello}: {resp.text[:200]}"
                    time.sleep(2.0)
                    continue
                if resp.status_code in (400, 404, 429, 503):
                    ultimo_errore = f"HTTP {resp.status_code} su {modello}: {resp.text[:200]}"
                    break
                if resp.status_code != 200:
                    ultimo_errore = f"HTTP {resp.status_code}: {resp.text[:240]}"
                    risposta_json = None
                    break
                risposta_json = resp.json()
                modello_usato = modello
                break
            if risposta_json is not None:
                break

        if not risposta_json:
            return {"ok": False, "ticker": tk, "errore": ultimo_errore or "Nessuna risposta da Gemini."}

        candidates = risposta_json.get("candidates") or []
        if not candidates:
            return {"ok": False, "ticker": tk, "errore": "Risposta Gemini priva di candidates."}

        parts = (candidates[0].get("content") or {}).get("parts") or []
        testo_json = parts[0].get("text", "") if parts else ""
        verdetto = json.loads(testo_json)

        usage = risposta_json.get("usageMetadata") or {}
        voto = int(verdetto.get("voto", 5))
        voto = max(1, min(10, voto))
        semaforo = str(verdetto.get("semaforo", "ARANCIONE")).upper().strip()
        if semaforo not in ("VERDE", "ARANCIONE", "ROSSO"):
            semaforo = "VERDE" if voto >= 8 else ("ROSSO" if voto <= 4 else "ARANCIONE")

        return {
            "ok": True,
            "ticker": tk,
            "gruppo": gruppo,
            "modalita": modalita,
            "voto": voto,
            "semaforo": semaforo,
            "pattern": str(verdetto.get("pattern", "")).strip(),
            "ostacoli_target": str(verdetto.get("ostacoli_target", "")).strip(),
            "sintesi": str(verdetto.get("sintesi", "")).strip(),
            "ultima_data_candela": meta["ultima_data_candela"],
            "timestamp_it": _now_italia_str(),
            "entry": meta["entry"],
            "target_15": meta["target_15"],
            "t2": meta["t2"],
            "rvol": meta["rvol"],
            "ostacoli_medie_prima_target": meta["ostacoli_medie_prima_target"],
            "n_news_analizzate": len(news_recenti),
            "modello": modello_usato,
            "token_input": int(usage.get("promptTokenCount", 0) or 0),
            "token_output": int(usage.get("candidatesTokenCount", 0) or 0),
            "token_totali": int(usage.get("totalTokenCount", 0) or 0),
        }
    except Exception as e:
        return {"ok": False, "ticker": tk, "errore": str(e)}


def analizza_batch_vision(
    candidati: List[dict],
    max_workers: int = 3,
    modalita: str = "EOD",
) -> Dict[str, dict]:
    """
    Analizza una lista di dizionari candidato in parallelo controllato.
    Ogni dict accetta: ticker, df_ohlcv (opz.), entry, target_15, t2, dna, gruppo.
    """
    risultati: Dict[str, dict] = {}
    if not candidati:
        return risultati

    with ThreadPoolExecutor(max_workers=max(1, min(int(max_workers), 5))) as ex:
        futures = {
            ex.submit(
                analizza_titolo_vision,
                c["ticker"],
                c.get("df_ohlcv"),
                c.get("entry"),
                c.get("target_15"),
                c.get("t2"),
                c.get("dna"),
                c.get("gruppo", "PALESTRA"),
                modalita,
            ): str(c["ticker"]).upper().strip()
            for c in candidati
            if c.get("ticker")
        }
        for fut in as_completed(futures):
            tk = futures[fut]
            try:
                risultati[tk] = fut.result()
            except Exception as e:
                risultati[tk] = {"ok": False, "ticker": tk, "errore": str(e)}
    return risultati


def carica_vision_cache(path: Optional[Path] = None) -> dict:
    """Carica vision_cache.json se presente, altrimenti ritorna struttura vuota."""
    p = Path(path) if path else DEFAULT_CACHE_PATH
    if not p.exists():
        return {"aggiornato_il": None, "risultati": {}}
    try:
        with open(p, "r", encoding="utf-8") as f:
            dati = json.load(f)
        if isinstance(dati, dict):
            dati.setdefault("risultati", {})
            return dati
    except Exception:
        pass
    return {"aggiornato_il": None, "risultati": {}}


def formatta_riga_vision_telegram(res: dict) -> str:
    """Formatta in una riga HTML compatta il verdetto Vision per i messaggi Telegram."""
    import html as _html

    if not isinstance(res, dict) or not res.get("ok"):
        return ""
    sem = str(res.get("semaforo") or "ARANCIONE").upper().strip()
    emoji_sem = "🟢" if sem == "VERDE" else ("🔴" if sem == "ROSSO" else "🟠")
    voto = int(res.get("voto") or 0)
    mod_lbl = str(res.get("modalita") or "EOD").upper().strip()
    pattern = _html.escape(str(res.get("pattern") or "").strip())
    ostacoli = _html.escape(str(res.get("ostacoli_target") or "").strip())
    extra = f" • <i>{ostacoli}</i>" if ostacoli else ""
    return f"• 👁️ Vision ({mod_lbl}): <b>{emoji_sem} {voto}/10</b> — {pattern}{extra}"


def salva_vision_cache(dati: dict, path: Optional[Path] = None) -> bool:
    """Salva vision_cache.json in modo pulito e sicuro."""
    p = Path(path) if path else DEFAULT_CACHE_PATH
    try:
        if isinstance(dati, dict) and "risultati" in dati:
            payload = dict(dati)
            payload["aggiornato_il"] = _now_italia_str()
        else:
            payload = {
                "aggiornato_il": _now_italia_str(),
                "risultati": dati if isinstance(dati, dict) else {},
            }
        with open(p, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2, ensure_ascii=False)
        return True
    except Exception:
        return False
