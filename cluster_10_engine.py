# -*- coding: utf-8 -*-
"""
Motore condiviso dei 10 Cluster Operativi 2027 per MATRIX PRO:
- Mappatura ticker -> Cluster (C1..C10)
- Semaforo Settoriale EMA 20 + Forza Relativa 20gg vs SPY (a 0 chiamate di rete)
- Rilevatore oggettivo Doppio Minimo (W-DB) solo informativo per la Palestra
- Heatmap visiva Plotly Treemap dei 10 Cluster (pavimento minimo size >= 25)
"""

import json
import os
import time
import numpy as np
import pandas as pd

CLUSTER_CUSTOM_FILE = "cluster_10_custom.json"

# Titoli lenti/consumi/legacy che restano visibili nella watchlist e nella Treemap,
# ma vengono esclusi dal calcolo % > EMA 20 e RS 20gg del termometro per non sfalsare i Cluster AI/Tech
CLUSTER_10_TERMOMETRO_ESCLUSI = {
    "NKE", "MCD", "SBUX", "PEP", "DIS", "COST", "GM", "INTC", "TXN", "SHAK", "CELH",
}

# Rinforzo puro per il termometro Quantum (5 titoli anziché 3 per evitare salti da 33% alla volta)
CLUSTER_10_TERMOMETRO_EXTRA = {
    "C4_QUANTUM": ["QUBT", "LAES"],
}

# Badge base Surfisti EMA 20 (si sommano quelli salvati in cluster_10_custom.json)
SURFISTI_DEFAULT = {"HNGE", "CVLT", "VLO", "ATEN"}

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
    "C3_CYBER": ["CRWD", "FTNT", "PANW", "ZS", "ATEN", "CVLT", "QLYS"],
    "C4_QUANTUM": ["IONQ", "RGTI", "QBTS"],
    "C5_MINERALI_ACCIAIO": ["UUUU", "CCJ", "UEC", "LAC", "ALB", "FCX", "MP", "NUE", "STLD", "MT", "CLF", "VLO", "ATI", "WPM"],
    "C6_ENERGIA_RETI": ["CEG", "VST", "OKLO", "SMR", "GEV", "BE", "POWL", "FIX", "BMI", "ETN", "AGX", "NVT"],
    "C7_SPAZIO_DRONI": ["RKLB", "ASTS", "SYM", "AVAV", "BLBD", "HWM", "RDW", "MRCY", "SPCX", "HEI"],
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


def _path_custom_cluster():
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), CLUSTER_CUSTOM_FILE)


def carica_custom_cluster_10():
    """Carica eventuali assegnazioni Cluster e badge Surfisti aggiunti da Ufficio Collocamento 1-Click."""
    p = _path_custom_cluster()
    if not os.path.exists(p):
        return {"custom_clusters": {}, "surfisti": sorted(SURFISTI_DEFAULT)}
    try:
        with open(p, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if not isinstance(raw, dict):
            return {"custom_clusters": {}, "surfisti": sorted(SURFISTI_DEFAULT)}
        cc = {str(k).strip().upper(): str(v).strip() for k, v in (raw.get("custom_clusters") or {}).items()}
        sf = sorted(set(SURFISTI_DEFAULT) | {str(x).strip().upper() for x in (raw.get("surfisti") or []) if str(x).strip()})
        return {"custom_clusters": cc, "surfisti": sf}
    except Exception:
        return {"custom_clusters": {}, "surfisti": sorted(SURFISTI_DEFAULT)}


def salva_custom_cluster_10(data):
    """Salva in modo sicuro cluster_10_custom.json."""
    try:
        with open(_path_custom_cluster(), "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        return True
    except Exception:
        return False


def registra_titolo_cluster_custom(ticker, cluster_cod, is_surf=False):
    """Registra dinamicamente un nuovo ticker nel suo Cluster e opzionalmente nel registro Surfisti EMA 20."""
    tk_u = str(ticker or "").strip().upper()
    if not tk_u or not cluster_cod:
        return False
    data = carica_custom_cluster_10()
    data["custom_clusters"][tk_u] = str(cluster_cod).strip()
    if is_surf and tk_u not in data["surfisti"]:
        data["surfisti"].append(tk_u)
        data["surfisti"] = sorted(set(data["surfisti"]))
    return salva_custom_cluster_10(data)


def is_surfista_ema20(ticker):
    """Restituisce True se il ticker ha il badge 🏄 SURF."""
    tk_u = str(ticker or "").strip().upper()
    if not tk_u:
        return False
    if tk_u in SURFISTI_DEFAULT:
        return True
    return tk_u in set(carica_custom_cluster_10().get("surfisti") or [])


def get_mappa_cluster_10_effettiva():
    """Restituisce la mappa {cluster_cod: [tickers]} unendo quella base + cluster_10_custom.json (priorità alla mappa ufficiale)."""
    mappa = {k: list(v) for k, v in CLUSTER_10_TICKERS.items()}
    custom_cc = carica_custom_cluster_10().get("custom_clusters") or {}
    for tk_c, cl_c in custom_cc.items():
        # Se il ticker è già nella mappa ufficiale, ha precedenza la mappa ufficiale (evita duplicati tra Cluster)
        if tk_c in _TICKER_TO_CLUSTER:
            continue
        if cl_c in mappa and tk_c not in mappa[cl_c]:
            mappa[cl_c].append(tk_c)
    return mappa


def risolvi_cluster_10(ticker):
    """Restituisce il codice Cluster (es. 'C3_CYBER') per un ticker (mappa ufficiale con priorità su custom), oppure None."""
    tk_u = str(ticker or "").strip().upper()
    if not tk_u:
        return None
    if tk_u in _TICKER_TO_CLUSTER:
        return _TICKER_TO_CLUSTER[tk_u]
    custom_cc = carica_custom_cluster_10().get("custom_clusters") or {}
    return custom_cc.get(tk_u)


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
    mappa_eff = get_mappa_cluster_10_effettiva()
    for cl_cod, tks in mappa_eff.items():
        meta = CLUSTER_10_META.get(cl_cod, {"nome": cl_cod, "emoji": "📦"})
        sopra_ema = 0
        tot = 0
        rets = []
        titoli_det = []
        extra_termo = set(CLUSTER_10_TERMOMETRO_EXTRA.get(cl_cod) or [])
        tks_calcolo = list(dict.fromkeys(list(tks) + list(extra_termo)))
        for tk in tks_calcolo:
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

            # Nel termometro (%, RS20) esclude i titoli consumi/lenti/legacy per confronto mele-con-mele
            if tk not in CLUSTER_10_TERMOMETRO_ESCLUSI:
                tot += 1
                if is_up_ema:
                    sopra_ema += 1
                if float(c.iloc[-21]) > 0:
                    rets.append(ret20_tk)
            # Nella Treemap restano visibili tutti i titoli propri del Cluster
            if tk in tks:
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
    Rilevatore oggettivo puramente informativo di Uscita da Doppio Minimo (W-DB) tarato sul punto d'oro:
    - 2° minimo fresco: tra 2 e 10 sedute fa (non più 20)
    - 1° minimo tra 8..35 sedute prima del 2° minimo (allineati entro +/- 3.5%)
    - Neckline centrale >= +8% sopra min(Min1, Min2)
    - Volume medio attorno a Min2 inferiore a Min1
    - Prezzo appena sopra la EMA 10 verde (0% .. +4.5%), mai già tirato contro la MA 50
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
        # Finestra stretta 2..10 sedute fa per il 2° minimo
        i2_rel = int(np.argmin(lows[-11:-1]))
        i2 = len(lows) - 11 + i2_rel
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
        ema10 = float(pd.Series(closes).ewm(span=10, adjust=False).mean().iloc[-1])
        if ema10 <= 0:
            return False
        dist_ema10 = (c_now / ema10) - 1.0
        return bool(0.0 <= dist_ema10 <= 0.045 and c_now >= min2 * 1.02)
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

        tks = sorted(set(k for lst in get_mappa_cluster_10_effettiva().values() for k in lst) | {"SPY"})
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


def classifica_cluster_10_da_info(ticker, info, prezzo=0.0):
    """
    Assegna automaticamente il codice Cluster (C1..C10) a un nuovo ticker
    usando prezzo, sector, industry e shortName da Yahoo Finance.
    """
    tk_u = str(ticker or "").strip().upper()
    esist = risolvi_cluster_10(tk_u)
    if esist:
        return esist
    p_val = float(prezzo or 0.0)
    if 0.0 < p_val < 10.0:
        return "C10_SMALLCAP_UNDER10"
    inf = info if isinstance(info, dict) else {}
    txt = " ".join([
        str(inf.get("sector") or ""),
        str(inf.get("industry") or ""),
        str(inf.get("shortName") or ""),
    ]).lower()
    if any(k in txt for k in ("cyber", "security", "identity", "firewall")):
        return "C3_CYBER"
    if "quantum" in txt:
        return "C4_QUANTUM"
    if any(k in txt for k in ("semiconductor", "chip", "memory", "data center", "computer hardware", "electronic components")):
        return "C1_CHIP_AI"
    if any(k in txt for k in ("uranium", "lithium", "steel", "copper", "mining", "metal", "oil", "refin", "materials")):
        return "C5_MINERALI_ACCIAIO"
    if any(k in txt for k in ("nuclear", "electric", "power", "grid", "fuel cell", "utilities", "energy equipment")):
        return "C6_ENERGIA_RETI"
    if any(k in txt for k in ("aerospace", "defense", "drone", "space", "satellite", "robot", "automation")):
        return "C7_SPAZIO_DRONI"
    if any(k in txt for k in ("health", "medical", "surgical", "diagnostic", "biotech", "pharma", "life sciences")):
        return "C8_HEALTH_MEDTECH"
    if any(k in txt for k in ("crypto", "bitcoin", "fintech", "capital markets", "payment", "blockchain", "broker")):
        return "C9_CRYPTO_FINTECH"
    return "C2_SW_CLOUD_B2B"


def _calcola_s_score_ufficio(info):
    """Calcola uno S-Score 0-100 rapido dai fondamentali .info."""
    if not isinstance(info, dict) or not info:
        return 50
    score = 50
    rev_g = info.get("revenueGrowth")
    earn_g = info.get("earningsGrowth")
    op_m = info.get("operatingMargins")
    roe = info.get("returnOnEquity")
    fcf = info.get("freeCashflow")
    cash = info.get("totalCash")
    debt = info.get("totalDebt")
    fpe = info.get("forwardPE")
    if isinstance(rev_g, (int, float)):
        score += 15 if rev_g >= 0.25 else (10 if rev_g >= 0.12 else (5 if rev_g >= 0.05 else (-10 if rev_g < -0.05 else 0)))
    if isinstance(earn_g, (int, float)):
        score += 12 if earn_g >= 0.25 else (7 if earn_g >= 0.10 else (-8 if earn_g < -0.10 else 0))
    if isinstance(op_m, (int, float)):
        score += 10 if op_m >= 0.20 else (6 if op_m >= 0.10 else (-10 if op_m < 0 else 0))
    if isinstance(roe, (int, float)):
        score += 7 if roe >= 0.20 else (3 if roe >= 0.10 else (-5 if roe < 0 else 0))
    if isinstance(fcf, (int, float)):
        score += 6 if fcf > 0 else (-6 if fcf < 0 else 0)
    if isinstance(cash, (int, float)) and isinstance(debt, (int, float)):
        score += 5 if cash > debt else (-4 if (debt > 0 and cash < debt * 0.2) else 0)
    if isinstance(fpe, (int, float)) and 0 < fpe < 35:
        score += 4
    return int(max(0, min(100, round(score))))


def esamina_nuovi_titoli_ufficio_collocamento(tickers_list, wl_palestra_set=None, scuderia_cavalli_set=None):
    """
    Esamina 1 o più ticker USA per l'Ufficio Collocamento 1-Click:
    - Controlla duplicati (se già in Palestra o Cavalli non fa nulla)
    - Scarica OHLC 2y + SPY (1 batch) + fondamentali .info (sequenziale con 1 retry)
    - Valuta Scudo Tom Nash, S-Score, Scudo Via di Mezzo, Surf EMA 20 % e Pagella Cavalli 24M
    - Assegna automaticamente il Cluster (C1..C10) e il verdetto finale
    """
    import yfinance as yf
    try:
        import staffetta_tom_nash as _stn
    except Exception:
        _stn = None
    try:
        import cavalli_pazzi as _cp
    except Exception:
        _cp = None

    wl_pal = {str(x).strip().upper() for x in (wl_palestra_set or set()) if str(x).strip()}
    sc_cp = {str(x).strip().upper() for x in (scuderia_cavalli_set or set()) if str(x).strip()}

    richiesti = []
    visti = set()
    for t_raw in (tickers_list or []):
        tk = str(t_raw or "").strip().upper().lstrip("$")
        if tk and tk not in visti:
            visti.add(tk)
            richiesti.append(tk)

    risultati = []
    nuovi_da_testare = []
    for tk in richiesti:
        dove = []
        if tk in wl_pal:
            dove.append("Palestra")
        if tk in sc_cp:
            dove.append("Cavalli")
        if dove:
            risultati.append({
                "ticker": tk,
                "stato": "GIA_PRESENTE",
                "verdetto": "GIA_PRESENTE",
                "recinto": " + ".join(dove),
                "cluster_cod": risolvi_cluster_10(tk) or "",
                "cluster_lbl": formatta_badge_cluster_10(tk) or "-",
                "prezzo": 0.0,
                "s_score": None,
                "surf_ema20_pct": None,
                "is_surf": is_surfista_ema20(tk),
                "motivo": f"Già presente in {' e '.join(dove)} — nessuna modifica.",
            })
        else:
            nuovi_da_testare.append(tk)

    if not nuovi_da_testare:
        return risultati

    # Batch OHLC 2y + SPY
    tks_dl = sorted(set(nuovi_da_testare) | {"SPY"})
    ohlc_map = {}
    try:
        raw = yf.download(
            tks_dl if len(tks_dl) > 1 else tks_dl[0],
            period="2y",
            interval="1d",
            group_by="ticker" if len(tks_dl) > 1 else "column",
            threads=True,
            progress=False,
            auto_adjust=False,
        )
        if raw is not None and not raw.empty:
            if isinstance(raw.columns, pd.MultiIndex):
                lvl0 = set(raw.columns.get_level_values(0))
                for tk in tks_dl:
                    if tk in lvl0:
                        sub = raw[tk].dropna(subset=["Open", "High", "Low", "Close", "Volume"]).copy()
                        if not sub.empty:
                            if getattr(sub.index, "tz", None) is not None:
                                sub.index = sub.index.tz_localize(None)
                            ohlc_map[tk] = sub
            elif len(tks_dl) == 1:
                sub = raw.dropna(subset=["Open", "High", "Low", "Close", "Volume"]).copy()
                if not sub.empty:
                    ohlc_map[tks_dl[0]] = sub
    except Exception:
        pass

    df_spy = ohlc_map.get("SPY")

    for tk in nuovi_da_testare:
        df = ohlc_map.get(tk)
        if df is None or len(df) < 30:
            risultati.append({
                "ticker": tk,
                "stato": "ERRORE",
                "verdetto": "SCARTATO",
                "recinto": "-",
                "cluster_cod": "",
                "cluster_lbl": "-",
                "prezzo": 0.0,
                "s_score": None,
                "surf_ema20_pct": None,
                "is_surf": False,
                "motivo": "Dati storici Yahoo insufficienti (< 30 sedute).",
            })
            continue

        prezzo = round(float(df["Close"].iloc[-1]), 2)
        inf = {}
        for tent in range(2):
            try:
                inf = yf.Ticker(tk).info or {}
                if isinstance(inf, dict) and len(inf) > 3:
                    break
            except Exception:
                inf = {}
            if tent == 0:
                time.sleep(0.8)
        time.sleep(0.35)

        s_score = _calcola_s_score_ufficio(inf)
        scudo_tn = False
        if _stn is not None and hasattr(_stn, "valuta_fondamentali_tom_nash_standalone"):
            try:
                scudo_tn = bool(_stn.valuta_fondamentali_tom_nash_standalone(inf, s_score=s_score).get("scudo_tom_nash"))
            except Exception:
                scudo_tn = False

        rev_g = inf.get("revenueGrowth")
        fcf = inf.get("freeCashflow")
        cash = inf.get("totalCash")
        rev_ok = isinstance(rev_g, (int, float)) and rev_g >= 0.25
        if isinstance(fcf, (int, float)) and fcf >= 0:
            runway_ok = True
        elif isinstance(fcf, (int, float)) and fcf < 0 and isinstance(cash, (int, float)):
            runway_ok = ((cash / abs(fcf)) * 12.0) >= 18.0
        else:
            runway_ok = False
        sma50_ok = False
        if len(df) >= 62:
            s50 = df["Close"].rolling(50).mean()
            sma50_ok = bool(float(df["Close"].iloc[-1]) > float(s50.iloc[-1]) and float(s50.iloc[-1]) > float(s50.iloc[-11]))
        scudo_vdm = bool(rev_ok and runway_ok and sma50_ok)

        # Surf EMA 20 % ultimi 12 mesi a Borsa sana (SPY >= SMA 50)
        surf_pct = None
        try:
            if df_spy is not None and len(df_spy) >= 60 and len(df) >= 60:
                c = pd.to_numeric(df["Close"], errors="coerce")
                e20 = c.ewm(span=20, adjust=False).mean()
                sc = pd.to_numeric(df_spy["Close"], errors="coerce")
                s50_spy = sc.rolling(50).mean()
                j = pd.DataFrame({"c": c, "e20": e20, "spy": sc, "s50": s50_spy}).dropna().tail(252)
                bs = j[j["spy"] >= j["s50"]]
                if len(bs) >= 20:
                    surf_pct = round(float((bs["c"] > bs["e20"]).mean() * 100.0), 1)
        except Exception:
            surf_pct = None
        is_surf = bool(surf_pct is not None and surf_pct >= 75.0)

        # Pagella Cavalli 24M
        sem_cp = "GIALLO"
        net_cp = 0.0
        if _cp is not None and hasattr(_cp, "valuta_semaforo_cavallo_24m"):
            try:
                df_cp_ind = _cp._calcola_indicatori_cavallo(df.copy())
                pag = _cp.valuta_semaforo_cavallo_24m(df_cp_ind, taglia_slot=3000.0, comm_per_ordine=12.95)
                if isinstance(pag, dict):
                    sem_cp = str(pag.get("stato") or pag.get("semaforo") or "GIALLO").upper()
                    net_cp = float(pag.get("gain_netto") or pag.get("netto_usd") or 0.0)
            except Exception:
                pass

        cl_cod = classifica_cluster_10_da_info(tk, inf, prezzo)
        meta_cl = CLUSTER_10_META.get(cl_cod) or {}
        cl_lbl = f"{meta_cl.get('emoji', '📦')} {cl_cod.split('_', 1)[0]} • {meta_cl.get('nome', cl_cod)}"

        # Verdetto oggettivo
        if scudo_tn and s_score >= 70 and 0 < prezzo <= 987.05:
            verdetto = "PROMOSSO_PALESTRA"
            recinto = "Palestra"
            motivo = f"Scudo Tom Nash ON • S-Score {s_score}/100 • Prezzo ${prezzo:.2f}"
        elif (scudo_tn or scudo_vdm) and ("VERDE" in sem_cp or net_cp >= 150.0):
            verdetto = "PROMOSSO_CAVALLI"
            recinto = "Cavalli"
            motivo = f"Scudo {'TN' if scudo_tn else 'VdM'} ON • Pagella 24M {sem_cp} (${net_cp:+.0f})"
        else:
            verdetto = "SCARTATO"
            recinto = "-"
            motivo = f"S-Score {s_score}/100 • TN={'SI' if scudo_tn else 'NO'} • VdM={'SI' if scudo_vdm else 'NO'} • Pagella CP {sem_cp}"

        risultati.append({
            "ticker": tk,
            "stato": "NUOVO",
            "verdetto": verdetto,
            "recinto": recinto,
            "cluster_cod": cl_cod,
            "cluster_lbl": cl_lbl,
            "prezzo": prezzo,
            "s_score": s_score,
            "surf_ema20_pct": surf_pct,
            "is_surf": is_surf,
            "motivo": motivo,
        })

    return risultati
