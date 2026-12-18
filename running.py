"""Laufen: Garmin-Daten über Intervals.icu holen, ins Notion-Lauf-Log schreiben,
den Trainingsplan abhaken und den Lauf-Teil des Dashboards bauen."""

import datetime as dt
import html
import math
import sys
import time
from collections import defaultdict

import plotly.graph_objects as go
from plotly.subplots import make_subplots

INTERVALS = "https://intervals.icu/api/v1"
LAUFLOG_DS = "43a42fe5-156b-81c5-9c47-000b7d3ae397"   # Notion: Lauf-Log
PLAN_START = dt.date(2026, 12, 14)                     # Montag Woche 0 des Plans
RACES = [(dt.date(2027, 3, 14), "HM 1", 100 * 60), (dt.date(2027, 5, 9), "HM 2", 90 * 60)]
HM_KM = 21.0975
RUN_TYPES = {"Run", "VirtualRun", "TrailRun"}

C_RUN, C_PLAN, C_EASY, C_MID, C_HARD = "#2E9E6A", "#C9CED6", "#7CC4A0", "#F2B441", "#E0554A"
C_CTL, C_ATL, C_TSB, C_RHR, C_HRV = "#2F6FDE", "#E8772E", "#9AA3AF", "#E0554A", "#7A5AF8"


def today() -> dt.date:
    """Heute (für Tests über REPORT_TODAY=YYYY-MM-DD überschreibbar)."""
    import os
    o = os.environ.get("REPORT_TODAY")
    return dt.date.fromisoformat(o) if o else dt.date.today()


def warn(msg):
    print(f"::warning::{msg}")


# --- Daten holen ------------------------------------------------------------------------
def fetch_intervals(api_key: str, oldest: dt.date) -> dict | None:
    import requests

    s = requests.Session()
    s.auth = ("API_KEY", api_key)
    today_s = today().isoformat()
    try:
        acts = s.get(f"{INTERVALS}/athlete/0/activities",
                     params={"oldest": oldest.isoformat(), "newest": today_s}, timeout=30)
        well = s.get(f"{INTERVALS}/athlete/0/wellness",
                     params={"oldest": (oldest - dt.timedelta(days=28)).isoformat(), "newest": today_s},
                     timeout=30)
        ath = s.get(f"{INTERVALS}/athlete/0", timeout=30)
        for name, r in (("Aktivitäten", acts), ("Wellness", well), ("Profil", ath)):
            if r.status_code != 200:
                warn(f"Intervals.icu {name}: HTTP {r.status_code} {r.text[:200]}")
                return None
        return {"activities": acts.json(), "wellness": well.json(), "athlete": ath.json()}
    except Exception as e:  # Netzwerkfehler: Gym-Teil trotzdem veröffentlichen
        warn(f"Intervals.icu nicht erreichbar: {e}")
        return None


def hr_settings(icu) -> dict:
    """HFmax, Schwelle und Zonengrenzen aus den Intervals.icu-Lauf-Einstellungen."""
    max_hr = lthr = None
    zones = []
    for sp in (icu.get("athlete") or {}).get("sportSettings") or []:
        if set(sp.get("types") or []) & RUN_TYPES:
            max_hr, lthr, zones = sp.get("max_hr"), sp.get("lthr"), sp.get("hr_zones") or []
            break
    observed = [a.get("max_heartrate") for a in icu.get("activities", []) if a.get("max_heartrate")]
    if not max_hr:
        max_hr = max(observed) if observed and max(observed) > 170 else 195   # 220 - Alter (25)
    return {"max": max_hr, "lthr": lthr, "zones": zones}


def parse_runs(icu) -> list[dict]:
    runs = []
    for a in icu.get("activities", []):
        if a.get("type") not in RUN_TYPES:
            continue
        dist = (a.get("distance") or 0) / 1000
        sec = a.get("moving_time") or a.get("elapsed_time") or 0
        if dist < 0.5 or sec < 300:
            continue
        runs.append({
            "id": str(a.get("id")),
            "date": dt.date.fromisoformat(str(a.get("start_date_local"))[:10]),
            "name": a.get("name") or "Lauf",
            "km": dist, "sec": sec, "pace": sec / dist,
            "hr": a.get("average_heartrate"), "hr_max": a.get("max_heartrate"),
            "elev": a.get("total_elevation_gain"), "load": a.get("icu_training_load"),
            "zones": a.get("icu_hr_zone_times") or [],
            "url": f"https://intervals.icu/activities/{a.get('id')}",
        })
    return sorted(runs, key=lambda r: (r["date"], r["id"]))


def parse_wellness(icu) -> list[dict]:
    out = []
    for w in icu.get("wellness", []):
        try:
            d = dt.date.fromisoformat(str(w.get("id"))[:10])
        except ValueError:
            continue
        out.append({"date": d, "rhr": w.get("restingHR"), "hrv": w.get("hrv"),
                    "vo2": w.get("vo2max"), "ctl": w.get("ctl"), "atl": w.get("atl")})
    return sorted(out, key=lambda w: w["date"])


def parse_plan(plan_rows) -> list[dict]:
    plan = []
    for row in plan_rows:
        p = row["properties"]
        typ = ((p.get("Typ") or {}).get("select") or {}).get("name", "")
        d = (p.get("Datum") or {}).get("date") or {}
        if not typ or typ.startswith("Gym") or not d.get("start"):
            continue
        plan.append({"id": row["id"], "date": dt.date.fromisoformat(d["start"][:10]), "typ": typ,
                     "km": (p.get("km geplant") or {}).get("number") or 0,
                     "done": bool((p.get("Erledigt") or {}).get("checkbox"))})
    return sorted(plan, key=lambda x: x["date"])


# --- Notion schreiben --------------------------------------------------------------------
def fmt_pace(sec_per_km: float) -> str:
    m, s = divmod(int(round(sec_per_km)), 60)
    return f"{m}:{s:02d}"


def fmt_time(sec: float) -> str:
    h, rem = divmod(int(round(sec)), 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def match_plan(run, plan, used) -> dict | None:
    """Gleicher Tag zuerst, sonst die nächste offene Laufeinheit derselben Woche (±2 Tage)."""
    best = None
    for p in plan:
        if p["done"] or p["id"] in used:
            continue
        diff = abs((p["date"] - run["date"]).days)
        same_week = p["date"].isocalendar()[:2] == run["date"].isocalendar()[:2]
        if diff == 0 or (diff <= 2 and same_week):
            if best is None or diff < abs((best["date"] - run["date"]).days):
                best = p
    return best


def sync_notion(token, notion_version, runs, plan, log_rows) -> str:
    """Neue Läufe ins Lauf-Log, passende Plan-Einheit abhaken. Gibt eine Statuszeile zurück."""
    import requests

    h = {"Authorization": f"Bearer {token}", "Notion-Version": notion_version,
         "Content-Type": "application/json"}
    existing, used = {}, set()
    for row in log_rows:
        p = row["properties"]
        rid = "".join(t.get("plain_text", "") for t in (p.get("Intervals-ID") or {}).get("rich_text", []))
        if rid:
            existing[rid] = row["id"]
        for rel in (p.get("Geplante Einheit") or {}).get("relation", []):
            used.add(rel["id"])

    def call(method, url, body):
        for attempt in range(3):
            r = requests.request(method, url, headers=h, json=body, timeout=30)
            if r.status_code == 429:
                time.sleep(2 + attempt * 2)
                continue
            time.sleep(0.35)          # Notion erlaubt ~3 Anfragen pro Sekunde
            return r
        return r

    def props(run, plan_id=None):
        pr = {
            "Lauf": {"title": [{"text": {"content": run["name"][:100]}}]},
            "Datum": {"date": {"start": run["date"].isoformat()}},
            "Distanz (km)": {"number": round(run["km"], 2)},
            "Dauer (min)": {"number": round(run["sec"] / 60, 1)},
            "Pace (min/km)": {"rich_text": [{"text": {"content": fmt_pace(run["pace"])}}]},
            "Ø HF": {"number": round(run["hr"]) if run["hr"] else None},
            "Max HF": {"number": round(run["hr_max"]) if run["hr_max"] else None},
            "Höhenmeter": {"number": round(run["elev"]) if run["elev"] is not None else None},
            "Trainingslast": {"number": round(run["load"]) if run["load"] is not None else None},
            "Intervals-ID": {"rich_text": [{"text": {"content": run["id"]}}]},
            "Intervals-Link": {"url": run["url"]},
        }
        if plan_id:
            pr["Geplante Einheit"] = {"relation": [{"id": plan_id}]}
        return pr

    created = updated = ticked = 0
    recent = today() - dt.timedelta(days=10)
    for run in runs:
        if run["date"] < PLAN_START:
            continue
        if run["id"] in existing:
            if run["date"] >= recent:   # Werte der letzten Tage auffrischen (z. B. Trainingslast)
                p = props(run)
                r = call("PATCH", f"https://api.notion.com/v1/pages/{existing[run['id']]}", {"properties": p})
                updated += r.status_code == 200
            continue
        target = match_plan(run, plan, used)
        r = call("POST", "https://api.notion.com/v1/pages",
                 {"parent": {"type": "data_source_id", "data_source_id": LAUFLOG_DS},
                  "properties": props(run, target["id"] if target else None)})
        if r.status_code in (401, 403):
            warn("Notion verweigert das Schreiben. In der Notion-Integration 'Inhalte einfügen' und "
                 "'Inhalte aktualisieren' einschalten.")
            return "Lauf-Log: keine Schreibrechte in Notion"
        if r.status_code != 200:
            warn(f"Lauf-Log: Lauf {run['date']} nicht angelegt ({r.status_code}): {r.text[:200]}")
            continue
        created += 1
        if target:
            used.add(target["id"])
            target["done"] = True
            r = call("PATCH", f"https://api.notion.com/v1/pages/{target['id']}", {"properties": {
                "Erledigt": {"checkbox": True},
                "Ist km": {"number": round(run["km"], 2)},
                "Ist Ø HF": {"number": round(run["hr"]) if run["hr"] else None}}})
            ticked += r.status_code == 200
    msg = f"Lauf-Log: {created} neu, {updated} aktualisiert, {ticked} Plan-Einheiten abgehakt"
    print(msg)
    return msg


# --- Kennzahlen -------------------------------------------------------------------------
def vdot(dist_m: float, minutes: float) -> float:
    """Jack Daniels' VDOT aus einer Laufleistung."""
    v = dist_m / minutes
    vo2 = -4.60 + 0.182258 * v + 0.000104 * v * v
    pct = 0.8 + 0.1894393 * math.exp(-0.012778 * minutes) + 0.2989558 * math.exp(-0.1932605 * minutes)
    return vo2 / pct


def hm_time_from_vdot(target: float) -> float:
    """Halbmarathonzeit in Sekunden, die zu einem VDOT passt (Bisektion)."""
    lo, hi = 60.0, 200.0
    for _ in range(60):
        mid = (lo + hi) / 2
        if vdot(HM_KM * 1000, mid) > target:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2 * 60


def zone_split(run, hrs) -> tuple[float, float, float]:
    """Sekunden locker (Z1–2) / mittel (Z3) / hart (Z4+)."""
    z = run["zones"]
    if z and sum(z) > 0:
        return float(sum(z[:2])), float(z[2] if len(z) > 2 else 0), float(sum(z[3:]))
    if not run["hr"]:
        return float(run["sec"]), 0.0, 0.0
    zones = hrs["zones"]
    if len(zones) >= 3:
        bounds = zones[1], zones[2]
    else:
        bounds = 0.80 * hrs["max"], 0.87 * hrs["max"]
    if run["hr"] <= bounds[0]:
        return float(run["sec"]), 0.0, 0.0
    if run["hr"] <= bounds[1]:
        return 0.0, float(run["sec"]), 0.0
    return 0.0, 0.0, float(run["sec"])


def week_idx(d: dt.date) -> int:
    return (d - PLAN_START).days // 7


def rolling(vals, n):
    out = []
    for i in range(len(vals)):
        win = [v for v in vals[max(0, i - n + 1): i + 1] if v is not None]
        out.append(sum(win) / len(win) if win else None)
    return out


# --- Diagramme --------------------------------------------------------------------------
def _layout(fig, height, title, base):
    base(fig, height, title)
    return fig


def pace_axis(fig, values, **kw):
    lo, hi = min(values), max(values)
    lo, hi = math.floor(lo / 15) * 15 - 15, math.ceil(hi / 15) * 15 + 15
    step = 15 if hi - lo <= 120 else 30
    ticks = list(range(int(lo), int(hi) + 1, step))
    fig.update_yaxes(range=[hi, lo], tickvals=ticks, ticktext=[fmt_pace(t) for t in ticks], **kw)


def build_section(icu, plan_rows, base_layout, empty, fit_dates, de, kpi):
    """Gibt (kpi_html, [(Titel, [Figuren] | html, css)]) für den Lauf-Teil zurück."""
    if icu is None:
        note = ('<div class="card" style="padding:16px;color:#999">Intervals.icu ist nicht verbunden '
                'oder war beim letzten Lauf nicht erreichbar.</div>')
        return "", [("Laufen", note, "")]

    runs = [r for r in parse_runs(icu) if r["date"] >= PLAN_START]
    well = [w for w in parse_wellness(icu) if w["date"] >= PLAN_START - dt.timedelta(days=7)]
    plan = parse_plan(plan_rows)
    hrs = hr_settings(icu)
    now = today()
    sections = []

    # ---- KPIs
    wk = week_idx(now)
    km_week = sum(r["km"] for r in runs if week_idx(r["date"]) == wk)
    plan_week = sum(p["km"] for p in plan if week_idx(p["date"]) == wk)
    due = [p for p in plan if p["date"] <= now]
    used = {p["id"] for p in plan if p["done"]}
    for r in runs:
        m = match_plan(r, [dict(p, done=p["id"] in used) for p in plan], used)
        if m:
            used.add(m["id"])
    done = sum(1 for p in due if p["id"] in used)
    rhr = [w for w in well if w["rhr"]]
    rhr_now = sum(w["rhr"] for w in rhr[-7:]) / len(rhr[-7:]) if rhr else None
    rhr_start = sum(w["rhr"] for w in rhr[:7]) / len(rhr[:7]) if rhr else None
    vo2 = [w for w in well if w["vo2"]]
    last28 = [r for r in runs if (now - r["date"]).days < 28]
    splits = [zone_split(r, hrs) for r in last28]
    tot = sum(sum(s) for s in splits)
    easy_pct = sum(s[0] for s in splits) / tot * 100 if tot else None
    next_race = next(((d, n, g) for d, n, g in RACES if d >= now), None)
    pred = hm_time_from_vdot(vo2[-1]["vo2"]) if vo2 else None

    k = [
        kpi("Diese Woche", f"{de(km_week)} km", f"Plan: {de(plan_week)} km"),
        kpi("Seit Planstart", f"{de(sum(r['km'] for r in runs))} km",
            f"{len(runs)} Läufe · {de(sum(r['sec'] for r in runs) / 3600)} h"),
        kpi("Plan erfüllt", f"{done}/{len(due)}" if due else "–", "fällige Laufeinheiten"),
        kpi("Ruhepuls (7 Tage)", f"{rhr_now:.0f} bpm" if rhr_now else "–",
            f"{rhr_now - rhr_start:+.0f} bpm seit Start" if rhr and len(rhr) > 7 else "noch zu wenig Daten"),
        kpi("Locker-Anteil (4 Wo.)", f"{easy_pct:.0f} %" if easy_pct is not None else "–", "Ziel: ca. 80 %"),
        kpi("HM-Prognose (grob)", fmt_time(pred) if pred else "–",
            f"aus Garmin-VO2max {vo2[-1]['vo2']:.0f}" if vo2 else "sobald Garmin VO2max liefert"),
    ]
    if next_race:
        k.append(kpi(f"{next_race[1]} in", f"{(next_race[0] - now).days} Tagen",
                     f"Ziel {fmt_time(next_race[2])}"))
    kpi_html = "".join(k)

    # ---- 1. Umfang pro Woche: Ist vs. Plan
    n_weeks = max([week_idx(p["date"]) for p in plan] + [wk]) + 1
    labels = [(PLAN_START + dt.timedelta(weeks=i)).strftime("%d.%m.") for i in range(n_weeks)]
    ist_km, ist_h, plan_km, long_ist, long_plan = ([0.0] * n_weeks for _ in range(5))
    for r in runs:
        i = week_idx(r["date"])
        if 0 <= i < n_weeks:
            ist_km[i] += r["km"]
            ist_h[i] += r["sec"] / 3600
            long_ist[i] = max(long_ist[i], r["km"])
    for p in plan:
        i = week_idx(p["date"])
        plan_km[i] += p["km"]
        if p["typ"] in ("Long Run", "Wettkampf"):
            long_plan[i] = max(long_plan[i], p["km"])
    past = [i <= wk for i in range(n_weeks)]
    f1 = make_subplots(specs=[[{"secondary_y": True}]])
    f1.add_trace(go.Bar(x=labels, y=plan_km, name="Plan (km)", marker_color=C_PLAN,
                        hovertemplate="Plan: %{y:.0f} km<extra></extra>"))
    f1.add_trace(go.Bar(x=labels, y=[v if p else None for v, p in zip(ist_km, past)], name="Gelaufen (km)",
                        marker_color=C_RUN, hovertemplate="Ist: %{y:.1f} km<extra></extra>"))
    f1.add_trace(go.Scatter(x=labels, y=[v if p else None for v, p in zip(ist_h, past)], name="Stunden",
                            mode="lines+markers", line=dict(color="#2b2b2b", width=2, dash="dot"),
                            hovertemplate="%{y:.1f} h<extra></extra>"), secondary_y=True)
    f1.update_layout(barmode="overlay", bargap=0.25)
    f1.update_traces(selector=dict(name="Gelaufen (km)"), width=0.5)
    for d, name, _ in RACES:
        i = week_idx(d)
        if 0 <= i < n_weeks:
            f1.add_annotation(x=labels[i], y=max(plan_km) * 1.08, text=f"🏁 {name}", showarrow=False,
                              font=dict(size=11))
    f1.update_yaxes(title_text="km", secondary_y=False)
    f1.update_yaxes(title_text="Stunden", secondary_y=True, showgrid=False, rangemode="tozero", dtick=1)
    base_layout(f1, 400, "Kilometer pro Woche: gelaufen vs. Plan (Wochenbeginn)")
    f1.update_xaxes(type="category", tickformat=None, tickangle=-45)

    # ---- 2. Fortschritt kumuliert
    f2 = go.Figure()
    cum_plan, cum_ist, c1, c2 = [], [], 0.0, 0.0
    for i in range(n_weeks):
        c1 += plan_km[i]
        cum_plan.append(c1)
        c2 += ist_km[i]
        cum_ist.append(c2 if past[i] else None)
    f2.add_trace(go.Scatter(x=labels, y=cum_plan, name="Plan kumuliert", line=dict(color=C_PLAN, width=3),
                            hovertemplate="Plan: %{y:.0f} km<extra></extra>"))
    f2.add_trace(go.Scatter(x=labels, y=cum_ist, name="Gelaufen kumuliert", mode="lines+markers",
                            line=dict(color=C_RUN, width=3), hovertemplate="Ist: %{y:.0f} km<extra></extra>"))
    f2.update_yaxes(title_text="km gesamt")
    base_layout(f2, 340, "Trainingsfortschritt: Kilometer seit Planstart")
    f2.update_xaxes(type="category", tickformat=None, tickangle=-45)

    # ---- 3. Long Run
    f3 = go.Figure()
    f3.add_trace(go.Bar(x=labels, y=long_plan, name="Long Run geplant", marker_color=C_PLAN,
                        hovertemplate="%{y:.0f} km<extra></extra>"))
    f3.add_trace(go.Scatter(x=labels, y=[v if p and v else None for v, p in zip(long_ist, past)],
                            name="längster Lauf", mode="lines+markers", line=dict(color=C_RUN, width=3),
                            hovertemplate="%{y:.1f} km<extra></extra>"))
    f3.update_yaxes(title_text="km")
    base_layout(f3, 340, "Längster Lauf pro Woche")
    f3.update_xaxes(type="category", tickformat=None, tickangle=-45)

    # ---- 4. Aerobe Fitness: Pace bei gleichem Puls
    ref = round(0.75 * hrs["max"])
    easy = [r for r in runs if r["hr"] and r["sec"] >= 1200 and r["hr"] <= 0.84 * hrs["max"]]
    f4 = go.Figure()
    if easy:
        y = [r["pace"] * r["hr"] / ref for r in easy]
        f4.add_trace(go.Scatter(x=[r["date"] for r in easy], y=y, mode="markers", name="einzelner Lauf",
                                marker=dict(size=8, color=C_RUN, opacity=0.45),
                                customdata=[[fmt_pace(r["pace"]), round(r["hr"]), fmt_pace(v)] for r, v in zip(easy, y)],
                                hovertemplate="%{x|%d.%m.}: gelaufen %{customdata[0]} bei %{customdata[1]} bpm"
                                              "<br>→ %{customdata[2]} /km bei " + str(ref) + " bpm<extra></extra>"))
        f4.add_trace(go.Scatter(x=[r["date"] for r in easy], y=rolling(y, 5), mode="lines", name="Trend (5 Läufe)",
                                line=dict(color=C_RUN, width=3), hoverinfo="skip"))
        pace_axis(f4, y, title_text="min/km")
        base_layout(f4, 360, f"Aerobe Fitness: Pace bei {ref} bpm<br><span style='font-size:12px;color:#888'>lockere Läufe, auf gleichen Puls umgerechnet – Linie steigt = fitter</span>")
        fit_dates(f4, [r["date"] for r in easy])
    else:
        base_layout(empty(f4, "Noch keine lockeren Läufe mit Pulsdaten"), 360, "Aerobe Fitness: Pace bei gleichem Puls")

    # ---- 5. Pace vs. Puls (alle Läufe)
    f5 = go.Figure()
    hr_runs = [r for r in runs if r["hr"]]
    if hr_runs:
        age = [(r["date"] - hr_runs[0]["date"]).days for r in hr_runs]
        f5.add_trace(go.Scatter(x=[r["hr"] for r in hr_runs], y=[r["pace"] for r in hr_runs], mode="markers",
                                marker=dict(size=10, color=age, colorscale=[[0, "#C9E8D7"], [1, "#1B6B45"]],
                                            showscale=False, line=dict(width=1, color="white")),
                                customdata=[[r["date"].strftime("%d.%m."), fmt_pace(r["pace"]), de(r["km"])] for r in hr_runs],
                                hovertemplate="%{customdata[0]}: %{customdata[2]} km, %{customdata[1]} /km bei %{x:.0f} bpm<extra></extra>",
                                name="Läufe"))
        pace_axis(f5, [r["pace"] for r in hr_runs], title_text="min/km")
        f5.update_xaxes(title_text="Ø Puls (bpm)", tickformat=None)
        f5.update_layout(hovermode="closest", showlegend=False)
        base_layout(f5, 360, "Pace vs. Puls<br><span style='font-size:12px;color:#888'>dunkel = neuer · fitter = schneller bei gleichem Puls</span>")
        f5.update_xaxes(tickformat=None)
    else:
        base_layout(empty(f5), 360, "Pace vs. Puls")

    # ---- 6. Ruhepuls & HRV
    f6 = make_subplots(specs=[[{"secondary_y": True}]])
    rw = [w for w in well if w["rhr"] or w["hrv"]]
    if rw:
        x = [w["date"] for w in rw]
        if any(w["rhr"] for w in rw):
            f6.add_trace(go.Scatter(x=x, y=[w["rhr"] for w in rw], mode="markers", name="Ruhepuls",
                                    marker=dict(color=C_RHR, size=5, opacity=0.4), hovertemplate="%{y} bpm<extra></extra>"))
            f6.add_trace(go.Scatter(x=x, y=rolling([w["rhr"] for w in rw], 7), mode="lines", name="Ruhepuls 7-Tage-Ø",
                                    line=dict(color=C_RHR, width=3), hovertemplate="Ø %{y:.1f} bpm<extra></extra>"))
        if any(w["hrv"] for w in rw):
            f6.add_trace(go.Scatter(x=x, y=rolling([w["hrv"] for w in rw], 7), mode="lines", name="HRV 7-Tage-Ø",
                                    line=dict(color=C_HRV, width=2, dash="dot"), hovertemplate="HRV %{y:.0f} ms<extra></extra>"),
                         secondary_y=True)
        f6.update_yaxes(title_text="bpm", secondary_y=False)
        f6.update_yaxes(title_text="HRV (ms)", secondary_y=True, showgrid=False, tickformat=".0f")
        base_layout(f6, 360, "Ruhepuls & HRV<br><span style='font-size:12px;color:#888'>Ruhepuls sinkt, HRV steigt = bessere Form</span>")
        fit_dates(f6, x)
    else:
        base_layout(empty(f6, "Noch keine Ruhepuls-Daten von Garmin"), 340, "Ruhepuls & HRV")

    # ---- 7. Fitness / Ermüdung / Form
    f7 = go.Figure()
    lw = [w for w in well if w["ctl"] is not None and w["atl"] is not None]
    if lw:
        x = [w["date"] for w in lw]
        f7.add_trace(go.Scatter(x=x, y=[w["ctl"] - w["atl"] for w in lw], name="Form (TSB)", fill="tozeroy",
                                line=dict(color=C_TSB, width=1), fillcolor="rgba(154,163,175,0.18)",
                                hovertemplate="Form %{y:.0f}<extra></extra>"))
        f7.add_trace(go.Scatter(x=x, y=[w["ctl"] for w in lw], name="Fitness (CTL)", line=dict(color=C_CTL, width=3),
                                hovertemplate="Fitness %{y:.0f}<extra></extra>"))
        f7.add_trace(go.Scatter(x=x, y=[w["atl"] for w in lw], name="Ermüdung (ATL)", line=dict(color=C_ATL, width=2),
                                hovertemplate="Ermüdung %{y:.0f}<extra></extra>"))
        base_layout(f7, 360, "Fitness, Ermüdung & Form<br><span style='font-size:12px;color:#888'>Fitness steigt = Grundform wächst · Form vor dem Rennen positiv</span>")
        fit_dates(f7, x)
    else:
        base_layout(empty(f7), 360, "Fitness, Ermüdung & Form")

    # ---- 8. Intensitätsverteilung pro Woche
    f8 = go.Figure()
    if runs:
        e, m, hd = ([0.0] * n_weeks for _ in range(3))
        for r in runs:
            i = week_idx(r["date"])
            if 0 <= i < n_weeks:
                a, b, c = zone_split(r, hrs)
                e[i] += a / 3600
                m[i] += b / 3600
                hd[i] += c / 3600
        last = wk + 1
        for vals, name, col in ((e, "locker (Z1–2)", C_EASY), (m, "mittel (Z3)", C_MID), (hd, "hart (Z4+)", C_HARD)):
            f8.add_trace(go.Bar(x=labels[:last], y=vals[:last], name=name, marker_color=col,
                                hovertemplate="%{y:.1f} h<extra></extra>"))
        f8.update_layout(barmode="stack", legend_traceorder="normal")
        f8.update_yaxes(title_text="Stunden")
        base_layout(f8, 340, "Intensität pro Woche (Pulszonen) – Ziel: ca. 80 % locker")
        f8.update_xaxes(type="category", tickformat=None)
    else:
        base_layout(empty(f8), 340, "Intensität pro Woche")
    sections.append(("Laufen: Umfang & Trainingsfortschritt", [f1, f2, f3, f8], ""))
    sections.append(("Laufen: Fitness & Belastung", [f4, f5, f6, f7], "grid2eq"))

    # ---- 9. Wettkampf-Prognose
    f9 = go.Figure()
    pts = []
    for w in vo2:
        pts.append((w["date"], hm_time_from_vdot(w["vo2"]), f"VO2max {w['vo2']:.0f}"))
    hard = [r for r in runs if r["km"] >= 5 and r["hr"] and r["hr"] >= 0.88 * hrs["max"]]
    riegel = [(r["date"], r["sec"] * (HM_KM / r["km"]) ** 1.06, f"aus {de(r['km'])} km in {fmt_time(r['sec'])}")
              for r in hard]
    if pts or riegel:
        if pts:
            f9.add_trace(go.Scatter(x=[p[0] for p in pts], y=[p[1] / 60 for p in pts], mode="lines",
                                    name="aus Garmin-VO2max", line=dict(color=C_CTL, width=3),
                                    customdata=[[fmt_time(p[1]), p[2]] for p in pts],
                                    hovertemplate="%{customdata[0]} (%{customdata[1]})<extra></extra>"))
        if riegel:
            f9.add_trace(go.Scatter(x=[p[0] for p in riegel], y=[p[1] / 60 for p in riegel], mode="markers",
                                    name="aus harten Läufen/Tests", marker=dict(size=10, color=C_HARD),
                                    customdata=[[fmt_time(p[1]), p[2]] for p in riegel],
                                    hovertemplate="%{customdata[0]} (%{customdata[1]})<extra></extra>"))
        xs = [p[0] for p in pts + riegel]
        for d, name, goal in RACES:
            f9.add_hline(y=goal / 60, line=dict(color="#999", dash="dash", width=1),
                         annotation_text=f"Ziel {name}: {fmt_time(goal)}", annotation_position="top left",
                         annotation_font_size=11)
        ys = [p[1] / 60 for p in pts + riegel] + [g / 60 for _, _, g in RACES]
        ticks = list(range(int(min(ys)) // 5 * 5 - 5, int(max(ys)) + 10, 5))
        f9.update_yaxes(range=[max(ys) + 4, min(ys) - 4], tickvals=ticks,
                        ticktext=[fmt_time(t * 60) for t in ticks], title_text="HM-Zeit")
        base_layout(f9, 340, "Halbmarathon-Prognose vs. Ziele (grobe Orientierung)")
        fit_dates(f9, xs)
    else:
        base_layout(empty(f9, "Prognose erscheint, sobald Garmin VO2max liefert oder ein harter Lauf/Test da ist"),
                    340, "Halbmarathon-Prognose")

    # ---- 10. Tabelle letzte Läufe
    rows = ""
    for r in reversed(runs[-12:]):
        rows += ("<tr>"
                 f"<td>{r['date']:%d.%m.}</td><td class='name'><a href='{html.escape(r['url'])}' target='_blank'>"
                 f"{html.escape(r['name'])}</a></td><td>{de(r['km'])}</td><td>{fmt_time(r['sec'])}</td>"
                 f"<td>{fmt_pace(r['pace'])}</td><td>{round(r['hr']) if r['hr'] else '–'}</td>"
                 f"<td>{round(r['hr_max']) if r['hr_max'] else '–'}</td>"
                 f"<td>{round(r['elev']) if r['elev'] is not None else '–'}</td>"
                 f"<td>{round(r['load']) if r['load'] is not None else '–'}</td></tr>")
    table = ('<div class="card tablecard"><div class="tt">Letzte Läufe</div><table class="runs"><thead><tr>'
             "<th>Datum</th><th>Lauf</th><th>km</th><th>Zeit</th><th>Pace</th><th>Ø HF</th><th>Max HF</th>"
             f"<th>Hm</th><th>Last</th></tr></thead><tbody>{rows or '<tr><td colspan=9>Noch keine Läufe</td></tr>'}"
             "</tbody></table></div>")
    sections.append(("Laufen: Wettkampf-Prognose & letzte Läufe", [f9, table], ""))
    return kpi_html, sections
