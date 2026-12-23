#!/usr/bin/env python3
"""Point A from the company's files: revenue, clients, fee, lifetime, churn, cohorts and channel conversions are counted here, never typed by hand.

First run writes config/<slug>.json; a later run (monthly update) refreshes only the counted facts and keeps goal, offers, ideas and decisions.
Usage: python3 planner-agent/start.py <slug> --name "Company" --owner "Name" --goal 1200000 [--year 2027] [--today YYYY-MM-DD] [--data planner-agent/data]
"""
import argparse
import collections
import csv
import datetime
import json
import sys
from pathlib import Path

from build import ROOT, _mi, _ym, am_forecast, build_target, chan_fact, load_report

HERE = Path(__file__).resolve().parent
MN = "січ лют бер кві тра чер лип сер вер жов лис гру".split()
usd = lambda x: "$" + f"{round(x):,}".replace(",", " ")
# report code -> name, action, minutes per action, group, role
CHANNELS = {"REFERRAL": ("Рекомендації", "інтро від клієнта", 20, "recurring", "Head of AM"), "CATALOG": ("Каталоги", "заявка з каталогу", 15, "inbound", "Head of Marketing"),
            "CONTENT": ("LinkedIn", "пост", 120, "inbound", "Head of Marketing"), "SITE": ("Сайт", "візит", 0, "inbound", "Head of Marketing"),
            "EVENT": ("Івенти", "контакт з івенту", 15, "inbound", "Head of Marketing"), "OUTBOUND": ("Аутріч", "проспект", 2, "outbound", "Head of Outbound")}


def read_clients(D: Path) -> dict:
    """{client: {month index: usd}} with the same rules as the forecast in build.py (courses are not clients)."""
    cl = collections.defaultdict(lambda: collections.defaultdict(float))
    with open(D / "fact.csv", encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            if r.get("Сервіс") != "Курси" and float(r["Сума"] or 0) > 0:
                cl[r["Акаунт"]][_mi(r["Місяць"])] += float(r["Сума"])
    return cl


def cohorts(cl: dict, first_m: int, last: int) -> str:
    """HTML table: share of each quarter's new clients still paying after N months."""
    q = collections.defaultdict(list)
    for mm in cl.values():
        s, e = min(mm), max(mm)
        y, m = divmod(s, 12)
        q[f"База до {_ym(first_m + 1)}" if s == first_m else f"{y} Q{m // 3 + 1}"].append((s, e, sum(mm.values())))
    ages, rows = (1, 3, 6, 9, 12), []
    for name in sorted(q, key=lambda x: (x[0] != "Б", x)):
        v = q[name]
        cell = lambda a: "—" if any(s + a > last for s, _, _ in v) else f"{round(sum(e >= s + a for s, e, _ in v) / len(v) * 100)}%"
        rows.append(f'<tr><td class="k">{name}</td><td class="n">{len(v)}</td><td class="n">{usd(sum(x[2] for x in v))}</td>'
                    + "".join(f'<td class="n">{cell(a)}</td>' for a in ages) + "</tr>")
    return ('<table class="rowcards"><thead><tr><th>Квартал першої оплати</th><th class="n">Клієнтів</th><th class="n">Гроші</th>'
            + "".join(f'<th class="n">через {a} міс</th>' for a in ages) + "</tr></thead><tbody>" + "".join(rows) + "</tbody></table>")


def facts(data: str, year: str, today: str, rep_year: str) -> dict:
    """Everything the page needs about point A. Period = the last 12 closed months."""
    D = ROOT / data
    cl = read_clients(D)
    last = _mi(today[:7]) - 1
    cl = {k: {m: v for m, v in mm.items() if m <= last} for k, mm in cl.items()}
    cl = {k: mm for k, mm in cl.items() if mm}
    first_m = min(min(mm) for mm in cl.values())
    win = range(last - 11, last + 1)
    X = am_forecast(D, year, today)
    now = {k: mm[last] for k, mm in cl.items() if last in mm}
    listed = {r["Акаунт"] for r in csv.DictReader(open(D / "forecast.csv", encoding="utf-8-sig"))}
    assert set(now) <= listed, "forecast.csv: немає рядка «Залишається» для клієнтів, які платять зараз: " + ", ".join(sorted(set(now) - listed))
    assert first_m <= last - 11, f"fact.csv: треба щонайменше 12 закритих місяців, є з {_ym(first_m)}"
    new = [k for k, mm in cl.items() if min(mm) in win and min(mm) != first_m]
    old = [k for k, mm in cl.items() if k not in new and any(m in mm for m in win)]
    rev, new_rev = (sum(cl[k].get(m, 0) for k in ks for m in win) for ks in (cl, new))
    left = sum(1 for k, mm in cl.items() if max(mm) in win and max(mm) < last and k not in listed)
    churn = round(left / sum(sum(m in mm for mm in cl.values()) for m in win) * 100, 1)
    life = round(sum(len(mm) for mm in cl.values()) / len(cl), 1)
    fee = X["ret_rev"] or round(sum(now.values()) / len(now))
    R = load_report({"file": f"{data}/report.json", "year": rep_year})
    tot = {k: sum(r[k] for r in R.values()) for k in ("leads", "deals", "props", "won")}
    per = f"{MN[win[0] % 12]} {win[0] // 12} – {MN[last % 12]} {last // 12}"
    n1 = lambda x: str(x).replace(".", ",")
    return dict(X=X, R=R, tot=tot, life=life, churn=churn, left=left, fee=fee, now=now, cohorts=cohorts(cl, first_m, last), rep_year=rep_year,
                point_a={"period": per, "revenue": X["fact12"], "other": X["fact12"] - round(rev), "existing": round(rev - new_rev), "existing_clients": len(old), "new_rev": round(new_rev),
                         "new_clients": len(new), "fee_new": fee, "lifetime_all": life, "calls": tot["deals"], "replies": tot["leads"], "props": tot["props"],
                         "churn_month_pct": churn, "active_clients": len(now), "ltv": round(fee * life), "mrr_now": round(sum(now.values())),
                         "base_monthly": [m["keep"] + m["up"] - m["dn"] for m in X["months"]]},
                rows=[["Виручка за 12 міс", usd(X["fact12"]), "f"], ["Від наявних клієнтів", f"{usd(rev - new_rev)} · клієнтів {len(old)}", "f"],
                      ["Від нових клієнтів", f"{usd(new_rev)} · клієнтів {len(new)}", "f"],
                      ["Активні клієнти", f"{len(now)}, разом {usd(sum(now.values()))} на місяць", "f"],
                      ["Чек нового клієнта", f"{usd(fee)} на місяць", "f"], ["Скільки платить клієнт", f"{n1(life)} міс", "f"],
                      ["Ліди · дзвінки · пропозиції · клієнти", f"{tot['leads']} · {tot['deals']} · {tot['props']} · {tot['won']} за {rep_year}", "f"]])


def channels(F: dict) -> list:
    """Plan channels with the CRM's own conversions. A step with under 3 cases (or zero) takes the average of all channels and says so in targets."""
    R, T, out = F["R"], F["tot"], []
    avg = {"c2": T["deals"] / T["leads"], "c_prop": T["props"] / T["deals"], "c_win": T["won"] / T["props"]} if T["won"] and T["leads"] else None
    assert avg, "report.json: немає лідів або виграних угод за рік, конверсії порахувати нема з чого"
    names = {"c2": ("deals", "leads"), "c_prop": ("props", "deals"), "c_win": ("won", "props")}
    for code, r in sorted(R.items(), key=lambda kv: -kv[1]["won"]):
        if not r["leads"]:
            continue
        name, action, minutes, group, role = CHANNELS.get(code, (code, "лід", 0, "inbound", "Head of Marketing"))
        f = chan_fact({"report": [code]}, R)
        c = dict(id="ref" if code == "REFERRAL" else code.lower(), name=name, action=action, c1=100, cac=0, min_action=None, group=group, role=role,
                 fact=f"{F['rep_year']}: лідів {r['leads']}, дзвінків {r['deals']}, пропозицій {r['props']}, клієнтів {r['won']}",
                 assumed=f"темп такий самий, як у {F['rep_year']}", pace_year=r["leads"], pace_src=f"ліди за {F['rep_year']} з CRM", report=[code], top={}, targets={},
                 todo=f"дія каналу («{action}»): скільки на рік (pace_year), хвилин на одну (min_action, звично {minutes}; ніхто не знає = null), c1 = ліди / дії × 100")
        for k, (a, b) in names.items():
            if f[k]:
                c[k] = f[k]
            else:
                c[k] = max(1, round(min(avg[k], 1) * 100))
                c["targets"][k] = f"припущення: середнє по всіх каналах, бо тут лише {r[a]} з {r[b]}"
        out.append(c)
    won = sum(R[c["report"][0]]["won"] for c in out)
    raw = [R[c["report"][0]]["won"] / won * 100 for c in out]
    share = [int(x) for x in raw]
    for i in sorted(range(len(raw)), key=lambda i: share[i] - raw[i])[:100 - sum(share)]:
        share[i] += 1
    for c, s in zip(out, share):
        c["share"] = s
    return out


def new_config(a, F: dict) -> dict:
    fee, life = round(F["fee"] / 100) * 100, min(12, max(1, round(F["life"])))
    return {
        "name": a.name, "mode": "target", "out": f"planner-agent/out/{a.slug}.html",
        "brand": {"accent": "#E85A4F", "accent_deep": "#C24235", "accent_soft": "#FBEAE8", "bar_soft": "#E85A4F"},
        "data_date": a.today, "src_note": "P&L і CRM компанії.",
        "goal": {"year": int(a.year), "total": a.goal, "margin_floor": 0, "fs_logos": 0, "said": f"ціль: {a.owner}"},
        "labels": {"owner": a.owner, "goal_who": f"Ціль ({a.owner})", "base": "наявні клієнти", "managed": "нові клієнти", "upsell": "Апсели", "upsell_row": "Апсели наявним",
                   "upsell_short": "апсели", "mane": "Разові продажі"},
        "point_a": {"cac": 0, "cac_ref": 0},
        "plan": {"weeks": 48, "hours": {"call": 1, "proposal": 4}, "am_data": a.data, "report": {"file": f"{a.data}/report.json", "year": F["rep_year"]},
                 "fs": {"sign_months": [], "sprint_fee": 0, "sprint_months": 0, "team_fee": 0},
                 "managed": {"fee": fee, "delay": 1, "lifetime": life, "tag": "факт", "tag_kind": "f", "src": "чек і строк нових клієнтів за P&L"},
                 "upsell": {"monthly": 0, "src": "не міряли"}, "mane": {"monthly": 0, "src": "немає"},
                 "offers": [{"name": "Нові клієнти", "from": "managed", "note": f"{usd(fee)} на місяць"}], "channels": channels(F)},
        "conversions": [], "levers": [], "combos": [{"name": "Нічого не міняти", "levers": [], "how": "прогноз за історією", "chosen": True}],
        "notes": {"cohorts_lead": "Скільки клієнтів кожного кварталу ще платять через N місяців."},
        "action_plan": [], "conflicts": [], "untracked": [], "questions": [], "stoplist": [], "checkpoints": [], "ideas": [],
        "team": {"src": "", "zones": []},
        "scope": {"act": {}, "rows": [{"sec": "Деманд ген", "name": "Покази постів на місяць", "a": None, "b": None, "act": "Почати міряти"}]},
    }


def refresh(cfg: dict, F: dict, today: str) -> dict:
    """Write the counted facts into the config; people's decisions stay."""
    cfg["data_date"] = today
    cfg["point_a"].update(F["point_a"])
    kept = [r for r in cfg.get("point_a_rows", []) if r[0] not in {x[0] for x in F["rows"]}]
    cfg["point_a_rows"] = F["rows"] + kept
    G, P = cfg["goal"], cfg["plan"]
    G["contracted"] = sum(F["point_a"]["base_monthly"])
    G["new_sales"] = G["total"] - G["contracted"]
    assert G["new_sales"] > 0, f"ціль {usd(G['total'])} менша за прогноз від наявних клієнтів {usd(G['contracted'])}: підніміть ціль"
    P["pa_call_to_client"] = max(1, round(F["tot"]["won"] / F["tot"]["deals"] * 100))
    P["churn_month_pct"] = F["churn"]
    cfg["notes"]["cohorts"] = F["cohorts"]
    cfg["notes"]["retention"] = f"За 12 місяців пішли: {F['left']}."
    fresh = {c["report"][0]: c for c in channels(F)}
    for c in P["channels"]:
        n = fresh.get(c.get("report", [None])[0])
        if n:
            c["fact"] = n["fact"]
            for k in ("c2", "c_prop", "c_win"):
                if k not in c.get("targets", {}) or c["targets"][k].startswith("припущення: середнє"):
                    c[k] = n[k]
                    c.get("targets", {}).pop(k, None)
                    if k in n["targets"]:
                        c.setdefault("targets", {})[k] = n["targets"][k]
    return cfg


def main():
    p = argparse.ArgumentParser()
    p.add_argument("slug")
    p.add_argument("--name")
    p.add_argument("--owner")
    p.add_argument("--goal", type=float, help="revenue of the whole year")
    p.add_argument("--year")
    p.add_argument("--today", default=datetime.date.today().isoformat())
    p.add_argument("--data", default="planner-agent/data")
    a = p.parse_args()
    path = HERE / "config" / f"{a.slug}.json"
    cfg = json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
    if cfg:
        a.year, a.data = str(cfg["goal"]["year"]), cfg["plan"]["am_data"]
        if a.goal:
            cfg["goal"]["total"] = a.goal
        cfg["goal"].setdefault("total", cfg["goal"].get("contracted", 0) + cfg["goal"].get("new_sales", 0))
    elif not (a.name and a.owner and a.goal):
        sys.exit("перший запуск: потрібні --name, --owner і --goal")
    a.year = a.year or str(int(a.today[:4]) + (a.today[5:7] >= "07"))
    rep_year = cfg["plan"]["report"]["year"] if cfg else str(int(a.year) - 1)
    F = facts(a.data, a.year, a.today, rep_year)
    cfg = refresh(cfg or new_config(a, F), F, a.today)
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(cfg, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    A = F["point_a"]
    print("ok", path)
    print(f"точка А ({A['period']}): виручка {usd(A['revenue'])}, активних клієнтів {A['active_clients']}, чек нового {usd(A['fee_new'])}, платить {A['lifetime_all']} міс, відтік {A['churn_month_pct']}% на місяць")
    print(f"прогноз {a.year} без змін: {usd(sum(m['tot'] for m in F['X']['months']))}, ціль {usd(cfg['goal']['total'])}")
    # no verdict here: without the owner's ideas every goal above the forecast would read «Дуже важко»
    for g in build_target(cfg)["goals"][:1]:
        print(f"під ціль, якщо чек і конверсії як зараз: дохід ×{g['x']} за рік" + (f" (найкращий рік {g['grow']:+d}%)" if g["grow"] is not None else "")
              + "".join(f", {r['name'].lower()} {r['a']} → {r['b']}" for r in g["rows"]) + f", клієнтів одночасно {g['peak0']} → {g['peak']}")


if __name__ == "__main__":
    main()
