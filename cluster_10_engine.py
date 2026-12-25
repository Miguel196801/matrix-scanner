# -*- coding: utf-8 -*-
"""
Motore condiviso dei 10 Cluster Operativi 2027 per MATRIX PRO:
- Mappatura ticker -> Cluster (C1..C10)
- Semaforo Settoriale EMA 20 + Forza Relativa 20gg vs SPY (a 0 chiamate di rete)
- Rilevatore oggettivo Doppio Minimo (W-DB) solo informativo per la Palestra
- Heatmap visiva Plotly Treemap dei 10 Cluster (pavimento minimo size >= 25)
"""

import numpy as np
import pandas as pd

# Metadati visivi dei 10 Cluster Operativi
CLUSTER_10_META = {
    "C1_CHIP_AI": {"nome": "Chip & DC AI", "emoji": "💾"},
    "C2_SW_CLOUD_B2B": {"nome": "SW, Cloud & B2B", "emoji": "☁️"},
    "C3_CYBER": {"nome": "Cybersecurity", "emoji": "🛡️"},
    "C4_QUANTUM": {"nome": "Quantum", "emoji": "⚛️"},
    "C5_MINERALI_ACCIAIO": {"nome": "Minerali & Acciaio", "emoji": "⛏️"},
    "C6_ENERGIA_RETI": {"nome": "Energia & Reti AI", "emoji": "⚡"},
    "C7_SPAZIO_DRONI": {"nome": "Spazio & Droni", "emoji": "🚀"},
    "C8_HEALTH_MEDTECH": {"nome": "Health & MedTech", "emoji": "🏥"},
    "C9_CRYPTO_FINTECH": {"nome": "Crypto & FinTech", "emoji": "₿"},
    "C10_SMALLCAP_UNDER10": {"nome": "Small Cap <$10", "emoji": "🧪"},
}

# Mappa completa dei 10 Cluster Operativi (titoli esistenti + promossi 2027)
CLUSTER_10_TICKERS = {
    "C1_CHIP_AI": [
        "NVDA", "AVGO", "TSM", "MU", "SNDK", "WDC", "STX", "SMTC", "MRAM", "FLEX", "NVTS",
        "AMD", "LRCX", "KLAC", "ASML", "MPWR", "ARM", "COHR", "LITE", "ALAB", "CRDO", "FORM",
        "FN", "TER", "ONTO", "TTMI", "SMCI", "TXN", "INTC", "APH", "ANET", "GLW", "NBIS",
        "APLD", "AAOI",
    ],
    "C2_SW_CLOUD_B2B": [
        "PLTR", "DDOG", "ORCL", "NOW", "CRM", "NFLX", "MANH", "WCC", "ROST", "CCL", "SHOP",
        "MSFT", "AAPL", "GOOGL", "AMZN", "META", "ADBE", "APP", "INTU", "SNPS", "CDNS", "MELI",
        "TOST", "COST", "MCD", "DIS", "SBUX", "PEP", "NKE", "SHAK", "CELH", "GM", "KSPI", "ICE",
        "UI", "CLS",
    ],
    "C3_CYBER": ["CRWD", "FTNT", "PANW", "ZS", "ATEN", "CVLT"],
    "C4_QUANTUM": ["IONQ", "RGTI", "QBTS"],
    "C5_MINERALI_ACCIAIO": ["UUUU", "CCJ", "UEC", "LAC", "ALB", "FCX", "MP", "NUE", "STLD", "MT", "CLF", "VLO"],
    "C6_ENERGIA_RETI": ["CEG", "VST", "OKLO", "SMR", "GEV", "BE", "POWL", "FIX", "BMI", "ETN", "AGX", "NVT"],
    "C7_SPAZIO_DRONI": ["RKLB", "ASTS", "SYM", "AVAV", "BLBD", "HWM", "RDW", "MRCY", "SPCX"],
    "C8_HEALTH_MEDTECH": [
        "LLY", "ISRG", "STVN", "TEM", "HNGE", "LMAT", "GMED", "ABT", "SYK", "RPRX", "TCMD",
        "VRTX", "RMD", "HIMS",
    ],
    "C9_CRYPTO_FINTECH": ["HUT", "MARA", "CLSK", "COIN", "SOFI", "HOOD", "IREN", "NU", "PAYS"],
    "C10_SMALLCAP_UNDER10": ["QUBT", "RCAT", "LUNR", "LAES", "BBAI", "SOUN", "RZLV", "ONDS", "PLUG", "EOSE", "JOBY"],
}

_TICKER_TO_CLUSTER = {}
for _cl_cod, _tks_cl in CLUSTER_10_TICKERS.items():
    for _tk_cl in _tks_cl:
        _TICKER_TO_CLUSTER[str(_tk_cl).strip().upper()] = _cl_cod


def risolvi_cluster_10(ticker):
    """Restituisce il codice Cluster (es. 'C3_CYBER') per un ticker, oppure None."""
    tk_u = str(ticker or "").strip().upper()
    if not tk_u:
        return None
    return _TICKER_TO_CLUSTER.get(tk_u)


def calcola_semaforo_10_cluster(ohlc_map):
    """
    Calcola a costo zero (solo OHLC già in memoria) lo stato dei 10 Cluster Operativi:
    - pct_ema20: % titoli del Cluster con ultimo Close > EMA 20
    - rs20: rendimento 20gg medio del Cluster meno rendimento 20gg di SPY
    - stato: 'PAUSA' (<40%), 'ATTIVO' (40..60%), 'LEADER' (>60%)
    - attivo: True se pct_ema20 >= 40% (oppure se non ci sono dati sufficienti)
    """
    ohlc = ohlc_map if isinstance(ohlc_map, dict) else {}
    spy_ret20 = 0.0
    df_spy = ohlc.get("SPY")
    if isinstance(df_spy, pd.DataFrame) and not df_spy.empty and "Close" in df_spy.columns:
        sc = pd.to_numeric(df_spy["Close"], errors="coerce").dropna()
        if len(sc) >= 21 and float(sc.iloc[-21]) > 0:
            spy_ret20 = ((float(sc.iloc[-1]) / float(sc.iloc[-21])) - 1.0) * 100.0

    out = {}
    for cl_cod, tks in CLUSTER_10_TICKERS.items():
        meta = CLUSTER_10_META.get(cl_cod, {"nome": cl_cod, "emoji": "📦"})
        sopra_ema = 0
        tot = 0
        rets = []
        for tk in tks:
            df = ohlc.get(tk)
            if not isinstance(df, pd.DataFrame) or df.empty or "Close" not in df.columns:
                continue
            c = pd.to_numeric(df["Close"], errors="coerce").dropna()
            if len(c) < 21:
                continue
            ema20 = c.ewm(span=20, adjust=False).mean()
            tot += 1
            if float(c.iloc[-1]) > float(ema20.iloc[-1]):
                sopra_ema += 1
            if float(c.iloc[-21]) > 0:
                rets.append(((float(c.iloc[-1]) / float(c.iloc[-21])) - 1.0) * 100.0)

        if tot > 0:
            pct_ema20 = round((sopra_ema / float(tot)) * 100.0, 1)
            rs20 = round(float(np.mean(rets)) - spy_ret20, 2) if rets else 0.0
            attivo = bool(pct_ema20 >= 40.0)
            stato = "PAUSA" if pct_ema20 < 40.0 else ("LEADER" if pct_ema20 > 60.0 else "ATTIVO")
        else:
            pct_ema20 = 50.0
            rs20 = 0.0
            attivo = True
            stato = "ATTIVO"

        out[cl_cod] = {
            "codice": cl_cod,
            "nome": meta["nome"],
            "emoji": meta["emoji"],
            "n_titoli": tot,
            "n_sopra_ema20": sopra_ema,
            "pct_ema20": pct_ema20,
            "rs20": rs20,
            "stato": stato,
            "attivo": attivo,
        }
    return out


def rileva_doppio_minimo_wdb(df):
    """
    Rilevatore oggettivo puramente informativo di Uscita da Doppio Minimo (W-DB) sull'ultima seduta:
    - Due minimi negli ultimi 60gg distanti 8..35 sedute entro +/- 3.5%
    - Neckline centrale >= +8% sopra min(Min1, Min2)
    - Volume medio attorno a Min2 inferiore a Min1
    - Prezzo attuale tra -0.5*ATR14 e +1.0*ATR14 attorno a Neckline o EMA20
    """
    try:
        if not isinstance(df, pd.DataFrame) or len(df) < 62:
            return False
        lows = pd.to_numeric(df["Low"], errors="coerce").values[-61:]
        highs = pd.to_numeric(df["High"], errors="coerce").values[-61:]
        closes = pd.to_numeric(df["Close"], errors="coerce").values[-61:]
        vols = pd.to_numeric(df["Volume"], errors="coerce").values[-61:]
        c_now = float(closes[-1])
        if c_now <= 0 or np.isnan(c_now):
            return False
        tr = np.maximum(
            highs[1:] - lows[1:],
            np.maximum(np.abs(highs[1:] - closes[:-1]), np.abs(lows[1:] - closes[:-1])),
        )
        atr14 = float(np.nanmean(tr[-14:])) if len(tr) >= 14 else c_now * 0.03
        if atr14 <= 0 or np.isnan(atr14):
            return False
        i2_rel = int(np.argmin(lows[-20:-1]))
        i2 = len(lows) - 20 + i2_rel
        if i2 < 12:
            return False
        start1 = max(2, i2 - 35)
        end1 = max(start1 + 1, i2 - 8)
        i1 = start1 + int(np.argmin(lows[start1:end1]))
        min1, min2 = float(lows[i1]), float(lows[i2])
        if min1 <= 0 or min2 <= 0:
            return False
        if not (0.965 * min1 <= min2 <= 1.035 * min1):
            return False
        neck = float(np.max(highs[i1 : i2 + 1]))
        if neck < min(min1, min2) * 1.08:
            return False
        v1 = float(np.nanmean(vols[max(0, i1 - 2) : i1 + 3]))
        v2 = float(np.nanmean(vols[max(0, i2 - 2) : i2 + 3]))
        if v2 >= v1:
            return False
        ema20 = float(pd.Series(closes).ewm(span=20, adjust=False).mean().iloc[-1])
        in_neck = (neck - 0.5 * atr14) <= c_now <= (neck + 1.0 * atr14)
        in_ema = (ema20 - 0.5 * atr14) <= c_now <= (ema20 + 1.0 * atr14) and c_now >= min2 * 1.04
        return bool(in_neck or in_ema)
    except Exception:
        return False


def genera_treemap_10_cluster(stato_clusters, height=320):
    """
    Genera una Heatmap Plotly Treemap dei 10 Cluster Operativi (mobile-friendly, tema scuro):
    - Pavimento minimo size >= 25 così anche i Cluster in pausa (0%) restano sempre leggibili
    - Scala colori: Rosso (<40%), Verde tenue (40-60%), Verde brillante (>60%)
    """
    import plotly.graph_objects as go

    if not isinstance(stato_clusters, dict) or not stato_clusters:
        return None

    labels = []
    parents = []
    values = []
    colors = []
    custom_text = []

    for cl_cod, info in stato_clusters.items():
        nome = str(info.get("nome") or cl_cod)
        emoji = str(info.get("emoji") or "")
        pct = float(info.get("pct_ema20") or 0.0)
        rs20 = float(info.get("rs20") or 0.0)
        stato = str(info.get("stato") or "ATTIVO")
        # Pavimento minimo per mantenere sempre visibili anche i riquadri rossi a 0%
        sz = max(25.0, pct + max(0.0, rs20))
        if pct < 40.0:
            col = "#B91C1C"
            ico_st = "⏸️ PAUSA"
        elif pct <= 60.0:
            col = "#15803D"
            ico_st = "🟢 ATTIVO"
        else:
            col = "#22C55E"
            ico_st = "🔥 LEADER"

        labels.append(f"{emoji} {nome}")
        parents.append("")
        values.append(round(sz, 1))
        colors.append(col)
        custom_text.append(f"{ico_st}<br>{pct:.0f}% > EMA20<br>RS20: {rs20:+.1f}%")

    fig = go.Figure(
        go.Treemap(
            labels=labels,
            parents=parents,
            values=values,
            text=custom_text,
            texttemplate="<b>%{label}</b><br>%{text}",
            hovertemplate="<b>%{label}</b><br>%{text}<extra></extra>",
            marker=dict(
                colors=colors,
                line=dict(color="#0E1117", width=2),
            ),
            textfont=dict(color="#FFFFFF", size=12),
        )
    )
    fig.update_layout(
        margin=dict(t=8, l=4, r=4, b=4),
        paper_bgcolor="#0E1117",
        plot_bgcolor="#0E1117",
        height=height,
    )
    return fig
