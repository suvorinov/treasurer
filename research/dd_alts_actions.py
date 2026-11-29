#!/usr/bin/env python3
"""Формирует две таблицы действий из attractiveness-снимка.

- buy: что модель считает относительно привлекательным сейчас;
- exit: слабые/рискованные активы, которые стоит избегать или фиксировать
  при возможности без убытка (если текущая цена >= цены входа пользователя).

Модель не знает портфель пользователя и не является ИИР.
"""
from __future__ import annotations
import json
from pathlib import Path

BASE = Path(__file__).resolve().parent / "dd2_data"
ATTR = BASE / "dd_alts_attractiveness.full.json"
if not ATTR.is_file():
    ATTR = BASE / "dd_alts_attractiveness.json"
PLAN = BASE / "dd_alts_plan.json"
OUT = BASE / "dd_alts_actions.json"


def load(p, default):
    if not p.is_file():
        return default
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return default


def main():
    attr = load(ATTR, {})
    rows = attr.get("top", []) if isinstance(attr.get("top"), list) else []
    plan = {r.get("base"): r for r in load(PLAN, {}).get("candidates", []) if isinstance(r, dict)}

    buys = []
    exits = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        ex = r.get("execution") if isinstance(r.get("execution"), dict) else {}
        score = float(r.get("score", 0) or 0)
        conf = int(r.get("confidence", 0) or 0)
        dd365 = float(r.get("dd365_pct", -100) or -100)
        ret365 = r.get("ret365_pct")
        ret90 = float(r.get("ret90_pct", 0) or 0)
        qvol = float(r.get("qvol_m", 0) or 0)
        spread = ex.get("spread_bps")
        slip10 = ex.get("slippage_10k_bps")
        funding = ex.get("funding_ann_pct")
        p = plan.get(r.get("base"))

        base_item = {
            "base": r.get("base"),
            "score": score,
            "grade": r.get("grade"),
            "confidence": conf,
            "price": r.get("price"),
            "ret90_pct": ret90,
            "ret365_pct": ret365,
            "dd365_pct": dd365,
            "qvol_m": qvol,
            "fdv_mcap": r.get("fdv_mcap"),
            "spread_bps": spread,
            "slippage_10k_bps": slip10,
            "funding_ann_pct": funding,
            "manual_covered": bool(r.get("manual_covered")),
            "factors": r.get("factors", {}),
        }
        if p:
            base_item["plan"] = {
                "signal": p.get("signal"),
                "entry": p.get("entry"),
                "take_profit": p.get("take_profit"),
                "stop_loss": p.get("stop_loss"),
                "hold_until": p.get("hold_until"),
                "net_at_target_pct": p.get("net_at_target_pct"),
            }

        buy_ok = (
            score >= 60 and conf >= 50 and dd365 > -65 and qvol >= 0.2
            and (slip10 is None or slip10 <= 60)
        )
        if buy_ok:
            reason = []
            if score >= 75: reason.append("высокий score")
            if conf >= 75: reason.append("хорошее покрытие данными")
            if dd365 > -35: reason.append("умеренная DD365")
            if isinstance(funding, (int, float)) and funding < 0: reason.append("funding не штрафует лонг")
            if p: reason.append("есть активный лонг-сетап")
            if ret365 is not None and ret365 > 0: reason.append("положительный 365д тренд")
            base_item["reason"] = ", ".join(reason) or "проходит фильтры модели"
            buys.append(base_item)

        exit_flag = (
            score < 45 or dd365 <= -75 or (ret365 is not None and ret365 < -60 and score < 55)
            or (qvol < 0.05 and score < 55)
        )
        if exit_flag:
            reason = []
            if score < 35: reason.append("очень низкий score")
            elif score < 45: reason.append("низкий score")
            if dd365 <= -75: reason.append("глубокая DD365")
            if ret365 is not None and ret365 < -60: reason.append("сильный негативный 365д тренд")
            if qvol < 0.05: reason.append("низкая ликвидность")
            if isinstance(funding, (int, float)) and funding > 30: reason.append("дорогой funding")
            base_item2 = dict(base_item)
            base_item2["reason"] = ", ".join(reason) or "слабый профиль риска"
            base_item2["exit_note"] = "Избегать новых покупок; если позиция есть и цена входа <= текущей — можно фиксировать без убытка. Модель не видит ваш вход."
            exits.append(base_item2)

    buys.sort(key=lambda x: (-x["score"], -x["confidence"], x["dd365_pct"] * -1))
    exits.sort(key=lambda x: (x["score"], x["dd365_pct"], x["ret365_pct"] if x["ret365_pct"] is not None else -999))

    report = {
        "meta": {
            "as_of": attr.get("meta", {}).get("as_of", ""),
            "source": str(ATTR.name),
            "buy_criteria": "score>=60, confidence>=50, DD365>-65%, qvol>=0.2M, slippage10k<=60bps",
            "exit_criteria": "score<45 или DD365<=-75% или (365д<-60% и score<55) или слабая ликвидность",
            "note": "Не ИИР. 'Без потерь' относится только к уже открытым позициям, где цена входа <= текущей; модель портфель не видит."
        },
        "buy": buys[:15],
        "exit": exits[:15],
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print('buy', len(buys), 'exit', len(exits), 'saved', OUT)


if __name__ == '__main__':
    main()
