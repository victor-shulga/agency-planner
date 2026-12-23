#!/usr/bin/env python3
"""Planner: one config with sourced numbers -> yearly plan page (forecast, gap, ideas, scenarios, point A to point B, hire check).

Usage:  python3 planner-agent/build.py planner-agent/config/<who>.json [--check]
Writes: planner-agent/state/<who>.json (numbers + gaps, read by the agent)
        <config.out> (single-file dashboard, private: client names and money)

Facts of point A come from start.py, decisions (goal, offers, ideas, team) from the people.
"""
from __future__ import annotations

import csv, collections, json
import math
import re
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parent.parent
HERE = Path(__file__).resolve().parent


def avg(vals):
    v = [x for x in vals if x is not None]
    return round(sum(v) / len(v), 1) if v else None


def usd(x) -> str:
    return "$" + f"{round(x):,}".replace(",", "\u00a0")


def num(x) -> str:
    return f"{x:g}".replace(".", ",")


def pct(a, b):
    return round(a / b * 100) if a is not None and b else None


def base_active(A, churn, m, i=None):
    """Existing clients still active in month m: follows the AM forecast curve when given, else melts by churn."""
    bm = A.get("base_monthly")
    return A.get("active_clients", 0) * (bm[m if i is None else i] / bm[0] if bm else (1 - churn) ** m)  # i = month index 0..11 when m counts from 1


def scenarios(cfg, G, A, P, calls_per_client):
    """Several ways to the same year total. Each: fee mix, lifetime, extras -> new clients, calls, peak active."""
    out = []
    target = G["contracted"] + G["new_sales"]
    churn = (P.get("churn_month_pct") or 0) / 100
    delay = P.get("managed", {}).get("delay", 1)
    for sc in cfg.get("scenarios", []):
        mix = sc.get("mix", P.get("managed", {}).get("mix", []))
        fee = sum(m["fee"] * m["share"] for m in mix) / sum(m["share"] for m in mix)
        life = sc.get("lifetime", P.get("managed", {}).get("lifetime", 99))
        paid = sum(max(0, min(life, 12 - s - delay)) for s in range(12)) / 12   # deals spread evenly over the year
        extras = {k: sc.get(k, 0) for k in ("courses", "products", "audits", "base_uplift")}
        rest = target - G["contracted"] - sum(extras.values())
        n = max(0, math.ceil(rest / (fee * paid) - 1e-9))
        per_m = n / 12
        active = [base_active(A, churn, m) + per_m * sum(1 for s in range(12) if s + delay <= m < s + delay + life)
                  for m in range(12)]
        calls = math.ceil(n * calls_per_client)
        out.append(dict(sc, fee=round(fee), paid_months=round(paid, 2), clients=n, gtm=round(n * fee * paid), calls=calls,
                        calls_m=round(calls / 12, 1), peak=round(max(active), 1), over_cap=bool(P.get("cap")) and max(active) > P["cap"],
                        total=round(G["contracted"] + n * fee * paid + sum(extras.values())), base=G["contracted"], **extras))
    return out


# ---------- target mode: a client with a yearly goal and aggregated Point A (no monthly P&L) ----------

def load_report(rep: dict) -> dict:
    """Channel facts of one year from the owner's report (marketing tab): source code → leads, deals, props, won.
    The planner reads these instead of typing conversions by hand."""
    if not rep:
        return {}
    html = (ROOT / rep["file"]).read_text(encoding="utf-8")
    grab = lambda k: json.JSONDecoder().raw_decode(html, html.index('"%s": ' % k) + len(k) + 4)[0]
    by_q, by_m, out = grab("byChannel"), grab("leadsBySource"), {}
    for q, v in by_q.items():
        if q.startswith(rep["year"]):
            for kind, key in (("deals_opened", "deals"), ("proposals", "props"), ("won", "won")):
                for code, n in v.get(kind, {}).items():
                    out.setdefault(code, {"leads": 0, "deals": 0, "props": 0, "won": 0})[key] += n
    for m, v in by_m.items():
        if m.startswith(rep["year"]):
            for code, n in v.items():
                out.setdefault(code, {"leads": 0, "deals": 0, "props": 0, "won": 0})["leads"] += n
    return out


def chan_fact(c: dict, R: dict) -> dict | None:
    """Sum the report codes of one plan channel; None = the report has nothing for it."""
    codes = c.get("report", [])
    if not codes or not R:
        return None
    f = {k: sum(R.get(code, {}).get(k, 0) for code in codes) for k in ("leads", "deals", "props", "won")}
    rate = lambda a, b: round(min(a / b, 1) * 100) if b >= 3 else None  # under 3 = no rate, not 0% or 100%
    return dict(f, c2=rate(f["deals"], f["leads"]), c_prop=rate(f["props"], f["deals"]), c_win=rate(f["won"], f["props"]))


def _mi(ym): y, m = map(int, ym.split("-")); return y * 12 + m - 1
def _ym(i): return f"{i // 12}-{i % 12 + 1:02d}"

def am_forecast(dirp, year, today):
    """Monthly forecast of the year + churn cohorts, from the AM dashboard csv (fact, forecast, plan).
    Existing = fee of the last closed month per client listed in forecast.csv, melting by history survival (Kaplan-Meier
    over accounts that paid 2+ months; one-month accounts are projects, not churn).
    His «лишається» is kept only as the vtot line; his churn and cut calls apply on top."""
    D = Path(dirp)
    fact = collections.defaultdict(lambda: collections.defaultdict(float))
    course = collections.defaultdict(float)
    for r in csv.DictReader(open(D / "fact.csv", encoding="utf-8-sig")):
        if r.get("Сервіс") == "Курси":   # course streams are spikes, not clients: kept apart
            course[_mi(r["Місяць"])] += float(r["Сума"] or 0)
            continue
        fact[r["Акаунт"]][_mi(r["Місяць"])] += float(r["Сума"] or 0)
    last = _mi(today[:7]) - 1                      # last closed month
    win = range(last - 2, last + 1)
    listed = {r["Акаунт"] for r in csv.DictReader(open(D / "forecast.csv", encoding="utf-8-sig"))}
    acc = {}
    for a, mm in fact.items():
        ms = sorted(m for m, v in mm.items() if v > 0)
        if not ms: continue
        acc[a] = dict(first=ms[0], last=ms[-1], n=len(ms), age=ms[-1] - ms[0] + 1,
                      rev=mm.get(last, 0) or sum(mm.get(m, 0) for m in win) / 3,   # current fee (last closed month); 3-month avg understates a client who just grew
                       active=mm.get(last, 0) > 0 or (a in listed and any(mm.get(m, 0) > 0 for m in win)))
    # Kaplan-Meier on recurring accounts: age in months until the last payment
    rec = [x for x in acc.values() if x["n"] >= 2]
    S, s = [1.0], 1.0
    for age in range(1, 49):
        risk = sum(1 for x in rec if x["age"] >= age)
        died = sum(1 for x in rec if x["age"] == age and not x["active"])
        if risk: s *= 1 - died / risk
        S.append(s)
    surv = lambda a: S[min(a, len(S) - 1)]
    cond = lambda a0, a1: surv(a1) / surv(a0) if surv(a0) else 0
    ev = list(csv.DictReader(open(D / "forecast.csv", encoding="utf-8-sig")))
    plan = {r["Рік"]: float(r["План на місяць"]) for r in csv.DictReader(open(D / "plan.csv", encoding="utf-8-sig"))}
    y0 = int(year) * 12
    M = range(y0, y0 + 12)
    mo = [dict(m=_ym(m), base=0.0, keep=0.0, vkeep=0.0, course=0.0, new=0.0, up=0.0, dn=0.0, lost=0.0) for m in M]
    cohort = []
    for a, x in sorted(acc.items(), key=lambda kv: -kv[1]["rev"]):
        if a not in listed or x["rev"] <= 0: continue     # current clients = the list in forecast.csv
        mine = [e for e in ev if e["Акаунт"] == a]
        stays = any(e["Подія"] == "Залишається" and float(e["Ймовірність %"] or 0) >= 100 for e in mine)
        churn = [e for e in mine if e["Подія"] == "Відтік"]
        hist = [cond(x["age"], x["age"] + (m - x["last"])) for m in M]   # P(still paying) by history
        p = [1.0] * 12 if stays else hist[:]
        for e in churn:
            s0, pr = _mi(e["Старт"]), float(e["Ймовірність %"]) / 100
            p = [pi * (1 - pr) if m >= s0 else pi for pi, m in zip(p, M)]
        hp = hist[:]   # history view: what the cohort curve says, with the owner's churn calls on top
        whole = [e for e in mine if e["Подія"] == "Зменшення" and float(e["Сума на місяць"]) >= x["rev"] * .9]
        for e in whole + churn:   # a reduction by the whole fee = possible churn
            s0, pr = _mi(e["Старт"]), float(e["Ймовірність %"]) / 100
            hp = [pi * (1 - pr) if m >= s0 else pi for pi, m in zip(hp, M)]
            if e in whole: p = [pi * (1 - pr) if m >= s0 else pi for pi, m in zip(p, M)]
        for i in range(12):
            mo[i]["base"] += x["rev"]; mo[i]["act"] = mo[i].get("act", 0) + hp[i]; mo[i]["keep"] += x["rev"] * hp[i]; mo[i]["lost"] += x["rev"] * (1 - hp[i]); mo[i]["vkeep"] += x["rev"] * p[i]
        drop = next((_ym(m) for m, h in zip(M, hist) if h < .5), None)
        cohort.append(dict(acc=a, since=_ym(x["first"]), age=x["age"], rev=round(x["rev"]),
                           hist_dec=round(hist[-1] * 100), drop_hist=drop,
                           verdict="; ".join((f'можливий відтік з {e["Старт"]}, {e["Ймовірність %"]}%' if e in whole else f'скорочення −${float(e["Сума на місяць"]):,.0f}/міс з {e["Старт"]}, {e["Ймовірність %"]}%') + f': {e["Експертиза або причина"]}' for e in mine if e["Подія"] == "Зменшення") or ("лишається" if stays else ""),
                           churn_at=churn[0]["Старт"] if churn else None,
                           churn_p=float(churn[0]["Ймовірність %"]) if churn else 0,
                           p=[round(v, 3) for v in p], h=[round(v, 3) for v in hp], kept=round(sum(x["rev"] * v for v in p))))
    for e in ev:
        whole = e["Подія"] == "Зменшення" and e["Акаунт"] in acc and float(e["Сума на місяць"]) >= acc[e["Акаунт"]]["rev"] * .9
        if e["Подія"] in ("Апсел", "Зменшення") and not whole:   # a cut by the whole fee is churn, counted in p above
            s0, n, amt, pr = _mi(e["Старт"]), int(e["Місяців"]), float(e["Сума на місяць"]), float(e["Ймовірність %"]) / 100
            for i, m in enumerate(M):
                if s0 <= m < s0 + n: mo[i]["up" if e["Подія"] == "Апсел" else "dn"] += amt * pr
    # new clients at last-12-months pace, paying from the month after, melting by history
    new12 = [x for x in acc.values() if last - 11 <= x["first"] <= last]
    rate = len(new12) / 12
    first3 = lambda a: sum(fact[a].get(acc[a]["first"] + k, 0) for k in range(3)) / max(1, sum(fact[a].get(acc[a]["first"] + k, 0) > 0 for k in range(3)))   # fee over the paid ones of the first 3 months: leaving is counted by surv
    rev_new = sum(first3(a) for a, x in acc.items() if x in new12) / max(1, len(new12))
    # retainer clients among them (2+ months, $1 000+ in some month): sponsorships, bonuses and one-offs are not slots
    ret = [a for a, x in acc.items() if x in new12 and x["n"] >= 2 and max(fact[a].values()) >= 1000]
    ret_rate = len(ret) / 12
    ret_rev = sum(first3(a) for a in ret) / max(1, len(ret))
    for i in range(12):
        mo[i]["new"] = sum(rate * rev_new * surv(i - j) for j in range(i))   # signed in month j, pays from j+1
        mo[i]["act"] = round(mo[i].get("act", 0) + sum(ret_rate * surv(i - j) for j in range(i)), 1)   # slots: retainer clients only
    for i, m in enumerate(M):   # courses: the last 12 closed months repeat in the same calendar months
        mo[i]["course"] = course.get(last - 11 + (m - (last - 11)) % 12, 0)
    for r in mo:
        r.update({k: round(r[k]) for k in ("base", "keep", "vkeep", "course", "new", "up", "dn", "lost")}); r["plan"] = plan.get(str(year), 0)
        r["tot"] = r["keep"] + r["course"] + r["new"] + r["up"] - r["dn"]
        r["vtot"] = r["vkeep"] + r["course"] + r["new"] + r["up"] - r["dn"]   # if every client the owner marked «лишається» stays
    S12 = [round(surv(k), 3) for k in range(13)]
    fact12 = sum(v for mm in [*fact.values(), course] for m, v in mm.items() if last - 11 <= m <= last)
    by_year, seen = collections.Counter(), collections.defaultdict(set)
    for mm in [*fact.values(), course]:
        for m, v in mm.items():
            by_year[str(m // 12)] += v
            if v > 0: seen[str(m // 12)].add(m)
    return dict(S12=S12, fact12=round(fact12), by_year={k: round(v) for k, v in by_year.items()}, full_years=sorted(k for k, v in seen.items() if len(v) == 12), ret_rate=round(ret_rate, 2), ret_rev=round(ret_rev), ret_n=len(ret), new_n=len(new12), months=mo, course_hist={_ym(m): round(v) for m, v in sorted(course.items())}, cohort=cohort, new_rate=round(rate, 2), new_rev=round(rev_new), surv=[round(v, 3) for v in S[:25]], S48=[round(v, 4) for v in S[:49]],
                n_rec=len(rec), last_closed=_ym(last))


def levers(cfg, X, chans):
    """The owner's own ideas priced against the forecast X (am_forecast). No source -> no money in the total ('test').
    Each lever: id, name, idea (where the idea came from), type, start (YYYY-MM), src, needs, risk."""
    if not X: return []
    MO, S = X["months"], X["S12"]
    st = lambda lv: max(0, int(lv.get("start", "2027-01")[5:7]) - 1)
    sm = lambda f: sum(f(m) for m in MO)
    out = []
    for lv in cfg.get("levers", []):
        t, i0, usd, calc, add_act = lv["type"], st(lv), 0, "", [0] * 12
        if t == "new_fee":       # new clients at a floor fee with a minimum term, same pace
            f, mn, r, rv = lv["fee"], lv.get("min_months", 1), X["ret_rate"], X["ret_rev"]   # only retainer clients change; one-offs stay
            sv = lambda k: 1.0 if k <= mn else S[min(k, 12)]
            usd = sum(r * (f * sv(i - j) - rv * S[min(i - j, 12)]) for i in range(12) for j in range(i0, i))
            add_act = [sum(r * (sv(i - j) - S[min(i - j, 12)]) for j in range(i0, i)) for i in range(12)]
            calc = f'{X["ret_n"]} з {X["new_n"]} нових за 12 міс були ретейнером, {str(r).replace(".", ",")} на міс; ${f:,} замість ${rv:,} у перші місяці, мінімум {mn} міс з {lv["start"]}; решта (разові оплати) не міняється'
        elif t == "reprice_base":   # clients below the floor move to it at renewal, a share of them accept
            to, sh = lv["to"], lv["share"]
            low = [c for c in X["cohort"] if c["rev"] < to and c["acc"] not in lv.get("skip", [])]   # skip = price fixed by contract
            usd = sum((to - c["rev"]) * sh * c["h"][i] for c in low for i in range(i0, 12))
            calc = f'{len(low)} клієнтів платять менше ${to:,}, разом ${sum(c["rev"] for c in low):,}/міс; {round(sh * 100)}% переходять з {lv["start"]}, далі тануть за історією'
        elif t == "courses":     # extra streams at the average of the real big streams
            big = [v for v in X["course_hist"].values() if v >= lv.get("min_stream", 5000)]
            avg = sum(big) / len(big) if big else 0
            usd = avg * lv["streams"]
            calc = f'{lv["streams"]} потоки × ${avg:,.0f}, середнє реальних великих потоків ({", ".join(f"${v:,}" for v in big)})'
        elif t == "upsell":      # back to a past year's upsell total
            fc = sm(lambda m: m["up"])
            usd = lv["amount"] - fc
            calc = f'${lv["amount"]:,} як у {lv["year"]} мінус ${fc:,} уже в прогнозі'
        elif t == "referrals":   # one intro per active client per year, converted at the referral fact
            ch = next((c for c in chans if c.get("name") == lv["channel"]), {})
            f = ch.get("rep") or {}
            cv = (f.get("won") or 0) / f["leads"] if f.get("leads") else 0
            k = lv["intros"] / 12
            won = [sum(MO[j].get("act", 0) for j in range(i0, i + 1)) * k * cv for i in range(12)]
            sign = [won[i] - (won[i - 1] if i else 0) for i in range(12)]
            usd = sum(sign[j] * X["ret_rev"] * S[min(i - j, 12)] for i in range(12) for j in range(i))
            add_act = [sum(sign[j] * S[min(i - j, 12)] for j in range(i)) for i in range(12)]
            calc = f'{lv["intros"]} знайомство на активного клієнта на рік з {lv["start"]}; конверсія {round(cv * 100)}% як у рекомендацій 2026 ({f.get("won")} з {f.get("leads")}); ${X["ret_rev"]:,} у перші місяці, як у ретейнер-клієнтів'
        elif t == "diy_offer":   # leads that did not buy consulting get a DIY course, at the workshop's conversion
            leads = sum((c.get("rep") or {}).get("leads") or 0 for c in chans)
            lost = leads - X["ret_n"]
            usd = lost * (12 - i0) / 12 * lv["conv"] / 100 * lv["price"]
            calc = f'{lost} лідів 2026 не стали ретейнером; {lv["conv"]}% купують курс{lv.get("conv_note", "")}; ${lv["price"]:,} за курс; з {lv["start"]}'
        elif t == "test":
            calc = lv.get("ceiling", "")
        out.append(dict(lv, usd=round(usd), calc=calc, counted=t != "test" and bool(lv.get("src")), act=[round(a, 1) for a in add_act]))
    return out

def formula(X, chans, cfg, lvs, goal):
    """Profit formula as the scenario engine: new = leads/mo x conversion x check x lifetime.
    At the fact values it reproduces the forecast; hypotheses move one driver each."""
    if not X: return None
    S, MO = X["S48"], X["months"]
    leads = sum((c.get("rep") or {}).get("leads") or 0 for c in chans)
    L0 = leads / 12
    cr0 = X["ret_rate"] / L0 if L0 else 0
    life0 = sum(S[:48])
    ret_new = [sum(X["ret_rate"] * X["ret_rev"] * S[i - j] for j in range(i)) for i in range(12)]
    ret_act = [sum(X["ret_rate"] * S[i - j] for j in range(i)) for i in range(12)]
    fixed = sum(m["keep"] + m["course"] + m["up"] - m["dn"] + m["new"] for m in MO) - sum(ret_new)
    act0 = [m.get("act", 0) - a for m, a in zip(MO, ret_act)]
    keep = sum(m["keep"] for m in MO)
    base = dict(keep=round(keep), n0=round(act0[0], 1), n12=round(act0[-1], 1), chk=round(keep / sum(act0)) if sum(act0) else 0, cm=round(sum(act0), 1),
                course=round(sum(m["course"] for m in MO)), up=round(sum(m["up"] for m in MO)), dn=round(sum(m["dn"] for m in MO)),
                once=round(sum(m["new"] for m in MO) - sum(ret_new)))
    return dict(L0=round(L0, 2), cr0=round(cr0 * 100, 1), chk0=X["ret_rev"], life0=round(life0, 1), S=S, leads=leads, ret_n=X["ret_n"],
                fixed=round(fixed), act0=[round(m.get("act", 0) - a, 2) for m, a in zip(MO, ret_act)], goal=goal,
                base=base, margin=cfg.get("margin"), margin_src=cfg.get("margin_src", ""), hyps=[l for l in lvs if l.get("driver")])

def pipe(cfg, P):
    """Live deals the owner named: money in the plan year and weighted by chance (history call → client unless his own %)."""
    pc = cfg.get("pipeline")
    if not pc:
        return None
    rows = []
    for it in pc["items"]:
        p = it.get("p", P.get("pa_call_to_client", 20))
        fs = it.get("fee_start", it["start"])   # month the monthly fee starts (a one-off can come first)
        m = [(it.get("once", 0) if i + 1 == it["start"] else 0) + (it["fee"] if fs <= i + 1 < fs + it["months"] else 0) for i in range(12)]
        usd = sum(m)
        rows.append(dict(it, p=p, usd=usd, w=round(usd * p / 100), m=m))
    rows.sort(key=lambda r: -r["w"])
    return dict(asof=pc["asof"], how=pc["how"], items=rows, n=len(rows), usd=sum(r["usd"] for r in rows), w=sum(r["w"] for r in rows),
                n_w=round(sum(r["p"] for r in rows) / 100, 1))


def combos(cfg, X, lvs, cap):
    """Honest totals: forecast + chosen levers; test levers never add money. Peak = active retainer slots vs capacity."""
    if not X: return []
    L = {l["id"]: l for l in lvs}
    base, act = sum(m["tot"] for m in X["months"]), [m.get("act", 0) for m in X["months"]]
    out = []
    for c in cfg.get("combos", []):
        use = [L[i] for i in c["levers"] if i in L]
        tot = base + sum(l["usd"] for l in use if l["counted"])
        pk = max(a + sum(l["act"][i] for l in use) for i, a in enumerate(act))
        out.append(dict(c, total=round(tot), base=round(base), parts=[[l["id"], l["name"], l["usd"]] for l in use if l["counted"]],
                        peak=round(pk, 1), over_cap=bool(cap) and pk > cap))
    return out

def scope(cfg, d):
    """Full metric set «точка А → точка Б → що змінити»: business, demand gen, lead gen, sales, AM.
    Volumes of point B = the real pace when it covers the plan (same as the funnel block), else the minimum the plan needs."""
    A, G, M, T, P, C = d["A"], d["goal"], d["M"], d["tot"], d["plan_cfg"], d["channels"]
    sc = cfg.get("scope", {})
    act = dict(sc.get("act", {}))
    conv = {x["name"]: x for x in cfg.get("conversions", [])}
    known = {"Дзвінок → пропозиція": "c_prop", "Пропозиція → клієнт": "c_win", "Дзвінок → клієнт": "c2c",
             "Чек нового клієнта на місяць": "fee", "Чек нового клієнта": "fee"}
    for n, k in known.items():
        if n in conv:
            act.setdefault(k, conv[n]["act"])
    pace = T["f_deals"] >= T["deals"]
    vol = lambda c, f, n: c[f] if pace else c[n]
    tot = {k: sum(vol(c, f, n) for c in C) for k, f, n in
           (("leads", "f_leads", "replies"), ("calls", "f_calls", "calls"), ("props", "f_props", "props"), ("won", "f_deals", "deals"))}
    reps = [c["rep"] for c in C if c["rep"]]
    a_leads = sum(r["leads"] for r in reps) if reps else A.get("replies")
    rate = lambda x, y: round(x / y * 100) if x is not None and y and x <= y else None   # over 100% = the two counts come from different sources
    kinds = {"usd": usd, "n": lambda x: num(round(x)), "p": lambda x: num(round(x, 1)) + "%", "m": lambda x: num(round(x, 1)) + " міс", "d": lambda x: num(round(x)) + " дн", "x": lambda x: "×" + num(round(x, 1))}
    out = []

    def row(sec, key, name, a, b, kind="n", sa="", sb="", down=False):
        f = kinds[kind]
        diff, good = "", None
        if a is not None and b is not None:
            if kind == "p":
                x = round(b, 1) - round(a, 1)
                diff = f"{'+' if x > 0 else '−'}{num(round(abs(x), 1))} п.п." if x else "="
            else:
                x = b - a
                diff = "=" if f(a) == f(b) or a and round(abs(x) / a * 100) == 0 else f"{'+' if x > 0 else '−'}{num(round(abs(x) / a * 100))}%" if a else "нове"
            good = None if diff == "=" else (x < 0 if down else x > 0)
        out.append(dict(sec=sec, key=key, name=name, a=f(a) if a is not None else None, b=f(b) if b is not None else None,
                        sa=sa, sb=sb, diff=diff, good=good, act=act.get(key, "")))

    mon = d["monthly"]
    dec = sum(v[11] for v in mon.values())
    life_b = P["managed"].get("lifetime")
    biz, dg, lg, sl, am = "Бізнес", "Деманд ген", "Лідген", "Продажі", "Акаунт-менеджмент"
    row(biz, "rev", "Виручка за рік", A["revenue"], G["contracted"] + G["new_sales"], "usd", A["period"], "ціль")
    row(biz, "mrr", "Виручка на місяць", A.get("mrr_now") or A["revenue"] / 12, dec, "usd", "зараз" if A.get("mrr_now") else "у середньому", "у грудні")
    row(biz, "new_rev", "Нові продажі разом з курсами" if A.get("other") else "Гроші від нових клієнтів", A["new_rev"] + A.get("other", 0), M["new_total"], "usd")
    row(biz, "fee", "Чек нового клієнта на місяць", A["fee_new"], P["managed"]["fee"], "usd")
    row(biz, "life", "Лайфтайм нового клієнта", A["lifetime_all"], life_b, "m")
    row(biz, "ltv", "LTV: гроші з одного нового клієнта", A["fee_new"] * A["lifetime_all"], P["managed"]["fee"] * life_b if life_b else None, "usd", "чек × місяці")
    row(biz, "gm", "Маржа", A.get("gm"), G["margin_floor"] or None, "p", A.get("gm_note", "") if len(A.get("gm_note", "")) < 40 else "", "не нижче" if G["margin_floor"] else "")

    # unit economics: point B keeps the price of a lead and takes the leads of the plan, so CAC moves only with conversions
    cost, gm_a = cfg.get("costs", {}).get("year"), A.get("gm")
    gm_b = G["margin_floor"] or gm_a
    cpl = cost / a_leads if cost and a_leads else None
    spend = cpl * tot["leads"] if cpl else None
    div = lambda x, y: x / y if x and y else None
    cac_a, cac_b = div(cost, A["new_clients"]), div(spend, M["deals"])
    ltv_a, ltv_b = A["fee_new"] * A["lifetime_all"], P["managed"]["fee"] * life_b if life_b else None
    row(biz, "ltvcac", "LTV ÷ CAC", ltv_a * gm_a / 100 / cac_a if gm_a and cac_a else None, ltv_b * gm_b / 100 / cac_b if ltv_b and gm_b and cac_b else None, "x", "LTV × маржа")
    row(biz, "payback", "Окупність CAC", cac_a / (A["fee_new"] * gm_a / 100) if gm_a and cac_a else None, cac_b / (P["managed"]["fee"] * gm_b / 100) if gm_b and cac_b else None, "m", down=True)
    row(lg, "cpl", "CPL: ціна ліда", cpl, cpl, "usd")
    row(sl, "cpcall", "Ціна дзвінка", div(cost, A["calls"]), div(spend, tot["calls"]), "usd", down=True)
    row(sl, "cac", "CAC: ціна нового клієнта", cac_a, cac_b, "usd", down=True)
    row(sl, "cycle", "Цикл угоди", A.get("cycle_days"), A.get("cycle_days"), "d", A.get("cycle_src", ""))
    row(lg, "leads", "Ліди за рік", a_leads, tot["leads"], sb=f"мінімум під план {num(T['replies'])}" if pace else "мінімум під план")
    grp = {}
    for c in C:
        r, w = c["rep"], vol(c, "f_leads", "replies")
        if not w and not (r and r["leads"]):
            continue
        row(lg, "ch_" + c["id"], "· " + c["name"], r["leads"] if r else None, w, sa=f"клієнтів {r['won']}" if r else "",
            sb=f"клієнтів {num(round(vol(c, 'f_deals', 'deals')))}")
    if not cost and (A.get("cac") or T["budget"]):
        row(lg, "cac_paid", "Ціна залучення клієнта", A.get("cac") or None, T["budget"] / M["deals"] if T["budget"] else None, "usd", down=True)

    row(sl, "calls", "Дзвінки за рік", A["calls"], tot["calls"], sb=f"мінімум {num(T['calls'])}" if pace else "")
    row(sl, "props", "Пропозиції за рік", A.get("props"), tot["props"], sb=f"мінімум {num(T['props'])}" if pace else "")
    extra = round(tot["won"]) - M["deals"]
    row(sl, "won", "Нові клієнти за рік", A["new_clients"], M["deals"], sb=f"темп дає ще {num(extra)} понад ємність" if extra > 0 else "")
    row(sl, "c2", "Лід → дзвінок", rate(A["calls"], a_leads), rate(tot["calls"], tot["leads"]), "p")
    row(sl, "c_prop", "Дзвінок → пропозиція", rate(A.get("props"), A["calls"]), rate(tot["props"], tot["calls"]), "p")
    row(sl, "c_win", "Пропозиція → клієнт", rate(A["new_clients"], A.get("props")), rate(tot["won"], tot["props"]), "p")
    row(sl, "c2c", "Дзвінок → клієнт", rate(A["new_clients"], A["calls"]), rate(tot["won"], tot["calls"]), "p")

    row(am, "active", "Активні клієнти", A.get("active_clients"), M["active_m"][11], sb=f"пік {num(round(M['active_peak']))}")
    row(am, "keep", "Гроші від наявних клієнтів", A["existing"], G["contracted"], "usd",
        sb=f"за історією буде {usd(sum(m['keep'] for m in d['amf']['months']))}" if d.get("amf") else "")
    row(am, "churn", "Відтік на місяць", A.get("churn_month_pct"), P.get("churn_month_pct"), "p", down=True)
    row(am, "ups", "Апсели за рік" if not cfg.get("labels", {}).get("upsell") else cfg["labels"]["upsell"] + " за рік", A.get("upsell"), M["upsell"], "usd")
    for n, x in conv.items():       # conversions of the config that the set above does not have
        if n not in known:
            out.append(dict(sec=lg if n.split(":")[0] in ("Аутріч", "Рекомендація", "Контент", "Сайт") else sl, key="", name=n, a=x["a"], b=x["plan"],
                            sa=x.get("a_src", ""), sb="", diff="", good=None, act=x["act"]))
    for x in sc.get("rows", []):    # facts the plan does not compute (impressions, posts): hand-typed with a source
        out.append(dict(dict(key="", sa="", sb="", diff="", good=None, act=""), **x))
    order = [biz, dg, lg, sl, am]
    return sorted(out, key=lambda r: order.index(r["sec"])), {**tot, "pace": pace}


def people(cfg, d, tot):
    """Hours and people per function, now and in the plan, and whether to hire."""
    A, M, P, C, TM = d["A"], d["M"], d["plan_cfg"], d["channels"], cfg.get("team", {})
    Z = TM.get("zones", [])
    if not Z:
        return None
    W, H, week = P["weeks"], P["hours"], TM.get("week_h", 40)
    lim = TM.get("risk", {}).get("clients", [6, 10])[1]
    who = lambda roles: list(dict.fromkeys(n for z in Z if z.get("role") in roles for n in z["team"]))
    mk, sales, ams = who(("Head of Marketing", "Head of Outbound", "Рекомендації", "Партнерства")), who(("Head of Sales",)), who(("Head of AM",))
    h = lambda calls, props: (calls * H["call"] + props * H["proposal"]) / W
    s_now, s_plan = h(A["calls"], A.get("props") or 0), h(tot["calls"], tot["props"])
    m_plan = sum(c["h_act"] for c in C)
    m_now = sum(c["h_act"] for c, k in zip(C, P["channels"]) if not k.get("new"))
    peak, now = M["active_peak"], A.get("active_clients") or 0
    dh = TM.get("delivery_h_per_client")
    per = min(lim, week / dh) if dh else lim      # clients one person can hold: the limit or their hours
    need = math.ceil(round(peak) / per - 1e-9)
    over = next((i for i, a in enumerate(M["active_m"]) if round(a) > per * len(ams)), None) if ams else 0
    hire_am = max(0, need - len(ams))
    f1 = lambda x: num(round(x, 1))
    unk = d["nomin"]
    easy = TM.get("risk", {}).get("clients", [6, 10])[0]
    cl = lambda n: f"{n} " + ("клієнт" if n % 10 == 1 and n % 100 != 11 else "клієнти" if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14) else "клієнтів")
    rows = []
    for name, ppl, a, b, vol in (("Маркетинг і лідген", mk, m_now, m_plan, "за темпом каналів"),
                                 ("Продажі", sales, s_now, s_plan, f"за рік дзвінків: {num(round(tot['calls']))}, пропозицій: {num(round(tot['props']))}")):
        n = math.ceil(b / week - 1e-9) if b else 0
        if ppl is mk and unk:
            vol += "; не міряли: " + ", ".join(unk)
        none = ppl is mk and unk and not b
        rows.append(dict(name=name, who=ppl, a=None if none else f1(a), b=None if none else f1(b), vol=vol, need=max(1, n), have=len(ppl), hire=max(0, n - len(ppl))))
    rows.append(dict(name="Робота з клієнтами", who=ams, a=f1(now * dh) if dh else None, b=f1(peak * dh) if dh else None,
                     vol=f"{cl(now)} зараз, {round(peak)} на піку; до {int(per)} на людину", need=need, have=len(ams), hire=hire_am))
    # the same people do several functions: hours per person over all of them
    load = collections.defaultdict(float)
    for ppl, b in ((mk, m_plan), (sales, s_plan), (ams, peak * dh if dh else 0)):
        for n in ppl:
            load[n] += b / len(ppl)
    top = max(load, key=load.get) if load else ""
    MN = ["січня", "лютого", "березня", "квітня", "травня", "червня", "липня", "серпня", "вересня", "жовтня", "листопада", "грудня"]
    lims = (f"на одного йде {f1(dh)} год на тиждень, тож людина веде до {int(per)}" if dh and week / dh < lim
            else f"ліміт {lim} на людину")
    if hire_am:
        ans = f"Донайняти {hire_am} на роботу з клієнтами" + (f", потрібно з {MN[over]}" if over is not None else "")
        why = f"Якщо ціль закривати новими клієнтами, на піку буде {cl(round(peak))}; {lims}, зараз з клієнтами працює {len(ams)}."
    else:
        ans, why = "Донаймати нікого не треба", f"Якщо ціль закривати новими клієнтами, на піку буде {cl(round(peak))}; {lims}, людей {len(ams)}."
        if ams and not dh and (soft := math.ceil(round(peak) / easy - 1e-9)) > len(ams):
            ans = "Донаймати не обов'язково, але запасу немає"
            why += f" За комфортних {easy} на людину треба {soft}."
    if any(r["hire"] for r in rows[:2]):
        ans += "; " + ", ".join(f"{r['name'].lower()}: ще {r['hire']}" for r in rows[:2] if r["hire"])
    else:
        why += f" Маркетинг, лідген і продажі разом {f1(m_plan + s_plan)} год на тиждень" + (" без каналів, де хвилини не міряли" if unk else "") + ", на них наймати не треба."
    tail = ""
    if ams and not dh:
        own = max(load.get(n, 0) for n in ams)
        room = (week - own) / (round(peak) / len(ams))
        tail = (f"Скільки годин іде на одного клієнта, не записано. Межа така: після маркетингу й продажів лишається {f1(week - own)} год на тиждень, "
                f"тобто {f1(room)} год на клієнта на піку. " + ("Якщо виходить менше, пік можна пройти без найму." if hire_am else "Якщо виходить більше, людина потрібна."))
    return dict(rows=rows, answer=ans, why=why, tail=tail, hire=hire_am + sum(r["hire"] for r in rows[:2]), week=week, top=top, top_h=f1(load[top]) if top else "")


def goal_analysis(cfg, d, target):
    """How hard a goal is, on the same base as the forecast: new-client money is linear in volume, so everything
    the funnel does scales by k = (goal - fixed) / new-client money at last year's pace. Verdict = forecast and chosen ideas, no invented thresholds."""
    F, X, A, C, P = d["formula"], d["amf"], d["A"], d["channels"], d["plan_cfg"]
    if not F:
        return None
    MO, W = X["months"], P["weeks"]
    fc = sum(m["tot"] for m in MO)
    new = fc - F["fixed"]
    k = max(0, (target - F["fixed"]) / new) if new > 0 else None
    best = next((c for c in d["combos"] if c.get("chosen")), None)
    cap = P.get("cap")
    if target <= fc:
        verdict = "Реально"
    elif best and best["total"] >= target * .95 and not best["over_cap"]:
        verdict = "Важко"
    else:
        verdict = "Дуже важко"
    fy = X["full_years"]
    g = [X["by_year"][b] / X["by_year"][a] - 1 for a, b in zip(fy, fy[1:]) if int(b) - int(a) == 1 and X["by_year"][a]]
    grow = max(g) if g else None
    years = math.ceil(math.log(target / A["revenue"]) / math.log(1 + grow) - 1e-9) if grow and grow > 0 and target > A["revenue"] else None
    co, rows, acts = cfg.get("costs", {}), [], []
    lead0 = F["leads"]
    if k is not None:
        for key, name, a, plan in (("leads", "Ліди", lead0, d["tot"]["replies"]), ("calls", "Дзвінки", A["calls"], d["tot"]["calls"]),
                                   ("props", "Пропозиції", A.get("props"), d["tot"]["props"]), ("won", "Нові клієнти", F["ret_n"], d["M"]["deals"])):
            if a:
                rows.append(dict(key=key, name=name, a=a, b=math.ceil(a * k - 1e-9), plan=round(plan)))
        acts = [dict(name=c["short"] or c["name"], action=c["action"], a=round(c["f_act"]), b=math.ceil(c["f_act"] * k - 1e-9))
                for c in C if c["f_leads"] > 0 and c["f_act"] and not c["name"].startswith("Інше")]
    peak = max(a0 + (k or 0) * (m.get("act", 0) - a0) for a0, m in zip(F["act0"], MO))
    ams = max(1, len({n for z in cfg.get("team", {}).get("zones", []) if z.get("role") == "Head of AM" for n in z["team"]}))
    need = max(ams, math.ceil(round(peak) / (cap / ams) - 1e-9)) if cap else None
    yc = co.get("year")
    return dict(goal=round(target), verdict=verdict, x=round(target / A["revenue"], 1), k=round(k, 2) if k is not None else None, forecast=round(fc),
                ideas=best["total"] if best else None, grow=round(grow * 100) if grow is not None else None, years=years, rows=rows, acts=acts,
                peak=round(peak), peak0=A.get("active_clients"), cap=cap, ams=ams, need=need,
                fee_at_cap=round(target / 12 / cap) if cap else None, fee0=round((A.get("mrr_now") or 0) / A["active_clients"]) if A.get("active_clients") else None,
                cost=yc, cost_goal=round(yc * k) if yc and k is not None else None, cpl=round(yc / lead0) if yc and lead0 else None, cost_src=co.get("src", ""),
                hire_n=need - ams if need else None, hire_cost=round((need - ams) * co["hire_month"] * 12) if need and co.get("hire_month") else None)


def goals(cfg, d):
    """The plan goal and the next two round numbers above it, so the owner sees what a bigger wish costs."""
    G = d["goal"]
    g = G["contracted"] + G["new_sales"]
    up = [m * 10 ** e for e in range(4, 9) for m in (1, 2, 3, 5)]
    out = [goal_analysis(cfg, d, t) for t in [g] + [x for x in up if x >= g * 1.3][:2]]
    return out if out[0] else []


def decompose(cfg, d):
    """Plan totals split into months (whole clients, months add up to the year) and channels."""
    M, T, W, A = d["M"], d["tot"], d["plan_cfg"]["weeks"], d["A"]
    money = [round(sum(v[i] for v in d["monthly"].values())) for i in range(12)]
    # shortcut: clients are spread evenly over the year, use sign months here if a plan ever has more than two fixed-date deals
    split = lambda n: [round(n * (i + 1) / 12) - round(n * i / 12) for i in range(12)]
    n = {"won": M["deals"], "props": round(T["props"]), "calls": round(T["calls"]), "leads": round(T["replies"])}
    mon = {q: split(v) for q, v in n.items()}
    ch = [dict(name=c["name"], action=c["action"], leads=c["replies"], calls=c["calls"], props=c["props"], won=c["deals"], money=c["money"],
               act=c["actions"], pace=round(c["f_act"])) for c in d["channels"] if c["deals"]]
    return dict(money=money, year=sum(money), n=n, mon=mon, weeks=W, ch=ch, other=[["Наявні клієнти", sum(d["monthly"]["contracted"])], ["Інші офери й апсели", round(M["upsell"] + M["mane"])]],
                cost=cfg.get("costs", {}).get("year"), cost_src=cfg.get("costs", {}).get("src", ""))


def build_target(cfg: dict) -> dict:
    """Back-solve a sales goal into deals, proposals, calls and actions per channel.

    All facts come from cfg.point_a (each block names its source), all assumptions from cfg.plan.
    """
    G, A, P = cfg["goal"], cfg["point_a"], cfg["plan"]
    fs, mg = P["fs"], P["managed"]
    MO = range(1, 13)

    def fs_row(sm, team=True):          # one FS logo signed in month sm: sprint, then the team
        row = [0.0] * 12
        for m in MO:
            if sm <= m < sm + fs["sprint_months"]:
                row[m - 1] = fs["sprint_fee"]
            elif team and m >= sm + fs["sprint_months"]:
                row[m - 1] = fs["team_fee"]
        return row

    fs_rows = [fs_row(m) for m in fs["sign_months"][:G["fs_logos"]]]
    fs_m = [sum(r[i] for r in fs_rows) for i in range(12)]
    fs_total = sum(fs_m)
    fs_no_team = sum(sum(fs_row(m, False)) for m in fs["sign_months"][:G["fs_logos"]])
    up_m = [P["upsell"]["monthly"]] * 12
    mane_m = [P["mane"]["monthly"]] * 12

    # managed teams signed evenly Jan..Dec, first payment `delay` months after signing
    life = mg.get("lifetime", 99)       # months a new client keeps paying; 99 = through year end
    paid_months = sum(min(life, max(0, 12 - s - mg["delay"] + 1)) for s in MO) / 12
    per_deal = mg["fee"] * paid_months
    rest = G["new_sales"] - fs_total - sum(up_m) - sum(mane_m)
    managed_deals = max(0, -(-rest // per_deal))            # ceil
    mg_m = [mg["fee"] * managed_deals / 12 * sum(1 for s in MO if s + mg["delay"] <= m < s + mg["delay"] + life) for m in MO]
    managed_total = sum(mg_m)
    deals_no_visa = max(0, -(-rest // (A.get("fee_new_no_visa", mg["fee"]) * paid_months)))
    deals = G["fs_logos"] + managed_deals

    # bookings view: same deals counted at 12 months of contract value
    tcv = G["fs_logos"] * (fs["sprint_fee"] * fs["sprint_months"] + fs["team_fee"] * (12 - fs["sprint_months"])) \
        + managed_deals * mg["fee"] * 12
    deals_if_bookings = G["fs_logos"] + max(0, -(-(G["new_sales"] - G["fs_logos"] * (fs["sprint_fee"] * fs["sprint_months"] + fs["team_fee"] * (12 - fs["sprint_months"]))) // (mg["fee"] * 12)))

    base_churn = P.get("churn_month_pct", 0) / 100
    contracted_m = (A["base_monthly"] if A.get("base_monthly") else  # base from the AM dashboard forecast, month by month
                    [A["mrr_now"] * (1 - base_churn) ** m for m in MO] if A.get("mrr_now") and base_churn  # base melts by churn
                    else [G["contracted"] / 12] * 12)
    new_m = [fs_m[i] + mg_m[i] + up_m[i] + mane_m[i] for i in range(12)]
    recurring_new = managed_total + sum(up_m) + sum(mane_m) + sum(x for r in fs_rows for x in r if x == fs["team_fee"])
    dec_mrr_new = mg_m[11] + up_m[11] + mane_m[11] + sum(r[11] for r in fs_rows if r[11] == fs["team_fee"])

    # funnel per channel, backwards
    chans, tot = [], {"deals": 0, "props": 0, "calls": 0, "replies": 0, "budget": 0, "hours_w": 0, "f_leads": 0, "f_calls": 0, "f_props": 0, "f_deals": 0}
    W = P["weeks"]
    # whole clients per channel: largest remainder over shares, sum == deals
    raw = [deals * c["share"] / 100 for c in P["channels"]]
    ints = [int(x) for x in raw]
    for i in sorted(range(len(raw)), key=lambda i: -(raw[i] - ints[i]))[:int(deals) - sum(ints)]:
        ints[i] += 1
    assert sum(ints) == deals
    up = lambda x: math.ceil(x - 1e-9)
    mg_per = managed_total / managed_deals if managed_deals else 0
    pinned = sorted(m for c in P["channels"] for m in c.get("fs_sign", []))
    assert not pinned or pinned == sorted(fs["sign_months"][:G["fs_logos"]]), "fs_sign months must match plan.fs.sign_months"
    REP = load_report(P.get("report"))
    nomin = [c["name"] for c in P["channels"] if c["min_action"] is None]   # nobody knows the minutes: said on the page, never shown as 0 hours
    for c, d in zip(P["channels"], ints):
        c["min_action"] = c["min_action"] or 0
        props = up(d / (c["c_win"] / 100))
        # each step from the clients, not from the rounded step below: chained ceils inflated actions ~10%
        calls = up(d / (c["c_win"] / 100) / (c["c_prop"] / 100))
        replies = up(d / (c["c_win"] / 100) / (c["c_prop"] / 100) / (c["c2"] / 100))
        actions = up(d / (c["c_win"] / 100) / (c["c_prop"] / 100) / (c["c2"] / 100) / (c["c1"] / 100))
        budget = d * c["cac"]
        work = max(actions, c.get("pace_per_week", 0) * W, c.get("pace_year") or 0)  # hours follow the real posting pace, not only the minimum the plan needs
        hours_w = (work * c["min_action"] / 60 + calls * P["hours"]["call"] + props * P["hours"]["proposal"]) / W + c.get("fixed_h", 0)
        row = {"id": c["id"], "name": c["name"], "group": c.get("group", ""), "role": c.get("role", ""), "action": c["action"], "deals": d, "props": props,
               "calls": calls, "replies": replies, "actions": actions, "c1": c["c1"], "c2": c["c2"],
               "c_prop": c["c_prop"], "c_win": c["c_win"],
               "actions_w": round(actions / W, 1), "c2c": round(c["c_prop"] * c["c_win"] / 100, 1),
               "budget": round(budget), "hours_w": round(hours_w, 1), "fact": c["fact"], "assumed": c["assumed"]}
        fsm = c.get("fs_sign", [])
        assert len(fsm) <= d, f"{c['id']}: more FS logos than clients"
        # money = own FS rows (sprint, then team) + the rest as average managed team
        row["h_act"] = round(work * c["min_action"] / 60 / W + c.get("fixed_h", 0), 2)  # channel owner
        row["h_sales"] = round((calls * P["hours"]["call"] + props * P["hours"]["proposal"]) / W, 2)  # Head of Sales
        row["work_m"] = round(work / 12, 1) if c["min_action"] else 0
        # forward: what the real pace brings (actions a year × conversions), next to what the deals need (backward above)
        py = c.get("pace_year") or (c.get("pace_per_week", 0) * W)
        fl = py * c["c1"] / 100 if c.get("count_leads", bool(c.get("fact_src") or c.get("bench_src") or chan_fact(c, REP))) else 0  # no data and no benchmark → 0 until the source is connected
        row.update(f_act=round(py), f_leads=round(fl, 1), f_calls=round(fl * c["c2"] / 100, 1),
                   f_props=round(fl * c["c2"] * c["c_prop"] / 1e4, 1), f_deals=round(fl * c["c2"] * c["c_prop"] * c["c_win"] / 1e6, 1))  # actions a month in the real pace, for the roles table
        row["rep"] = chan_fact(c, REP)
        row["ask"] = c.get("ask", "")       # what to connect / whom to ask; shown red on the page
        row["targets"] = c.get("targets", {})
        row["fact_src"], row["bench_src"] = c.get("fact_src", ""), c.get("bench_src", "")
        row["pace_src"] = c.get("pace_src", "")
        row.update(short=c.get("short", ""), fs=len(fsm), fs_sign=fsm, fs_why=c.get("fs_why", ""), top=c.get("top", {}),
                   money=round(sum(sum(fs_row(m)) for m in fsm) + (d - len(fsm)) * mg_per))
        chans.append(row)
        for k in ("deals", "props", "calls", "replies", "budget", "hours_w", "f_leads", "f_calls", "f_props", "f_deals"):
            tot[k] += row[k]
    tot = {k: round(v, 1) for k, v in tot.items()}
    calls_at_fact = round(deals / (P["pa_call_to_client"] / 100))

    floor = G["margin_floor"] / 100
    M = {
        "fs_total": round(fs_total), "fs_no_team": round(fs_no_team), "fs_rows": fs_rows,
        "managed_deals": int(managed_deals), "managed_total": round(managed_total), "per_deal": round(per_deal),
        "paid_months": round(paid_months, 1), "deals_no_visa": int(deals_no_visa), "deals": int(deals),
        "upsell": sum(up_m), "mane": sum(mane_m), "new_total": round(sum(new_m)),
        "tcv": round(tcv), "deals_if_bookings": int(deals_if_bookings),
        "year_total": round(G["contracted"] + sum(new_m)), "recurring_new": round(recurring_new),
        "dec_mrr_new": round(dec_mrr_new), "calls_at_fact": calls_at_fact,
        "gp_floor": round(sum(new_m) * floor), "gp_gm": round(sum(new_m) * A.get("gm", 0) / 100),
        "max_cost_team": round(fs["team_fee"] * (1 - floor)), "max_cost_managed": round(mg["fee"] * (1 - floor)),
        "cac_payback_m": round(A["cac"] / (mg["fee"] * A["gm"] / 100), 1) if A.get("gm") and A.get("cac") else None,
    }
    monthly = {"contracted": [round(x) for x in contracted_m], "fs": [round(x) for x in fs_m],
               "managed": [round(x) for x in mg_m], "upsell": up_m, "mane": mane_m}

    # actives by month: today's clients leave at the base churn, new ones stay `life` months
    churn = P.get("churn_month_pct", 0) / 100
    act_m = [round(base_active(A, churn, m, m - 1) + managed_deals / 12 * sum(1 for s in MO if s <= m < s + life), 1) for m in MO]
    M["active_m"], M["active_peak"] = act_m, max(act_m)
    # revenue by offer: explicit list in cfg (share of a money stream, or a fixed sum)
    src = {"fs_team": fs_total - fs_no_team, "fs_sprint": fs_no_team, "managed": managed_total, "upsell": sum(up_m), "mane": sum(mane_m), "none": 0}
    M["offers_ab"] = P.get("offers_ab", [])   # optional: point A vs point B by offer, money per year
    M["offers"] = [{"name": o["name"], "note": o.get("note", ""), "group": o.get("group", ""), "rows": o.get("rows", []), "usd": round(src[o.get("from", "none")] * o.get("share", 1) + o.get("usd", 0))}
                   for o in P.get("offers", [])]
    g = []

    def add(zone, sev, what, fact, act):
        g.append({"zone": zone, "sev": sev, "what": what, "fact": fact, "act": act})

    pa_calls_y = A["calls"]
    if calls_at_fact > pa_calls_y:
        add("sales", 0, "План тримається на конверсії дзвінка, якої ще не було" if deals / tot["calls"] * 100 > P["pa_call_to_client"]
            else f"Дзвінків треба більше, ніж було: {round(tot['calls'])} проти {pa_calls_y}",
            f"у плані дзвінок → клієнт у середньому {pct(deals, tot['calls'])}%, у точці А {P['pa_call_to_client']}% ({A['new_clients']} з {A['calls']}); "
            f"при факті дзвінків треба {calls_at_fact}, а не {round(tot['calls'])}",
            "Розбір 10 останніх програних дзвінків і платний аудит як наступний крок після кожного дзвінка")
    if G.get("case_right") and G["fs_logos"]:
        cases = "; ".join(f"{ch['name']}: підпис {m:02d}.{G['year']}, кейс до {m + fs['sprint_months'] + 3:02d}.{G['year']}"
                          for ch, m in sorted(((ch, m) for ch in chans for m in ch["fs_sign"]), key=lambda x: x[1]) if m + fs["sprint_months"] + 3 <= 12)
        add("revtype", 1, "Право на кейс ніде не закріплене",
            f"ціль = 2 FS-логотипи з правом на кейс; у пропозиціях і драбині оферів, які я бачив, такої умови немає. План: {cases}",
            "Пункт у договорі FS до підпису: право назвати клієнта і опублікувати кейс з цифрами через 3 міс роботи команди; відповідальний за кейс з боку " + cfg["name"])
    li = next((c for c in chans if c["id"] == "li_out"), None)
    if li and li["deals"] >= 1 and A.get("li") and A["li"]["clients"] == 0:
        add("leadgen", 0, "Аутріч у плані дає клієнтів, у факті LinkedIn не дав жодного",
            f"клієнтів з аутрічу у плані: {num(li['deals'])}; LinkedIn {A['li']['period']}: {A['li']['calls']} дзвінків → {A['li']['clients']} клієнтів",
            "До березня мірило аутрічу = дзвінки, що закінчились платним аудитом; обсяг не збільшувати, поки це 0")
    if managed_deals and "fee_new_no_visa" in A and deals_no_visa >= managed_deals * 1.5:
        add("biz", 0, "Чек нового клієнта узятий " + A.get("fee_new_from", "з найбільшого клієнта"),
            f"{usd(A['fee_new'])} на клієнто-місяць дає {int(managed_deals)} угод; без нього ({usd(A['fee_new_no_visa'])}) треба {int(deals_no_visa)}",
            "Мінімальна команда в пропозиції від $10 000 на місяць; менші запити вести в аудит або Tier 3")
    if G["fs_logos"] and fs_total > G["new_sales"] * 0.4:
        add("revtype", 0, "Половина нових грошей стоїть на двох FS-логотипах",
            f"2 логотипи = {usd(fs_total)} лише якщо обидва після спринту беруть команду {usd(fs['team_fee'])}/міс; без команди {usd(fs_no_team)}",
            "Перший FS-логотип підписати до кінця березня; якщо до 30.04 немає, managed teams +" +
            str(int(-(-(fs_total - fs_no_team) // per_deal))) + " угод")
    if A.get("sm_plan") and tot["budget"] > A["sm_plan"]:
        add("leadgen", 0, "Бюджету на продажі й маркетинг не вистачає",
            f"під {int(deals)} угод треба {usd(tot['budget'])} за цінами залучення каналів, у фінплані {usd(A['sm_plan'])}",
            "Або бюджет під план, або більше угод з рекомендацій, де залучення втричі дешевше")
    ref = next((c for c in chans if c["id"] == "ref"), None)
    if ref and ref["deals"] > A["new_clients"] * 0.5:
        add("leadgen", 1, "Рекомендації несуть половину плану без системи",
            f"клієнтів з рекомендацій у плані: {num(ref['deals'])}, у точці А {A['new_clients']}, обліку запитів немає",
            "Список: кого просимо і коли, 2 запити на тиждень, облік у CRM")
    if A.get("base_unsigned"):
        add("am", 0, "База 2027 тримається на непідписаних договорах",
            f"без підпису {usd(A['base_unsigned'])} з {usd(A['base_2027'])}{A.get('base_unsigned_who', '')}",
            "Дата підпису кожного з відповідальним; до підпису рахувати з імовірністю")
    if P.get("cap") and M["active_peak"] > P["cap"]:
        add("am", 0, "План не влазить у вашу ємність",
            f"активних клієнтів на піку {num(M['active_peak'])}, ємність {P['cap']}; новий клієнт у середньому платить {life} міс",
            "Або дорожчий рівень замість дешевого, або люди й агенти, які забирають частину роботи з клієнтом")
    # channels with a known weekly pace: plan vs what the owner actually does, and where the shortfall goes
    def at_cap(cc):
        return cc["cap_per_week"] * W * cc["c1"] / 100 * cc["c2"] / 100 * cc["c_prop"] / 100 * cc["c_win"] / 100
    room = [(cc["name"], at_cap(cc) - c["deals"]) for cc, c in zip(P["channels"], chans)
            if cc.get("cap_per_week") and at_cap(cc) - c["deals"] >= 0.5]   # same pace already gives more than planned
    best = max(chans, key=lambda c: c["deals"] / c["calls"] if c["calls"] else 0)
    for cc, c in zip(P["channels"], chans):
        cap = cc.get("cap_per_week")
        if not cap or c["actions"] <= cap * W * 1.1:   # 10% tolerance: assumptions are not that precise
            continue
        got = at_cap(cc)
        short = c["deals"] - math.floor(got)
        need_prop = min(100, round(cc["c_prop"] * c["actions"] / (cap * W)))
        move = "; ".join(f"«{n}» при вашому темпі дає ще {num(round(r, 1))}" for n, r in room) or \
            f"«{best['name']}», де дзвінок → клієнт {pct(best['deals'], best['calls'])}%"
        add("leadgen", 0, f"{c['name']}: план просить {num(round(c['actions'] / W, 1))} на тиждень, ви робите {cap}",
            f"при {cap} на тиждень канал дає {num(round(got, 1))} клієнта замість {c['deals']}; дзвінок → пропозиція тут {cc['c_prop']}%",
            f"Темп не піднімати. Два шляхи, можна разом: дзвінок → пропозиція до {need_prop}% (кваліфікація до дзвінка), "
            f"тоді {cap} на тиждень вистачить; або {short} клієнтів перекласти: {move}")
    for c in cfg.get("conflicts", []):
        add(c["zone"], 1, c["what"], f"{c['a']} і {c['b']}", c["act"])
    for u in cfg.get("untracked", []):
        add(u["zone"], 1, u["what"], u["why"], u["act"])

    zones = ["biz", "revtype", "sales", "am", "leadgen", "pointa", "cohorts"]
    score = {z: (0 if any(x["zone"] == z and x["sev"] == 0 for x in g) else 1 if any(x["zone"] == z for x in g) else 2)
             for z in zones}
    fill = {"deals": int(deals), "new": usd(sum(new_m)), "fs": usd(fs_total), "fs_no_team": usd(fs_no_team),
            "calls_gap": calls_at_fact - round(tot["calls"]), "budget": usd(tot["budget"]),
            "deals_b": int(deals_if_bookings), "c2c": pct(deals, tot["calls"]), "mane_one": usd(per_deal / 9)}
    qs = [dict(q, why=q["why"].format(**fill), suggest=q["suggest"].format(**fill)) for q in cfg.get("questions", [])]
    res = {"mode": "target", "name": cfg["name"], "brand": cfg.get("brand", {}), "data_date": cfg["data_date"],
            "src_note": cfg.get("src_note", ""), "goal": G, "A": A, "plan_cfg": P, "M": M, "monthly": monthly,
            "channels": chans, "tot": tot, "gaps": g, "score": score, "questions": qs,
            "conversions": [dict(x, plan=x["plan"].format(**fill)) for x in cfg.get("conversions", [])],
            "ideas": cfg.get("ideas", []), "labels": cfg.get("labels", {}), "notes": cfg.get("notes", {}), "pa_rows": cfg.get("point_a_rows", []), "team": cfg.get("team", {}), "stoplist": cfg.get("stoplist", []), "checkpoints": cfg.get("checkpoints", []), "action_plan": cfg.get("action_plan", []),
            "scenarios": scenarios(cfg, G, A, P, tot["calls"] / deals if deals else 0),
            "amf": (amf := am_forecast(HERE.parent / P["am_data"], G["year"], cfg["data_date"]) if P.get("am_data") else None),
            "levers": (lvs := levers(cfg, amf, chans)), "combos": combos(cfg, amf, lvs, P.get("cap")), "formula": formula(amf, chans, cfg, lvs, G["contracted"] + G["new_sales"]), "owner_call": cfg.get("owner_call", ""), "pipe": pipe(cfg, P)}
    res["scope"], vols = scope(cfg, res)
    res["nomin"] = nomin
    res["people"] = people(cfg, res, vols)
    res["goals"], res["dec"] = goals(cfg, res), decompose(cfg, res)
    return res


def check_target(d: dict) -> None:
    M, G = d["M"], d["goal"]
    parts = M["fs_total"] + M["managed_total"] + M["upsell"] + M["mane"]
    assert abs(parts - M["new_total"]) <= 2, (parts, M["new_total"])
    assert G["new_sales"] <= M["new_total"] < G["new_sales"] + M["per_deal"] + 1, "plan does not land on the goal"
    assert abs(sum(sum(v) for v in d["monthly"].values()) - M["year_total"]) <= 12, "months != year"
    assert all(0 < c["c_win"] <= 100 and 0 < c["c_prop"] <= 100 for c in d["plan_cfg"]["channels"])
    assert sum(c["share"] for c in d["plan_cfg"]["channels"]) == 100, "channel shares != 100"
    assert all(g["sev"] in (0, 1) and g["act"] for g in d["gaps"])
    # every conversion is the owner's fact, a target he named, or an open ask: never a silent guess
    bad = []
    for c in d["channels"]:
        f = c["rep"]
        if f is None and not (c["ask"] or c["fact_src"] or c["bench_src"]):
            bad.append(f"{c['id']}: no source: give report codes, fact_src (where the hand-typed fact comes from), bench_src (whose benchmark) or ask (what to connect)")
        cc = next(x for x in d["plan_cfg"]["channels"] if x["id"] == c["id"])
        # action → lead is often 1-2%, so the distance is relative here; under 3 leads there is nothing to compare with
        if f and (f.get("leads") or 0) >= 3 and c["f_act"] and cc.get("count_leads", True) and "c1" not in c["targets"]:
            real = f["leads"] / c["f_act"] * 100
            if not 0.7 <= c["c1"] / real <= 1.3:
                bad.append(f"{c['id']}.c1={c['c1']} but the CRM has {f['leads']} leads from {c['f_act']} actions = {real:.2f}%: use the fact or add targets.c1 with who decided")
        for k in ("c2", "c_prop", "c_win"):
            if f and f[k] is not None and abs(c[k] - f[k]) > 10 and k not in c["targets"]:
                bad.append(f"{c['id']}.{k}={c[k]} but report fact {f[k]}%: use the fact or add targets.{k} with who decided")
    # forecast below the goal = the planner must say how to close the gap, with the owner's own ideas, each sourced
    X = d.get("amf")
    if not X and not d["plan_cfg"].get("forecast_ask"):   # without a forecast the planner cannot say how far the plan is
        bad.append("no forecast: set plan.am_data (P&L by month per client) or plan.forecast_ask (what to get from the owner)")
    A = d["A"]
    # point A = the last 12 closed months, or the calendar year in point_a.year; pnl_gap = rows the P&L's own Total misses
    real = X and (X["by_year"].get(A["year"], 0) if A.get("year") else X["fact12"]) - A.get("pnl_gap", 0)
    if X and abs(A["revenue"] - real) > 1:   # typed totals go stale when the P&L is edited later
        bad.append(f"point_a.revenue={A['revenue']:,} but the P&L has {real:,} for {A.get('year') or 'the last 12 closed months'}: update point A")
    if abs(A["existing"] + A["new_rev"] + A.get("other", 0) - A["revenue"]) > 2:
        bad.append(f"point A does not add up: existing {A['existing']:,} + new {A['new_rev']:,} + other {A.get('other', 0):,} != revenue {A['revenue']:,}")
    if X:
        fc, goal = sum(m["tot"] for m in X["months"]), G["contracted"] + G["new_sales"]
        if fc < goal:
            if not d.get("levers"): bad.append(f"forecast ${fc:,.0f} < goal ${goal:,.0f} and no levers: add the owner's ideas (Notion, calls) as levers")
            for l in d.get("levers", []):
                if l["type"] != "test" and not (l.get("src") and l.get("calc")): bad.append(f"lever {l['id']}: money without a source")
                if not (l.get("needs") and l.get("idea")): bad.append(f"lever {l['id']}: say where the idea came from (idea) and what it needs from the owner (needs)")
                if not l.get("risk"): bad.append(f"lever {l['id']}: no risk: ask the owner what can go wrong")
            if not any(c.get("chosen") for c in d.get("combos", [])): bad.append("no chosen combo: the planner must propose one way to the goal")
    if X and not d["plan_cfg"].get("cap"):
        bad.append("plan.cap: ask the owner how many clients they can serve at once")
    E = d["dec"]
    assert all(sum(E["mon"][q]) == E["n"][q] for q in E["n"]) and sum(E["money"]) == E["year"], "months of the decomposition != year"
    if E["cost"] and not E["cost_src"]:
        bad.append("costs.year without costs.src: say where the spend comes from")
    if d["goals"]:
        g0 = d["goals"][0]
        same = goal_analysis({}, d, g0["forecast"])
        assert same["k"] is None or abs(same["k"] - 1) < .02, "goal analysis is not on the base of the forecast"
        assert goal_analysis({}, d, 5 * max(d["A"]["revenue"], g0["forecast"], g0["ideas"] or 0))["verdict"] == "Дуже важко"
    have = {r["sec"] for r in d["scope"]}
    for s in ("Бізнес", "Деманд ген", "Лідген", "Продажі", "Акаунт-менеджмент"):
        if s not in have: bad.append(f"scope: no metric in «{s}»: add scope.rows with a fact and its source, or a=null (не міряли)")
    assert not bad, "\n".join(bad)
    ids = [c["id"] for c in d["channels"] if c["group"] not in ("inbound", "outbound") and c["id"] != "ref"]
    assert not ids, f"channels {ids}: group must be inbound or outbound (referrals: id ref), else their money is missing in the goal tree"
    print("check ok:", len(d["gaps"]), "gaps,", M["deals"], "deals,", "new", M["new_total"])


def render(data: dict, out: Path) -> None:
    tpl = (HERE / "template_target.html").read_text(encoding="utf-8")
    shared = {n: (ROOT / "_shared" / f"{n}.html").read_text(encoding="utf-8")
              for n in ("info-tips", "mobile-guard", "table-cards")}
    if data.get("mode") == "target":
        br = data.get("brand", {})
        tpl = tpl.replace("/*TITLE*/", f"План {data['goal']['year']} · {data['name']}")
        if br.get("favicon"):  # data-URI of the owner's favicon instead of the default purple mark
            svg = (ROOT / br["favicon"]).read_text(encoding="utf-8")
            tpl = re.sub(r'<link rel="icon" href="[^"]*">', lambda _: f'<link rel="icon" href="data:image/svg+xml,{quote(svg)}">', tpl, 1)
    html = (tpl.replace("/*DATA*/null", json.dumps(data, ensure_ascii=False))
               .replace("<!--MOBILE-GUARD-->", shared["mobile-guard"])
               .replace("<!--INFO-TIPS-->", shared["info-tips"])
               .replace("<!--TABLE-CARDS-->", shared["table-cards"]))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html, encoding="utf-8")


def check_page(out: Path) -> None:
    """Open the page in headless Chrome: a script error or a broken number is a red check."""
    names = ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", "google-chrome", "chromium", "chrome", "msedge",
             r"C:\Program Files\Google\Chrome\Application\chrome.exe")
    exe = next((x for x in map(shutil.which, names) if x), None)
    if not exe:
        print("page not checked: no Chrome found. Open it: a red line on top means a section failed to draw")
        return
    dom = subprocess.run([exe, "--headless=new", "--disable-gpu", "--virtual-time-budget=4000", "--dump-dom", out.resolve().as_uri()],
                         capture_output=True, encoding="utf-8", timeout=90).stdout
    err = re.search(r'id="pageerr"[^>]*>([^<]+)', dom)
    text = re.sub(r"<[^>]+>", " ", re.sub(r"<(script|style)\b.*?</\1>", " ", dom, flags=re.S))
    bad = sorted(set(re.findall(r"\bundefined\b|\bNaN\b|Infinity|∞", text)))
    assert not err and 'class="side"' in dom and not bad, f"page is broken: {err.group(1) if err else bad or 'menu not drawn'}"
    print("page ok")


def main() -> None:
    cfg_path = Path(sys.argv[1] if len(sys.argv) > 1 else HERE / "config/sample.json").resolve()
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    data = build_target(cfg)
    if "--check" in sys.argv:
        check_target(data)
    (HERE / "state").mkdir(exist_ok=True)
    (HERE / "state" / f"{cfg_path.stem}.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    render(data, ROOT / cfg["out"])
    if "--check" in sys.argv:
        check_page(ROOT / cfg["out"])
    if data["goals"]:
        g = data["goals"][0]
        lead = next((r for r in g["rows"] if r["key"] == "leads"), None)
        print(f"goal {usd(g['goal'])}: {g['verdict']}. x{g['x']} to point A, forecast {usd(g['forecast'])}, with ideas {usd(g['ideas']) if g['ideas'] else 'no ideas yet'}"
              + (f", leads {lead['a']} -> {lead['b']}" if lead else "") + (f", clients at peak {g['peak']} of {g['cap']}" if g["cap"] else ""))
    print("ok", ROOT / cfg["out"])


if __name__ == "__main__":
    main()
