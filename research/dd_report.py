#!/usr/bin/env python3
"""dd_report.py — разбор результатов H-1. Версия 1.1 (финальная).

Читает dd2_data/dd_windows.csv, ничего не скачивает.
Показывает: качество выборки, базовые и условные вероятности,
каскады по датам входа, концентрацию победителей, разбивку по годам.
"""

from __future__ import annotations

import csv
import json
import statistics
from collections import defaultdict
from pathlib import Path

from common import is_junk

VERSION = "1.1"
BASE = Path(__file__).resolve().parent / "dd2_data"
CSV_FILE = BASE / "dd_windows.csv"
OUT_FILE = BASE / "dd_report.json"


def pct(part: int, whole: int) -> float:
    """Доля в процентах с защитой от нуля."""
    return round(100.0 * part / whole, 2) if whole else 0.0


def med(vals: list[float]) -> float:
    """Медиана или ноль."""
    return round(statistics.median(vals), 4) if vals else 0.0


def block(rows: list[dict], dd: float = 0.30) -> dict:
    """Агрегаты по подвыборке окон."""
    if not rows:
        return {}
    dds = [r["max_dd"] for r in rows]
    ms = [r["multiple"] for r in rows]
    return {
        "windows": len(rows),
        "breach_pct": pct(sum(1 for x in dds if x <= -dd), len(rows)),
        "median_dd": med(dds),
        "p2x": pct(sum(1 for x in ms if x >= 2), len(rows)),
        "p3x": pct(sum(1 for x in ms if x >= 3), len(rows)),
        "p5x": pct(sum(1 for x in ms if x >= 5), len(rows)),
        "p10x": pct(sum(1 for x in ms if x >= 10), len(rows)),
    }


def show(title: str, a: dict) -> None:
    """Печатает один агрегат."""
    if not a:
        print(f"\n{title}: нет данных")
        return
    print(f"\n{title}: окон {a['windows']}")
    print(f"  пробой -30%: {a['breach_pct']}% | медианная maxDD {a['median_dd']*100:.1f}%")
    print(f"  P(2x)={a['p2x']}%  P(3x)={a['p3x']}%  P(5x)={a['p5x']}%  P(10x)={a['p10x']}%")


def main() -> None:
    """Основной отчёт."""
    if not CSV_FILE.exists():
        print(f"Нет файла {CSV_FILE}. Сначала запусти dd_scan2.py scan.")
        return

    rows = []
    with CSV_FILE.open(encoding="utf-8") as f:
        for r in csv.DictReader(f, delimiter=";"):
            r["multiple"] = float(r["multiple"])
            r["max_dd"] = float(r["max_dd"])
            rows.append(r)
    if not rows:
        print("Пустой CSV.")
        return

    bases = {r["base"] for r in rows}
    report: dict = {"version": VERSION}

    print("=" * 64)
    print("ПРОВЕРКА КАЧЕСТВА ВЫБОРКИ")
    print("=" * 64)
    junk = sorted(b for b in bases if is_junk(b))
    print(f"Окон: {len(rows)} | активов: {len(bases)}")
    print(f"Диапазон старта окон: {min(r['start'] for r in rows)} .. {max(r['start'] for r in rows)}")
    if junk:
        print(f"ВНИМАНИЕ: в выборке мусор: {', '.join(junk)}")
        print("Перезапусти dd_scan2.py scan (версия 2.1 исключает мусор сама).")
    else:
        print("Мусор (стейблы/обёртки/LST/леверидж) не обнаружен — выборка чистая.")
    report["quality"] = {"windows": len(rows), "assets": len(bases), "junk": junk}

    print("\n" + "=" * 64)
    print("H-1: БАЗОВЫЕ ВЕРОЯТНОСТИ ПО РЕЖИМУ")
    print("=" * 64)
    for key, label in (("all", "Все окна"), ("risk_on", "Risk-on (BTC>200DMA)"),
                       ("risk_off", "Risk-off (BTC<200DMA)")):
        sub = rows if key == "all" else [r for r in rows if r["regime"] == key]
        a = block(sub)
        report[key] = a
        show(label, a)

    print("\n" + "=" * 64)
    print("ГЛАВНОЕ: УСЛОВНЫЕ ВЕРОЯТНОСТИ (просадка у победителей)")
    print("=" * 64)
    cond = {}
    for thr in (2, 3, 5):
        winners = [r for r in rows if r["multiple"] >= thr]
        if not winners:
            continue
        breached = [r for r in winners if r["max_dd"] <= -0.30]
        c = {
            "winners": len(winners),
            "breached_pct": pct(len(breached), len(winners)),
            "median_dd": med([r["max_dd"] for r in winners]),
        }
        cond[f"mult_ge_{thr}x"] = c
        print(f"\nОкна, закончившиеся >= {thr}x: {c['winners']}")
        print(f"  из них по пути падали на 30%+: {c['breached_pct']}%")
        print(f"  медианная maxDD у победителей: {c['median_dd']*100:.1f}%")
    report["conditional"] = cond

    print("\n" + "=" * 64)
    print("КАСКАДЫ: доля активов с пробоем -30% на одну дату входа")
    print("=" * 64)
    by_start = defaultdict(list)
    for r in rows:
        by_start[r["start"]].append(r)
    cascade = []
    for d, sub in by_start.items():
        if len(sub) < 20:
            continue
        share = sum(1 for r in sub if r["max_dd"] <= -0.30) / len(sub)
        cascade.append((d, round(share * 100, 1), len(sub)))
    cascade.sort(key=lambda x: -x[1])
    if cascade:
        shares = [c[1] for c in cascade]
        print(f"Дат входа с >=20 активами: {len(cascade)}")
        print(f"Медианная доля пробивших: {med(shares)}%")
        print("Худшие 8 дат (дата, % активов с пробоем, активов):")
        for d, s, n in cascade[:8]:
            print(f"  {d}  {s:5.1f}%  ({n})")
        report["cascade"] = {"dates": len(cascade), "median_share": med(shares),
                             "worst": cascade[:8]}

    print("\n" + "=" * 64)
    print("КОНЦЕНТРАЦИЯ ПОБЕДИТЕЛЕЙ")
    print("=" * 64)
    best = defaultdict(float)
    for r in rows:
        best[r["base"]] = max(best[r["base"]], r["multiple"])
    n2 = sum(1 for v in best.values() if v >= 2)
    n3 = sum(1 for v in best.values() if v >= 3)
    n5 = sum(1 for v in best.values() if v >= 5)
    print(f"Активов всего: {len(best)}")
    print(f"  хотя бы одно окно >=2x: {n2} ({pct(n2, len(best))}%)")
    print(f"  хотя бы одно окно >=3x: {n3} ({pct(n3, len(best))}%)")
    print(f"  хотя бы одно окно >=5x: {n5} ({pct(n5, len(best))}%)")
    top = sorted(best.items(), key=lambda x: -x[1])[:12]
    print("Топ-12 по лучшему окну:")
    for b, m in top:
        print(f"  {b:12s} {m:.2f}x")
    report["winners"] = {"assets": len(best), "ge2x": n2, "ge3x": n3, "ge5x": n5,
                         "top12": top}

    print("\n" + "=" * 64)
    print("ПО ГОДАМ СТАРТА ОКНА")
    print("=" * 64)
    years = defaultdict(list)
    for r in rows:
        years[r["start"][:4]].append(r)
    report["by_year"] = {}
    for y in sorted(years):
        a = block(years[y])
        report["by_year"][y] = a
        show(y, a)

    OUT_FILE.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nСохранено: {OUT_FILE}")


if __name__ == "__main__":
    main()