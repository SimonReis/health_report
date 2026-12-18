"""Health Report: liest die Notion-Datenbanken und baut eine HTML-Seite mit Diagrammen.

Aufruf:
    NOTION_TOKEN=ntn_xxx INTERVALS_API_KEY=xxx python build_report.py   # echte Daten
    python build_report.py --sample sample_data.json          # Testdaten

Ergebnis: site/<REPORT_PATH>/index.html (geheime Adresse aus dem GitHub-Secret REPORT_PATH)
"""

import argparse
import datetime as dt
import html
import json
import os
import re
import sys
from collections import defaultdict
from pathlib import Path
from zoneinfo import ZoneInfo

import plotly.graph_objects as go
from plotly.subplots import make_subplots

import running

# --- Notion-Datenbanken (Data-Source-IDs aus deinem Health Dashboard) -----------------
DATA_SOURCES = {
    "ok": "43542fe5-156b-8148-ad15-000bb39b04b9",       # Gym-Log OK
    "uk": "43542fe5-156b-81a1-a201-000b6f3ee5ba",       # Gym-Log UK
    "gewicht": "43a42fe5-156b-81df-bf3c-000b3c65d87c",  # Gewicht
    "plan": "43542fe5-156b-81a0-babc-000bba8e00e3",     # Trainingsplan
    "lauflog": "43a42fe5-156b-81c5-9c47-000b7d3ae397",  # Lauf-Log (wird aus Garmin befüllt)
}
NOTION_VERSION = "2025-09-03"

# Textspalten, die keine Gewichte enthalten (Sekunden, Wiederholungen, Notizen)
NOT_WEIGHT = re.compile(r"notiz|plank|hüftbeuger|sixpack", re.IGNORECASE)

TZ = ZoneInfo("Europe/Berlin")
C_OK, C_UK, C_RUN, C_W = "#2F6FDE", "#E8772E", "#2E9E6A", "#7A5AF8"
FONT = "Inter, -apple-system, Segoe UI, Roboto, sans-serif"


# --- Notion lesen -----------------------------------------------------------------------
def fetch_notion(token: str) -> dict:
    import requests

    headers = {
        "Authorization": f"Bearer {token}",
        "Notion-Version": NOTION_VERSION,
        "Content-Type": "application/json",
    }
    out = {}
    for key, ds in DATA_SOURCES.items():
        rows, cursor = [], None
        while True:
            body = {"page_size": 100}
            if cursor:
                body["start_cursor"] = cursor
            r = requests.post(f"https://api.notion.com/v1/data_sources/{ds}/query",
                              headers=headers, json=body, timeout=30)
            if r.status_code != 200:
                sys.exit(f"Notion-Fehler bei '{key}' ({r.status_code}): {r.text[:300]}\n"
                         "Ist die Seite 'Health Dashboard' mit der Integration geteilt?")
            data = r.json()
            rows += data["results"]
            if not data.get("has_more"):
                break
            cursor = data["next_cursor"]
        out[key] = rows
    return out


def text_of(prop) -> str:
    items = prop.get(prop["type"]) or []
    return "".join(i.get("plain_text", "") for i in items) if isinstance(items, list) else ""


def date_of(props) -> dt.date | None:
    p = props.get("Datum")
    if p and p.get("date") and p["date"].get("start"):
        return dt.date.fromisoformat(p["date"]["start"][:10])
    return None


def parse_sets(s: str) -> list[float]:
    """'16,25-(18,75)-16,25' -> [16.25, 18.75, 16.25]"""
    vals = []
    for part in re.split(r"[-/;]", s.replace(",", ".")):
        m = re.search(r"\d+(?:\.\d+)?", part)
        if m:
            vals.append(float(m.group()))
    return vals


def parse_gym(rows) -> list[dict]:
    sessions = []
    for row in rows:
        props = row["properties"]
        d = date_of(props)
        if not d:
            continue
        exercises, dauer = {}, None
        for name in sorted(props):
            p = props[name]
            if p["type"] == "rich_text" and not NOT_WEIGHT.search(name):
                sets = parse_sets(text_of(p))
                if sets:
                    exercises[name] = sets
            elif p["type"] == "number" and name.lower().startswith("dauer") and dauer is None:
                dauer = p["number"]
        sessions.append({
            "date": d,
            "kg": sum(sum(v) for v in exercises.values()),
            "avg": {k: sum(v) / len(v) for k, v in exercises.items()},
            "dauer": dauer or 0.0,
        })
    return sorted(sessions, key=lambda s: s["date"])


def parse_weight(rows):
    pts = []
    for row in rows:
        props = row["properties"]
        d = date_of(props)
        kg = props.get("Gewicht (kg)", {}).get("number")
        if d and kg:
            pts.append((d, kg))
    return sorted(pts)


def parse_runs(rows):
    runs = []
    for row in rows:
        props = row["properties"]
        typ = (props.get("Typ", {}).get("select") or {}).get("name", "")
        done = props.get("Erledigt", {}).get("checkbox")
        d = date_of(props)
        if done and d and not typ.startswith("Gym"):
            runs.append((d, (props.get("Dauer (min)", {}).get("number") or 0) / 60))
    return runs


# --- Diagramme --------------------------------------------------------------------------
def base_layout(fig, height, title=None):
    fig.update_layout(
        height=height, margin=dict(l=48, r=24, t=56 if title else 24, b=40),
        title=dict(text=title, x=0, font=dict(size=15)) if title else None,
        font=dict(family=FONT, size=13, color="#2b2b2b"),
        paper_bgcolor="white", plot_bgcolor="white", hovermode="x unified",
        legend=dict(orientation="h", y=-0.18, x=0),
    )
    fig.update_xaxes(showgrid=False, linecolor="#ddd", tickformat="%d.%m.")
    fig.update_yaxes(gridcolor="#eee", zeroline=False)
    return fig


def de(x: float) -> str:
    return f"{x:.1f}".replace(".", ",")


def fit_dates(fig, dates):
    """Etwas Rand links/rechts und keine doppelten Tages-Ticks bei wenigen Punkten."""
    if not dates:
        return fig
    lo, hi = min(dates), max(dates)
    span = (hi - lo).days
    pad = dt.timedelta(days=max(2, span // 12))
    kw = dict(range=[lo - pad, hi + pad])
    if span < 14:
        kw["dtick"] = 86400000 * (1 if span < 7 else 2)
    fig.update_xaxes(**kw)
    return fig


def empty(fig, msg="Noch keine Daten"):
    fig.add_annotation(text=msg, showarrow=False, font=dict(size=14, color="#999"),
                       xref="paper", yref="paper", x=0.5, y=0.5)
    fig.update_xaxes(visible=False)
    fig.update_yaxes(visible=False)
    return fig


def gym_figure(sessions, color, label):
    fig = make_subplots(rows=2, cols=1, shared_xaxes=True, vertical_spacing=0.12,
                        row_heights=[0.55, 0.45], specs=[[{}], [{"secondary_y": True}]],
                        subplot_titles=(f"kg pro Training (Summe aller Satzgewichte)",
                                        "Dauer pro Training und bisher trainiert (h)"))
    if not sessions:
        return base_layout(empty(fig), 520)
    x = [s["date"] for s in sessions]
    fig.add_trace(go.Scatter(x=x, y=[s["kg"] for s in sessions], mode="lines+markers+text",
                             text=[f"{s['kg']:.0f}" for s in sessions], textposition="top center",
                             line=dict(color=color, width=3), marker=dict(size=8),
                             name="kg pro Training", hovertemplate="%{y:.1f} kg"), row=1, col=1)
    cum, total = [], 0.0
    for s in sessions:
        total += s["dauer"]
        cum.append(total)
    fig.add_trace(go.Bar(x=x, y=[s["dauer"] for s in sessions], marker_color=color, opacity=0.35,
                         width=[86400000 * 0.8] * len(x),
                         name="Dauer (h)", hovertemplate="%{y:.2f} h"), row=2, col=1)
    fig.add_trace(go.Scatter(x=x, y=cum, mode="lines+markers", line=dict(color="#444", width=2, dash="dot"),
                             name="bisher trainiert (h)", hovertemplate="%{y:.1f} h gesamt"),
                  row=2, col=1, secondary_y=True)
    kgs = [s["kg"] for s in sessions]
    pad = max(10.0, (max(kgs) - min(kgs)) * 0.25)
    fig.update_yaxes(title_text="kg", row=1, col=1, range=[min(kgs) - pad, max(kgs) + pad])
    fig.update_yaxes(title_text="h", row=2, col=1, rangemode="tozero")
    fig.update_yaxes(title_text="h gesamt", row=2, col=1, secondary_y=True, showgrid=False,
                     rangemode="tozero")
    fig.update_traces(cliponaxis=False, selector=dict(type="scatter"))
    base_layout(fig, 560)
    fit_dates(fig, x)
    fig.update_annotations(font_size=13)
    return fig


def exercise_figures(sessions, color):
    """Ein kleines Diagramm pro Übung: Durchschnittsgewicht pro Satz (z. B. 40-50-50 -> 46,7 kg)."""
    names = []
    for s in sessions:
        for k in s["avg"]:
            if k not in names:
                names.append(k)
    figs = []
    for n in names:
        pts = [(s["date"], s["avg"][n]) for s in sessions if n in s["avg"]]
        last, first = pts[-1][1], pts[0][1]
        if len(pts) > 1 and first > 0:
            trend = f"{(last - first) / first * 100:+.0f} % seit {pts[0][0]:%d.%m.}"
        else:
            trend = "erste Messung"
        fig = go.Figure(go.Scatter(
            x=[p[0] for p in pts], y=[p[1] for p in pts], mode="lines+markers+text",
            text=[f"{p[1]:.1f}".replace(".", ",") for p in pts], textposition="top center",
            line=dict(color=color, width=2.5), marker=dict(size=7), cliponaxis=False,
            hovertemplate="%{x|%d.%m.}: Ø %{y:.1f} kg pro Satz<extra></extra>"))
        ys = [p[1] for p in pts]
        pad = max(2.0, (max(ys) - min(ys)) * 0.3)
        fig.update_yaxes(range=[max(0, min(ys) - pad), max(ys) + pad])
        title = (f"<b>{html.escape(n)}</b><br><span style='font-size:12px;color:#777'>"
                 f"Ø {de(last)} kg pro Satz · {trend}</span>")
        base_layout(fig, 240, title)
        fig.update_layout(showlegend=False, hovermode="closest", margin=dict(l=40, r=16, t=62, b=32))
        fit_dates(fig, [p[0] for p in pts])
        figs.append(fig)
    return figs


def weight_figure(points):
    fig = go.Figure()
    if not points:
        return base_layout(empty(fig), 360)
    fig.add_trace(go.Scatter(x=[p[0] for p in points], y=[p[1] for p in points],
                             mode="lines+markers+text", text=[de(p[1]) for p in points],
                             textposition="top center", line=dict(color=C_W, width=3),
                             marker=dict(size=9), name="Gewicht", hovertemplate="%{x|%d.%m.%Y}: %{y:.1f} kg"))
    lo, hi = min(p[1] for p in points), max(p[1] for p in points)
    fig.update_yaxes(title_text="kg", range=[lo - 2, hi + 2])
    fig.update_traces(cliponaxis=False)
    fig.update_layout(hovermode="closest", showlegend=False)
    base_layout(fig, 380)
    return fit_dates(fig, [p[0] for p in points])


def week_key(d):
    y, w, _ = d.isocalendar()
    return (y, w)


def total_figures(ok, uk, runs):
    weeks = defaultdict(lambda: {"OK": 0.0, "UK": 0.0, "Laufen": 0.0})
    for s in ok:
        weeks[week_key(s["date"])]["OK"] += s["dauer"]
    for s in uk:
        weeks[week_key(s["date"])]["UK"] += s["dauer"]
    for d, h in runs:
        weeks[week_key(d)]["Laufen"] += h
    keys = sorted(weeks)
    labels = [f"KW {w}" for _, w in keys]

    bar = go.Figure()
    if keys:
        for cat, col in (("OK", C_OK), ("UK", C_UK), ("Laufen", C_RUN)):
            bar.add_trace(go.Bar(x=labels, y=[weeks[k][cat] for k in keys], name=cat,
                                 marker_color=col, hovertemplate="%{y:.1f} h"))
        bar.update_layout(barmode="stack", legend_traceorder="normal")
        bar.update_yaxes(title_text="Stunden")
        base_layout(bar, 380, "Trainingsstunden pro Woche")
        bar.update_xaxes(tickformat=None, type="category")
    else:
        base_layout(empty(bar), 380, "Trainingsstunden pro Woche")

    donut = go.Figure()
    if ok or uk:
        donut.add_trace(go.Pie(labels=["Oberkörper (OK)", "Unterkörper (UK)"], values=[len(ok), len(uk)],
                               hole=0.6, marker=dict(colors=[C_OK, C_UK]), sort=False,
                               textinfo="value+percent", hovertemplate="%{label}: %{value} Trainings"))
        donut.update_layout(annotations=[dict(text=f"{len(ok) + len(uk)}<br>Trainings", showarrow=False,
                                              font=dict(size=16))])
    else:
        empty(donut)
    base_layout(donut, 380, "Gym-Trainings: OK vs. UK")
    donut.update_layout(showlegend=True)
    return bar, donut


# --- Seite ------------------------------------------------------------------------------
def kpi(label, value, sub=""):
    return (f'<div class="kpi"><div class="kl">{html.escape(label)}</div>'
            f'<div class="kv">{html.escape(value)}</div><div class="ks">{html.escape(sub)}</div></div>')


def build_html(data, icu=None) -> str:
    ok = parse_gym(data["ok"])
    uk = parse_gym(data["uk"])
    weight = parse_weight(data["gewicht"])
    if icu is not None:   # echte Läufe aus Garmin
        runs = [(r["date"], r["sec"] / 3600) for r in running.parse_runs(icu) if r["date"] >= running.PLAN_START]
        run_note = f"davon {len(runs)} Läufe (Garmin)"
    else:
        runs = parse_runs(data["plan"])
        run_note = f"davon {len(runs)} Läufe (im Trainingsplan abgehakt)"

    hours = sum(s["dauer"] for s in ok + uk) + sum(h for _, h in runs)
    if weight:
        delta = weight[-1][1] - weight[0][1]
        w_val = f"{de(weight[-1][1])} kg"
        w_sub = f"{'+' if delta >= 0 else '−'}{de(abs(delta))} kg seit {weight[0][0]:%d.%m.}"
    else:
        w_val, w_sub = "–", ""
    kpis = "".join([
        kpi("Trainings OK", str(len(ok)), f"{de(sum(s['dauer'] for s in ok))} h"),
        kpi("Trainings UK", str(len(uk)), f"{de(sum(s['dauer'] for s in uk))} h"),
        kpi("Training gesamt", f"{de(hours)} h", run_note),
        kpi("Gewicht", w_val, w_sub),
    ])

    bar, donut = total_figures(ok, uk, runs)
    sections = [
        ("Gesamttraining", [bar, donut], "grid2"),
        ("Oberkörper (OK)", [gym_figure(ok, C_OK, "OK")], ""),
        ("OK: Durchschnittsgewicht pro Satz je Übung", exercise_figures(ok, C_OK), "grid3"),
        ("Unterkörper (UK)", [gym_figure(uk, C_UK, "UK")], ""),
        ("UK: Durchschnittsgewicht pro Satz je Übung", exercise_figures(uk, C_UK), "grid3"),
        ("Gewicht", [weight_figure(weight)], ""),
    ]
    run_kpis, run_sections = running.build_section(icu, data["plan"], base_layout, empty, fit_dates, de, kpi)
    cfg = {"displayModeBar": False, "responsive": True}

    def render(items):
        if isinstance(items, str):
            return items
        out = ""
        for f in items:
            out += f if isinstance(f, str) else (
                f'<div class="card">{f.to_html(full_html=False, include_plotlyjs=False, config=cfg)}</div>')
        return out or '<div class="card" style="padding:16px;color:#999">Noch keine Daten</div>'

    # Abschnitte mit Sprungmarken: (Anker, Menüname, Titel, Inhalt, CSS)
    nav_names = {"Gesamttraining": "Gesamt", "Oberkörper (OK)": "OK", "Unterkörper (UK)": "UK", "Gewicht": "Gewicht",
                 "Laufen: Umfang & Trainingsfortschritt": "Umfang",
                 "Laufen: Fitness & Belastung": "Fitness",
                 "Laufen: Wettkampf-Prognose & letzte Läufe": "Prognose & Läufe"}

    def anchor(title):
        return "s-" + re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")

    def section(title, figs, cls):
        a = anchor(title)
        return (f'<section id="{a}"><div class="sh"><h2>{html.escape(title)}</h2>'
                f'<a class="up" href="#top">↑ nach oben</a></div><div class="{cls}">{render(figs)}</div></section>')

    gym_nav = [(anchor(t), nav_names[t]) for t, _, _ in sections if t in nav_names]
    run_nav = [(anchor(t), nav_names.get(t, t)) for t, _, _ in run_sections]

    body = '<div class="part" id="p-kraft"><span>Kraft & Körper</span></div>'
    for title, figs, cls in sections:
        body += section(title, figs, cls)
    body += '<div class="part" id="p-lauf"><span>Laufanalyse</span><a class="up" href="#top">↑ nach oben</a></div>'
    if run_kpis:
        body += f'<div class="kpis">{run_kpis}</div>'
    for title, figs, cls in run_sections:
        body += section(title, figs, cls)

    def links(items):
        return "".join(f'<a href="#{a}">{html.escape(n)}</a>' for a, n in items)

    menu = (f'<nav id="menu"><div class="navrow"><a class="grp" href="#p-kraft">🏋️ Kraft</a>{links(gym_nav)}</div>'
            f'<div class="navrow"><a class="grp" href="#p-lauf">🏃 Laufen</a>{links(run_nav)}</div></nav>')

    stand = dt.datetime.now(TZ).strftime("%d.%m.%Y, %H:%M Uhr")
    return f"""<!DOCTYPE html>
<html lang="de"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex, nofollow">
<meta http-equiv="Cache-Control" content="no-cache, no-store, must-revalidate">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-title" content="Health">
<title>Health Report</title>
<script>
 // Frisch laden, ohne Zwischenspeicher (wichtig für die iPhone-Webapp)
 function frisch() {{ location.replace(location.pathname + "?t=" + Date.now()); }}
 const geladen = Date.now();
 document.addEventListener("visibilitychange", () => {{
   if (document.visibilityState === "visible" && Date.now() - geladen > 5 * 60 * 1000) frisch();
 }});
</script>
<script src="https://cdn.jsdelivr.net/npm/plotly.js-dist-min@2.35.2/plotly.min.js"></script>
<style>
 body {{ margin:0; background:#f7f7f5; font-family:{FONT}; color:#2b2b2b; }}
 main {{ max-width:1100px; margin:0 auto; padding:20px 16px 40px; }}
 h1 {{ font-size:22px; margin:0 0 4px; }}
 .top {{ display:flex; justify-content:space-between; align-items:flex-start; gap:12px; }}
 .reload {{ border:1px solid #ddd; background:white; border-radius:8px; padding:7px 12px; font:inherit; font-size:14px; color:#2b2b2b; cursor:pointer; }} .stand {{ color:#888; font-size:13px; margin-bottom:16px; }}
 h2 {{ font-size:17px; margin:28px 0 10px; }}
 .kpis {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(180px,1fr)); gap:10px; }}
 .kpi, .card {{ background:white; border:1px solid #ececec; border-radius:10px; }}
 .kpi {{ padding:12px 14px; }} .kl {{ font-size:12px; color:#777; }}
 .kv {{ font-size:22px; font-weight:600; margin-top:2px; }} .ks {{ font-size:12px; color:#999; }}
 .card {{ padding:6px; margin-bottom:12px; overflow:hidden; }}
 .grid2 {{ display:grid; grid-template-columns:2fr 1fr; gap:12px; }}
 .grid2 .card {{ margin-bottom:0; }}
 .grid3 {{ display:grid; grid-template-columns:repeat(auto-fill,minmax(320px,1fr)); gap:12px; }}
 .grid3 .card {{ margin-bottom:0; }}
 .grid2eq {{ display:grid; grid-template-columns:1fr 1fr; gap:12px; }}
 .grid2eq .card {{ margin-bottom:0; }}
 .tablecard {{ padding:12px 14px; overflow-x:auto; }} .tt {{ font-size:15px; margin-bottom:8px; }}
 table.runs {{ border-collapse:collapse; width:100%; font-size:13px; white-space:nowrap; }}
 table.runs th {{ text-align:right; color:#777; font-weight:500; padding:6px 8px; border-bottom:1px solid #eee; }}
 table.runs td {{ text-align:right; padding:6px 8px; border-bottom:1px solid #f3f3f3; font-variant-numeric:tabular-nums; }}
 table.runs th:nth-child(-n+2), table.runs td:nth-child(-n+2) {{ text-align:left; }}
 table.runs td.name a {{ color:#2b2b2b; text-decoration:none; }}
 html {{ scroll-behavior:smooth; }}
 section, .part, #menu, #top {{ scroll-margin-top:96px; }}
 nav#menu {{ position:sticky; top:0; z-index:10; background:rgba(247,247,245,0.94); backdrop-filter:blur(8px);
   -webkit-backdrop-filter:blur(8px); margin:0 -16px 16px; padding:8px 16px; border-bottom:1px solid #e6e6e2; }}
 .navrow {{ display:flex; gap:6px; overflow-x:auto; padding:3px 0; scrollbar-width:none; }}
 .navrow::-webkit-scrollbar {{ display:none; }}
 .navrow a {{ flex:none; font-size:13px; text-decoration:none; color:#2b2b2b; background:white; border:1px solid #e2e2de;
   border-radius:999px; padding:5px 11px; }}
 .navrow a.grp {{ font-weight:600; background:#2b2b2b; color:white; border-color:#2b2b2b; }}
 .navrow a:hover {{ border-color:#999; }}
 .part {{ display:flex; justify-content:space-between; align-items:baseline; margin:40px 0 14px; padding-top:14px;
   border-top:3px solid #2b2b2b; }}
 .part span {{ font-size:21px; font-weight:700; }}
 .sh {{ display:flex; justify-content:space-between; align-items:baseline; gap:10px;
   border-bottom:1px solid #e6e6e2; margin:30px 0 12px; padding-bottom:6px; }}
 .sh h2 {{ margin:0; }}
 a.up {{ font-size:12px; color:#888; text-decoration:none; white-space:nowrap; }}
 a.up:hover {{ color:#2b2b2b; }}
 .totop {{ position:fixed; right:16px; bottom:18px; width:42px; height:42px; border-radius:50%; background:#2b2b2b;
   color:white; display:flex; align-items:center; justify-content:center; text-decoration:none; font-size:18px;
   box-shadow:0 2px 8px rgba(0,0,0,0.18); z-index:11; }}
 @media (max-width:760px) {{ .grid2, .grid2eq {{ grid-template-columns:1fr; }} }}
</style></head>
<body><main>
<div class="top" id="top"><h1>Health Report</h1><button class="reload" onclick="frisch()">↻ Aktualisieren</button></div><div class="stand">Stand: {stand} · aktualisiert sich täglich um 3 Uhr aus Notion und Garmin</div>
{menu}
<div class="kpis">{kpis}</div>
{body}
<a class="totop" href="#top" aria-label="Nach oben">↑</a>
</main></body></html>"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sample", help="JSON-Datei mit Testdaten statt Notion")
    ap.add_argument("--out", help="Zieldatei (Standard: site/<REPORT_PATH>/index.html)")
    a = ap.parse_args()
    if a.sample:
        data = json.loads(Path(a.sample).read_text(encoding="utf-8"))
        icu = data.pop("intervals", None)
    else:
        token = os.environ.get("NOTION_TOKEN")
        if not token:
            sys.exit("NOTION_TOKEN fehlt.")
        data = fetch_notion(token)
        icu = None
        icu_key = os.environ.get("INTERVALS_API_KEY")
        if icu_key:
            icu = running.fetch_intervals(icu_key, running.PLAN_START - dt.timedelta(days=42))
            if icu is not None:
                runs = running.parse_runs(icu)
                plan = running.parse_plan(data["plan"])
                running.sync_notion(token, NOTION_VERSION, runs, plan, data.get("lauflog", []))
        else:
            print("Hinweis: INTERVALS_API_KEY fehlt, der Lauf-Teil bleibt leer.")

    if a.out:
        out = Path(a.out)
    else:
        # Geheime Adresse: kommt aus einem GitHub-Secret, steht also nirgends im (öffentlichen) Code.
        secret = re.sub(r"[^a-z0-9-]", "", os.environ.get("REPORT_PATH", "").lower())
        if len(secret) < 12:
            sys.exit("REPORT_PATH fehlt oder ist zu kurz (mind. 12 Zeichen, nur a-z, 0-9).")
        site = Path("site")
        site.mkdir(parents=True, exist_ok=True)
        # Startseite und robots.txt verraten nichts
        (site / "index.html").write_text(
            '<!DOCTYPE html><meta charset="utf-8"><meta name="robots" content="noindex, nofollow">'
            "<title></title>", encoding="utf-8")
        (site / "robots.txt").write_text("User-agent: *\nDisallow: /\n", encoding="utf-8")
        out = site / secret / "index.html"

    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(build_html(data, icu), encoding="utf-8")
    print(f"Fertig: {sum(len(v) for v in data.values())} Notion-Einträge verarbeitet.")


if __name__ == "__main__":
    main()
