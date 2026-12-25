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


def formatta_badge_cluster_10(ticker):
    """Restituisce una stringa breve leggibile del Cluster (es. '💾 C1 • Chip & DC AI'), o '' se assente."""
    cl_cod = risolvi_cluster_10(ticker)
    if not cl_cod:
        return ""
    meta = CLUSTER_10_META.get(cl_cod) or {}
    cod_breve = cl_cod.split("_", 1)[0]
    emoji = str(meta.get("emoji") or "📦")
    nome = str(meta.get("nome") or cl_cod)
    return f"{emoji} {cod_breve} • {nome}"


def calcola_semaforo_10_cluster(ohlc_map, s_score_map=None):
    """
    Calcola a costo zero (solo OHLC già in memoria) lo stato dei 10 Cluster Operativi:
    - pct_ema20: % titoli del Cluster con ultimo Close > EMA 20
    - rs20: rendimento 20gg medio del Cluster meno rendimento 20gg di SPY
    - stato: 'PAUSA' (<40%), 'ATTIVO' (40..60%), 'LEADER' (>60%)
    - attivo: True se pct_ema20 >= 40% (oppure se non ci sono dati sufficienti)
    - titoli: lista dei singoli titoli ordinati dal più caldo al più freddo (per Treemap a 2 livelli)
    """
    ohlc = ohlc_map if isinstance(ohlc_map, dict) else {}
    s_map = s_score_map if isinstance(s_score_map, dict) else {}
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
        titoli_det = []
        for tk in tks:
            df = ohlc.get(tk)
            if not isinstance(df, pd.DataFrame) or df.empty or "Close" not in df.columns:
                continue
            c = pd.to_numeric(df["Close"], errors="coerce").dropna()
            if len(c) < 21:
                continue
            ema20 = c.ewm(span=20, adjust=False).mean()
            c_last = float(c.iloc[-1])
            c_prev = float(c.iloc[-2]) if len(c) >= 2 else c_last
            e_last = float(ema20.iloc[-1])
            is_up_ema = bool(c_last > e_last)
            dist_ema20 = round(((c_last / e_last) - 1.0) * 100.0, 1) if e_last > 0 else 0.0
            var_1g = round(((c_last / c_prev) - 1.0) * 100.0, 2) if c_prev > 0 else 0.0
            ret20_tk = ((c_last / float(c.iloc[-21])) - 1.0) * 100.0 if float(c.iloc[-21]) > 0 else 0.0
            rs20_tk = round(ret20_tk - spy_ret20, 1)
            s_sc_raw = s_map.get(tk)
            s_sc_val = int(s_sc_raw) if isinstance(s_sc_raw, (int, float)) and not np.isnan(s_sc_raw) else None

            tot += 1
            if is_up_ema:
                sopra_ema += 1
            if float(c.iloc[-21]) > 0:
                rets.append(ret20_tk)
            titoli_det.append({
                "ticker": tk,
                "var_1g_pct": var_1g,
                "dist_ema20_pct": dist_ema20,
                "rs20": rs20_tk,
                "sopra_ema20": is_up_ema,
                "s_score": s_sc_val,
            })

        # Ordina i titoli dal più caldo al più freddo
        titoli_det.sort(key=lambda x: (1 if x["sopra_ema20"] else 0, x["rs20"], x["dist_ema20_pct"]), reverse=True)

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
            "titoli": titoli_det,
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


def genera_treemap_10_cluster(stato_clusters, height=780):
    """
    Genera una Heatmap Plotly Treemap gerarchica a 2 livelli (Cluster -> Singoli Titoli, maxdepth=2):
    - Livello 1: i 10 Cluster Operativi (pavimento size >= 25 così i rossi non spariscono mai)
    - Livello 2: cliccando un Cluster esplode nei suoi singoli titoli ordinati dal più caldo al più freddo
    - Contrasto nitido: bianco brillante #FFFFFF nella fascia header dei Cluster, testo scuro #081018
      dentro i riquadri verdi dei singoli titoli, hoverlabel ad alto contrasto su sfondo #0f172a
    """
    import plotly.graph_objects as go

    if not isinstance(stato_clusters, dict) or not stato_clusters:
        return None

    ids = []
    labels = []
    parents = []
    values = []
    colors = []
    texts = []
    hover_texts = []

    # Ordina i 10 Cluster dal più caldo (alto-sinistra) al meno caldo (basso-destra)
    _cl_ordinati = sorted(
        stato_clusters.items(),
        key=lambda kv: (float(kv[1].get("pct_ema20") or 0.0), float(kv[1].get("rs20") or 0.0)),
        reverse=True,
    )

    # Calcola prima la somma esatta dei 10 Cluster per il nodo radice unico ROOT::10CL
    # Dimensione coerente con il calore così Plotly squarify li ordina da alto-sx a basso-dx
    _cl_sizes_map = {}
    for _c_k, _c_inf in _cl_ordinati:
        _p_k = float(_c_inf.get("pct_ema20") or 0.0)
        _r_k = float(_c_inf.get("rs20") or 0.0)
        _cl_sizes_map[_c_k] = round(max(25.0, 25.0 + _p_k * 0.85 + max(-15.0, min(40.0, _r_k)) * 1.2 + 18.0), 2)
    _tot_root = round(sum(_cl_sizes_map.values()), 2)

    ids.append("ROOT::10CL")
    labels.append("🗺️ 10 Cluster Operativi")
    parents.append("")
    values.append(_tot_root)
    colors.append("#0E1117")
    texts.append("🗺️ 10 Cluster Operativi")
    hover_texts.append("<b>🗺️ 10 Cluster Operativi</b><br>Clicca nella barra in alto per tornare alla vista generale")

    for cl_cod, info in _cl_ordinati:
        nome = str(info.get("nome") or cl_cod)
        emoji = str(info.get("emoji") or "")
        pct = float(info.get("pct_ema20") or 0.0)
        rs20 = float(info.get("rs20") or 0.0)
        titoli = list(info.get("titoli") or [])
        cl_size = _cl_sizes_map[cl_cod]

        # Fascia superiore Cluster con verde scuro / rosso scuro e testo bianco brillante #FFFFFF
        if pct < 40.0:
            col_cl = "#B91C1C"
            ico_st = "⏸️ PAUSA"
        elif pct <= 60.0:
            col_cl = "#166534"
            ico_st = "🟢 ATTIVO"
        else:
            col_cl = "#15803D"
            ico_st = "🔥 LEADER"

        cl_id = f"CL::{cl_cod}"
        # Valori subito leggibili nella barra scura di testata senza passare col mouse
        cl_label = f"{emoji} {nome} • {pct:.0f}% • RS {rs20:+.1f}%"
        ids.append(cl_id)
        labels.append(cl_label)
        parents.append("ROOT::10CL")
        values.append(cl_size)
        colors.append(col_cl)
        texts.append(
            f"<span style='color:#FFFFFF;font-weight:800;'>{cl_label}</span><br>"
            f"<span style='color:#FFFFFF;font-weight:700;'>{ico_st}</span>"
        )
        hover_texts.append(
            f"<b>{emoji} {nome}</b><br>{ico_st} • {pct:.0f}% > EMA20 • RS20: {rs20:+.1f}%"
        )

        # Figli di livello 2 (pesi decrescenti per ordinare i titoli dal più caldo in alto-sx al più freddo in basso-dx)
        if titoli:
            raw_w = [
                max(1.0, 15.0 + (len(titoli) - idx_t) * 1.2 + float(t.get("rs20") or 0.0) * 0.2)
                for idx_t, t in enumerate(titoli)
            ]
            somma_w = sum(raw_w) if sum(raw_w) > 0 else float(len(titoli))
            allocati = [round(cl_size * (w / somma_w), 2) for w in raw_w]
            delta_arr = round(cl_size - sum(allocati), 2)
            allocati[-1] = round(max(0.01, allocati[-1] + delta_arr), 2)
            for t, w_t in zip(titoli, allocati):
                tk = str(t.get("ticker") or "")
                var1g = float(t.get("var_1g_pct") or 0.0)
                dist_e = float(t.get("dist_ema20_pct") or 0.0)
                rs_t = float(t.get("rs20") or 0.0)
                up_ema = bool(t.get("sopra_ema20"))
                s_sc = t.get("s_score")
                if up_ema and rs_t > 0:
                    col_t, txt_t = "#22C55E", "#081018"
                elif up_ema:
                    col_t, txt_t = "#4ADE80", "#081018"
                else:
                    col_t, txt_t = "#B91C1C", "#FFFFFF"
                sc_line = f"<br><span style='color:{txt_t};'>S-Score: {int(s_sc)}</span>" if s_sc is not None else ""
                sc_hov = f"<br>S-Score: {int(s_sc)}" if s_sc is not None else ""
                ids.append(f"TK::{cl_cod}::{tk}")
                labels.append(tk)
                parents.append(cl_id)
                values.append(w_t)
                colors.append(col_t)
                texts.append(
                    f"<span style='color:{txt_t};font-weight:800;'>{tk}</span><br>"
                    f"<span style='color:{txt_t};'>Oggi: {var1g:+.2f}%</span><br>"
                    f"<span style='color:{txt_t};'>EMA20: {dist_e:+.1f}%</span>{sc_line}"
                )
                hover_texts.append(
                    f"<b>{tk}</b> ({nome})<br>Oggi: {var1g:+.2f}%<br>EMA20: {dist_e:+.1f}%<br>RS20: {rs_t:+.1f}%{sc_hov}"
                )

    fig = go.Figure(
        go.Treemap(
            ids=ids,
            labels=labels,
            parents=parents,
            values=values,
            text=texts,
            customdata=hover_texts,
            branchvalues="total",
            maxdepth=3,
            texttemplate="%{text}",
            hovertemplate="%{customdata}<extra></extra>",
            hoverlabel=dict(
                bgcolor="#0f172a",
                font_color="#ffffff",
                font_size=13,
                bordercolor="#334155",
            ),
            root_color="#0E1117",
            pathbar=dict(
                visible=True,
                thickness=28,
                textfont=dict(color="#FFFFFF", size=14),
            ),
            marker=dict(
                colors=colors,
                line=dict(color="#0E1117", width=2),
            ),
            textfont=dict(size=14),
        )
    )
    fig.update_layout(
        margin=dict(t=42, l=4, r=4, b=4),
        paper_bgcolor="#0E1117",
        plot_bgcolor="#0E1117",
        height=height,
    )
    return fig


def scarica_stato_10_cluster_veloce(s_score_map=None):
    """
    Scarica in un unico batch veloce (period='2mo', interval='1d') gli OHLC di tutti i ticker
    dei 10 Cluster Operativi + SPY e calcola lo stato del semaforo a 2 livelli.
    Usato come fallback automatico quando lo snapshot EOD non contiene ancora stato_clusters_10.
    """
    try:
        import yfinance as yf

        tks = sorted(set(_TICKER_TO_CLUSTER.keys()) | {"SPY"})
        if not tks:
            return {}
        raw = yf.download(
            tks,
            period="2mo",
            interval="1d",
            group_by="ticker",
            threads=True,
            progress=False,
            auto_adjust=False,
        )
        if raw is None or raw.empty:
            return {}
        ohlc_map = {}
        if isinstance(raw.columns, pd.MultiIndex):
            lvl0 = set(raw.columns.get_level_values(0))
            for tk in tks:
                if tk in lvl0:
                    sub = raw[tk].dropna(subset=["Close"])
                    if not sub.empty:
                        ohlc_map[tk] = sub
        return calcola_semaforo_10_cluster(ohlc_map, s_score_map=s_score_map)
    except Exception:
        return {}
