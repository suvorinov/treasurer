#!/usr/bin/env python3
"""dd_today.py — итоговая аналитика: список активов на сегодня под цель.

Выдаёт:
  * режим рынка на последнюю дату (перегрет ли BTC);
  * список активов-кандидатов, срабатывающих по проверенному сигналу;
  * размеры позиций, стоп и цель в ценах и деньгах под указанную сумму;
  * оценку достижимости цели за указанный срок (Монте-Карло);
  * наблюдательный список, если сигнал сегодня не сработал;
  * JSON, CSV и HTML-отчёт.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
from datetime import date, timedelta
from html import escape

from dd_common import (BASE, Market, VALIDATED, add_common_args, gate_ok,
                       money, resolve, run_range)


def feasibility(mkt: Market, base: dict, args) -> dict:
    """Оценка достижимости цели: полный период и последний год."""
    blo, bhi = mkt.bounds(base["window"])
    full = run_range(mkt, base, args.runs, args.seed, goal=args.goal)
    recent_lo = max(blo, bhi - timedelta(days=365))
    recent = run_range(mkt, base, args.runs, args.seed, recent_lo, bhi, goal=args.goal)
    out = {"full": full, "recent": recent}
    for tag, s in (("full", full), ("recent", recent)):
        if not s:
            continue
        m = s["mean"]
        need_windows = math.log(args.goal) / math.log(m) if m > 1 else None
        out[tag + "_years_to_goal"] = (round(need_windows * base["window"] / 365, 1)
                                       if need_windows else None)
        out[tag + "_annual"] = round(m ** (365 / base["window"]), 3)
    # требуемый край на сделку при наблюдаемой частоте
    s = recent or full
    if s and s["trades"] > 0:
        n = s["trades"]
        w = base.get("weight", 0.2)
        out["required_edge_per_trade"] = round(100 * (args.goal ** (1 / n) - 1) / w, 3)
        out["measured_edge_per_trade"] = s["e_trade"]
    return out


def candidates(mkt: Market, d: date, base: dict, args) -> tuple[list, list, dict]:
    """Кандидаты на сегодня и наблюдательный список."""
    v = mkt.btc200.get(d)
    hot = gate_ok(v, base.get("gate", "hot"), base.get("hot_thr", 0.15))
    snap = mkt.snapshot(d)
    cands, watch = [], []
    w = base.get("weight", 0.20)
    lev = base.get("lev", 1.0)
    stop = base.get("stop", 0.15)
    tgt = base.get("target", 0.35)
    for s in snap:
        margin = args.amount * w
        notional = margin * lev
        entry = s["close"]
        item = dict(s)
        item.update({
            "margin_rub": round(margin),
            "notional_rub": round(notional),
            "units": round(notional / entry, 6) if entry else 0,
            "stop_price": round(entry * (1 + stop), 8),
            "target_price": round(entry * (1 - tgt), 8),
            "loss_at_stop_rub": round(notional * stop),
            "gain_at_target_rub": round(notional * tgt),
        })
        if s["breakdown"]:
            cands.append(item)
        else:
            watch.append(item)
    cands.sort(key=lambda x: -(x["qvol30"] or 0))
    watch.sort(key=lambda x: (x["dist_lo20"] if x["dist_lo20"] is not None else 9))
    regime = {"date": d.isoformat(), "btc_dev_200dma": v,
              "gate": base.get("gate", "hot"), "hot_thr": base.get("hot_thr", 0.15),
              "gate_open": hot, "universe": len(snap)}
    return cands, watch[:15], regime


def write_html(path, args, regime, cands, watch, feas, base):
    """HTML-отчёт с итоговой аналитикой."""
    def tbl(rows, cols, heads):
        h = "<tr>" + "".join(f"<th>{x}</th>" for x in heads) + "</tr>"
        body = ""
        for r in rows:
            body += "<tr>" + "".join(
                f"<td>{escape(str(r.get(c, '')))}</td>" for c in cols) + "</tr>"
        return f"<table>{h}{body}</table>"

    f = feas.get("recent") or feas.get("full") or {}
    ann = feas.get("recent_annual") or feas.get("full_annual")
    yrs = feas.get("recent_years_to_goal") or feas.get("full_years_to_goal")
    gate_txt = ("ОТКРЫТ — сигнал разрешён" if regime["gate_open"]
                else "ЗАКРЫТ — стратегия вне рынка")
    css = """
@page{size:A4;margin:2cm}
body{font-family:'Times New Roman',serif;font-size:11.5pt;line-height:1.5;max-width:210mm;margin:0 auto;padding:16px;color:#2b2b2b}
h1{font-size:20pt;color:#1a3c5e;border-bottom:3px solid #2980b9;padding-bottom:8px}
h2{font-size:14pt;color:#21618c;border-left:4px solid #2980b9;padding-left:12px;margin-top:18px}
table{width:100%;border-collapse:collapse;margin:12px 0;font-size:9.5pt}
th,td{border:1px solid #cbd5e0;padding:6px 8px;text-align:left}
th{background:#2980b9;color:#fff}
tr:nth-child(even){background:#f4f8fb}
.box{padding:12px 14px;margin:12px 0;border-radius:5px}
.ok{background:#eafaf1;border:1px solid #27ae60}
.warn{background:#fff8e1;border:1px solid #f0b429}
.danger{background:#fdecea;border:1px solid #c0392b}
.info{background:#eaf3fb;border:1px solid #2980b9}
.small{font-size:9.5pt;color:#666}
"""
    html = f"""<!DOCTYPE html><html lang="ru"><head><meta charset="UTF-8">
<title>Аналитика на {regime['date']}</title><style>{css}</style></head><body>
<h1>Итоговая аналитика на {regime['date']}</h1>
<p class="small">Цель {args.goal:g}x · сумма {money(args.amount)} ₽ · срок {base['window']} дней ·
комиссия {args.fee*100:.2f}%/сторону · фандинг {args.funding*100:.3f}%/день</p>

<div class="box {'ok' if regime['gate_open'] else 'warn'}">
<strong>Режим рынка: {gate_txt}</strong><br>
Отклонение BTC от 200-дневной средней: {regime['btc_dev_200dma'] if regime['btc_dev_200dma'] is None else f"{regime['btc_dev_200dma']*100:+.1f}%"}
(порог перегрева {regime['hot_thr']*100:.0f}%).<br>
Активов во вселенной (топ-{args.top} по объёму): {regime['universe']}.
</div>

<h2>1. Достижимость цели</h2>
<div class="box info">
Целевой капитал: <strong>{money(args.amount*args.goal)} ₽</strong>
из {money(args.amount)} ₽ за {base['window']} дней.<br>
Оценка по последнему году: средний множитель <strong>{f.get('mean','—')}</strong>,
вероятность достижения цели <strong>{f.get('p_goal','—')}%</strong>,
годовых ≈ <strong>{ann if ann else '—'}x</strong>,
время до цели ≈ <strong>{yrs if yrs else '—'} лет</strong>.<br>
Требуемый край на сделку: <strong>{feas.get('required_edge_per_trade','—')}%</strong>,
измеренный: <strong>{feas.get('measured_edge_per_trade','—')}%</strong>.
</div>
{tbl([dict(period="Полный период", **{k:v for k,v in (feas.get('full') or {}).items() if k in ('mean','p_goal','p_loss','p_dd30','dd90','dd_worst','trades','e_trade','pf')}),
      dict(period="Последний год", **{k:v for k,v in (feas.get('recent') or {}).items() if k in ('mean','p_goal','p_loss','p_dd30','dd90','dd_worst','trades','e_trade','pf')})],
     ["period","mean","p_goal","p_loss","p_dd30","dd90","dd_worst","trades","e_trade","pf"],
     ["Период","Средний","P(цель)%","В минусе%","Пробой30%","ДД90%","Худшая%","Сделок","Край/сд%","PF"])}

<h2>2. Активы-кандидаты на сегодня ({len(cands)})</h2>
<p class="small">Сигнал: цена закрытия ниже минимума за 20 дней (продажа слабости).
Сторона — шорт. Стоп {base['stop']*100:.0f}% вверх, цель {base['target']*100:.0f}% вниз,
удержание до {base['hold']} дней.</p>
"""
    if cands:
        html += tbl(cands,
                    ["base", "close", "lo20", "vol30", "qvol30", "margin_rub",
                     "stop_price", "target_price", "loss_at_stop_rub", "gain_at_target_rub"],
                    ["Актив", "Цена", "Мин20д", "Волат30д", "Объём30д, USDT",
                     "Залог, ₽", "Стоп", "Цель", "Убыток по стопу, ₽", "Прибыль по цели, ₽"])
    else:
        html += ('<div class="box warn"><strong>Кандидатов нет.</strong> '
                 'Либо режим закрыт, либо ни один актив не пробил 20-дневный минимум. '
                 'Стратегия должна оставаться вне рынка — это её нормальное состояние.</div>')
    html += f"""
<h2>3. Наблюдательный список (ближайшие к пробою)</h2>
<p class="small">Активы, у которых цена ближе всего к 20-дневному минимуму.
Не сигнал, а очередь на наблюдение.</p>
{tbl(watch, ["base","close","lo20","dist_lo20","vol30","qvol30"],
     ["Актив","Цена","Мин20д","До пробоя","Волат30д","Объём30д, USDT"])}

<h2>4. Риск и правила</h2>
<div class="box danger">
<ul>
<li>Максимум {base['maxpos']} позиций, вес {base['weight']*100:.0f}% на позицию,
плечо x{base['lev']:.0f}. Фактически залог ограничивает ~{int(1/base['weight'])} позициями.</li>
<li>Управление просадкой: −{base['halve_dd']*100:.0f}% вес пополам,
−{base['freeze_dd']*100:.0f}% запрет входов, −{base['halt_dd']*100:.0f}% полное закрытие.</li>
<li>Шорт возможен только через бессрочный контракт на децентрализованной площадке.
Риск шорт-сквиза: цена может вырасти резко, стоп исполнится хуже расчётного.</li>
<li>Худшая просадка в модели: {f.get('dd_worst','—')}%. Это не гарантия предела.</li>
</ul>
</div>

<h2>5. Оговорки</h2>
<div class="box warn">
<ul>
<li>Конфигурация заморожена по итогам исследования. Дальнейшая настройка на истории — подгонка под шум.</li>
<li>Число независимых наблюдений мало; различия параметров ±0,05 недостоверны.</li>
<li>Доходность приходит в редкие периоды перегрева BTC. Между ними система стоит в стейблкоинах.</li>
<li>По итогам сравнения ОФЗ с ИИС-3 дают около 16,6% годовых при меньшем риске.
Крипта в проверенных рамках уступает им и не должна быть основой плана.</li>
<li>Данные дневные; внутридневное исполнение стопов моделируется приближённо.</li>
</ul>
</div>
<p class="small">Не является индивидуальной инвестиционной рекомендацией.</p>
</body></html>"""
    path.write_text(html, encoding="utf-8")


def main() -> None:
    """CLI."""
    ap = argparse.ArgumentParser(description="Аналитика на текущую дату")
    add_common_args(ap)
    ap.add_argument("--date", default=None, help="дата среза (по умолчанию последняя)")
    ap.add_argument("--html", default="dd_today.html")
    ap.add_argument("--csv", default="dd_today_candidates.csv")
    args = ap.parse_args()
    mkt = Market(args.top, args.min_qvol)
    base = dict(resolve(args), **VALIDATED)
    d = date.fromisoformat(args.date) if args.date else mkt.last_date()
    if mkt.idx("BTC", d) < 0:
        d = mkt.last_date()
    print(f"Дата среза: {d} | активов {len(mkt.a)} | цель {args.goal:g}x | "
          f"сумма {money(args.amount)} ₽ | срок {base['window']}д")

    cands, watch, regime = candidates(mkt, d, base, args)
    print(f"\nРежим: BTC {regime['btc_dev_200dma']*100:+.1f}% от 200DMA | "
          f"гейт {'ОТКРЫТ' if regime['gate_open'] else 'ЗАКРЫТ'} | "
          f"вселенная {regime['universe']} активов")

    print("\n=== ДОСТИЖИМОСТЬ ЦЕЛИ ===")
    feas = feasibility(mkt, base, args)
    for tag, lab in (("full", "Полный период"), ("recent", "Последний год")):
        s = feas.get(tag)
        if not s:
            continue
        print(f"{lab:16s} средний {s['mean']:.3f} P(цель)={s['p_goal']:.1f}% "
              f"в минусе {s['p_loss']:.1f}% пробой30={s['p_dd30']:.1f}% "
              f"ДД90={s['dd90']:.1f}% сделок {s['trades']:.1f} край {s['e_trade']:.2f}%")
        print(f"{'':16s} годовых ≈ {feas.get(tag+'_annual')}x | "
              f"до цели ≈ {feas.get(tag+'_years_to_goal')} лет")
    if "required_edge_per_trade" in feas:
        print(f"Требуемый край на сделку {feas['required_edge_per_trade']:.2f}% | "
              f"измеренный {feas['measured_edge_per_trade']:.2f}%")

    print(f"\n=== КАНДИДАТЫ НА {d} ({len(cands)}) ===")
    if cands:
        print(f"{'актив':10s} {'цена':>12s} {'мин20д':>12s} {'волат':>7s} "
              f"{'объём,млн':>10s} {'залог,₽':>12s} {'стоп':>12s} {'цель':>12s}")
        for c in cands:
            print(f"{c['base']:10s} {c['close']:12.6g} {c['lo20']:12.6g} "
                  f"{(c['vol30'] or 0)*100:6.1f}% {(c['qvol30'] or 0)/1e6:10.1f} "
                  f"{c['margin_rub']:12,d} {c['stop_price']:12.6g} {c['target_price']:12.6g}".replace(",", " "))
    else:
        print("Кандидатов нет. Гейт закрыт или пробоев нет — стратегия вне рынка.")
        print("\nБлижайшие к пробою (наблюдение):")
        for c in watch[:10]:
            print(f"  {c['base']:10s} цена {c['close']:.6g} мин20д {c['lo20']:.6g} "
                  f"до пробоя {(c['dist_lo20'] or 0)*100:+.2f}%")

    payload = {"date": d.isoformat(), "goal": args.goal, "amount": args.amount,
               "horizon": base["window"], "config": base, "regime": regime,
               "feasibility": feas, "candidates": cands, "watch": watch}
    (BASE / "dd_today.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    if cands:
        with (BASE / args.csv).open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(cands[0].keys()), delimiter=";")
            w.writeheader()
            w.writerows(cands)
    write_html(BASE / args.html, args, regime, cands, watch, feas, base)
    print(f"\nСохранено: {BASE/'dd_today.json'}")
    print(f"HTML-отчёт: {BASE/args.html}")
    if cands:
        print(f"CSV кандидатов: {BASE/args.csv}")


if __name__ == "__main__":
    main()
