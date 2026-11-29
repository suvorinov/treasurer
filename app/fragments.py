"""HTML-фрагменты для HTMX: таблицы ОФЗ/крипты, калькулятор, лесенка."""

from __future__ import annotations

from html import escape

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from .analytics import ladder, select, simulate
from .config import CRYPTO_EXCHANGES, FEE_RATE, IIS_CAP, NDFL
from .db import q
from .market import spreads
from .params import money, params, view_bonds, view_corp
from .seed import seed_bonds, seed_corp
from .state import ST

router = APIRouter()


@router.get("/frag/ofz", response_class=HTMLResponse)
async def render_ofz(r: Request) -> str:
    """Таблица ОФЗ для HTMX-подмены."""
    p = params(r)
    rows = view_bonds(p)
    watch = {w["secid"] for w in q("SELECT * FROM watch")}
    lead = select(ST.bonds, p["horizon"], p["minturn"], p["metric"])
    lead_id = lead[0].secid if lead else ""
    if not rows:
        return ('<div class="empty"><b>Ничего не найдено</b>'
                '<span>Ослабьте фильтр ликвидности или увеличьте горизонт.</span></div>')
    body = []
    for b in rows:
        d = b.discount
        tone = "t-gold" if d >= 45 else "t-amber" if d >= 30 else "t-cyan" if d >= 15 else "t-slate"
        star = "on" if b.secid in watch else ""
        crown = '<span class="crown" title="Лидер по выбранной метрике">◆</span>' if b.secid == lead_id else ""
        soon = b.days_to_coupon <= 7
        body.append(f"""
        <tr class="row" data-secid="{b.secid}" tabindex="0">
          <td class="c-chk"><input type="checkbox" class="chk" data-secid="{b.secid}" aria-label="Выбрать {escape(b.name)}"></td>
          <td class="c-star"><button class="star {star}" data-watch="{b.secid}" title="В наблюдение" aria-label="Наблюдать">★</button></td>
          <td class="c-name"><div class="nm">{escape(b.name)}{crown}</div><div class="sub">{b.secid}</div></td>
          <td class="num">{b.price:.2f}<span class="unit">%</span></td>
          <td class="num"><span class="pill {tone}">−{d:.1f}%</span></td>
          <td class="num strong">{b.ytm:.2f}<span class="unit">%</span></td>
          <td class="num">{b.coupon_pct:.2f}<span class="unit">%</span></td>
          <td class="num">{b.coupon:.2f}<span class="unit">₽</span></td>
          <td class="num {'soon' if soon else ''}">{b.days_to_coupon}<span class="unit">дн</span></td>
          <td class="num">{b.years:.1f}</td>
          <td class="num">{b.turnover/1e6:.0f}</td>
          <td class="c-go"><span class="chev">›</span></td>
        </tr>""")
    heads = [("name", "Выпуск"), ("price", "Цена"), ("discount", "Дисконт"), ("ytm", "YTM"),
             ("coupon", "Купон %"), ("", "Купон ₽"), ("", "До купона"), ("years", "Лет"),
             ("turnover", "Оборот, млн")]
    th = []
    for k, label in heads:
        active = p["sort"] == k
        arrow = "▼" if p["dir"] == "desc" else "▲"
        attr = f'data-sort="{k}"' if k else ""
        th.append(f'<th class="{"num" if k not in ("name",) else ""} {"act" if active else ""}" {attr}>'
                  f'{label}{f"<i>{arrow}</i>" if active and k else ""}</th>')
    return f"""
    <div class="tbl-wrap">
      <table class="tbl">
        <thead><tr><th class="c-chk"><input type="checkbox" id="chk-all" aria-label="Выбрать все"></th><th class="c-star"></th>{''.join(th)}<th class="c-go"></th></tr></thead>
        <tbody>{''.join(body)}</tbody>
      </table>
    </div>
    <div class="tbl-foot"><span>Показано <b>{len(rows)}</b> выпусков · горизонт {p['horizon']:g} лет · метрика <b>{p['metric']}</b></span>
    <span class="src">{'Мосбиржа ISS · TQOB' if not ST.ofz_error else 'Посевные данные (сеть недоступна)'}</span></div>"""


@router.get("/frag/corp", response_class=HTMLResponse)
async def render_corp(r: Request) -> str:
    """Таблица корпоративных облигаций для HTMX-подмены."""
    p = params(r)
    rows = view_corp(p)
    watch = {w["secid"] for w in q("SELECT * FROM watch")}
    lead = select(ST.corp_bonds, p["horizon"], p["minturn"], p["metric"])
    lead_id = lead[0].secid if lead else ""
    if not rows:
        return ('<div class="empty"><b>Ничего не найдено</b>'
                '<span>Ослабьте фильтр ликвидности или увеличьте горизонт.</span></div>')
    body = []
    for b in rows:
        d = b.discount
        tone = "t-gold" if d >= 25 else "t-amber" if d >= 12 else "t-cyan" if d >= 5 else "t-slate"
        star = "on" if b.secid in watch else ""
        crown = '<span class="crown" title="Лидер по выбранной метрике">◆</span>' if b.secid == lead_id else ""
        soon = b.days_to_coupon <= 7
        kind = (b.bond_type or "Корп. облигация").replace("Облигация с ", "")
        body.append(f"""
        <tr class="row" data-secid="{b.secid}" tabindex="0">
          <td class="c-chk"><input type="checkbox" class="chk" data-secid="{b.secid}" aria-label="Выбрать {escape(b.name)}"></td>
          <td class="c-star"><button class="star {star}" data-watch="{b.secid}" title="В наблюдение" aria-label="Наблюдать">★</button></td>
          <td class="c-name"><div class="nm" title="{escape(b.issuer)}">{escape(b.name)}{crown}</div>
            <div class="sub">{b.secid} · {escape(kind)}</div></td>
          <td class="num">{b.price:.2f}<span class="unit">%</span></td>
          <td class="num"><span class="pill {tone}">{'-' if d >= 0 else '+'}{abs(d):.1f}%</span></td>
          <td class="num strong">{b.ytm:.2f}<span class="unit">%</span></td>
          <td class="num">{b.coupon_pct:.2f}<span class="unit">%</span></td>
          <td class="num {'soon' if soon else ''}">{b.days_to_coupon}<span class="unit">дн</span></td>
          <td class="num">{b.years:.1f}</td>
          <td class="num">{b.turnover/1e6:.0f}</td>
          <td class="num">{b.list_level}</td>
          <td class="c-go"><span class="chev">›</span></td>
        </tr>""")
    heads = [("name", "Выпуск"), ("price", "Цена"), ("discount", "Дисконт"), ("ytm", "YTM"),
             ("coupon", "Купон %"), ("", "До купона"), ("years", "Лет"),
             ("turnover", "Оборот, млн"), ("listing", "Листинг")]
    th = []
    for k, label in heads:
        active = p["sort"] == k
        arrow = "▼" if p["dir"] == "desc" else "▲"
        attr = f'data-sort="{k}"' if k else ""
        th.append(f'<th class="{"num" if k not in ("name",) else ""} {"act" if active else ""}" {attr}>'
                  f'{label}{f"<i>{arrow}</i>" if active and k else ""}</th>')
    return f"""
    <div class="tbl-wrap">
      <table class="tbl">
        <thead><tr><th class="c-chk"><input type="checkbox" id="chk-all" aria-label="Выбрать все"></th><th class="c-star"></th>{''.join(th)}<th class="c-go"></th></tr></thead>
        <tbody>{''.join(body)}</tbody>
      </table>
    </div>
    <div class="tbl-foot"><span>Показано <b>{len(rows)}</b> выпусков · горизонт {p['horizon']:g} лет · метрика <b>{p['metric']}</b></span>
    <span class="src">{'Мосбиржа ISS · TQCB' if not ST.corp_error else 'Посевные данные (сеть недоступна)'}</span></div>"""


@router.get("/frag/crypto", response_class=HTMLResponse)
async def render_crypto(r: Request) -> str:
    """Таблица спредов и котировок по биржам."""
    p = params(r)
    sp = spreads(ST.tickers, FEE_RATE)
    raw = spreads(ST.tickers, 0.0)
    max_gross = raw[0]["gross"] if raw else 0.0
    if p["q"]:
        sp = [s for s in sp if p["q"] in s["symbol"].lower()]
    best = {s["symbol"]: s for s in sp}
    bars = []
    for sym, s in best.items():
        w = max(2, min(100, abs(s["net"]) / max(0.01, p["spread"]) * 50))
        good = s["net"] >= p["spread"]
        bars.append(f"""
        <div class="sp-row">
          <div class="sp-sym">{escape(sym)}</div>
          <div class="sp-track"><div class="sp-fill {'ok' if good else 'idle'}" style="width:{w:.1f}%"></div>
            <div class="sp-mark" style="left:50%"></div></div>
          <div class="sp-val {'ok' if good else ''}">{s['net']:+.3f}%</div>
          <div class="sp-route">{s['buy']} → {s['sell']}</div>
        </div>""")
    rows = []
    for s in sp[:14]:
        good = s["net"] >= p["spread"]
        rows.append(f"""
        <tr class="row {'hit' if good else ''}">
          <td class="c-name"><div class="nm">{escape(s['symbol'])}</div></td>
          <td>{s['buy']}</td><td class="num">{s['ask']:,.2f}</td>
          <td>{s['sell']}</td><td class="num">{s['bid']:,.2f}</td>
          <td class="num">{s['gross']:+.3f}%</td>
          <td class="num strong {'ok' if good else 'dim'}">{s['net']:+.3f}%</td>
        </tr>""")
    info = ''
    if p["q"] and not sp:
        info = (f'<div class="note warn">Поиск «{escape(p["q"])}» не дал спредов. '
                f'Очистите поле поиска, чтобы увидеть все пары.</div>')
    elif not any(s["net"] >= p["spread"] for s in sp):
        info = (f'<div class="note warn">Возможностей выше порога {p["spread"]:.3f}% нет: '
                f'максимальный валовый спред {max_gross:+.3f}%, комиссия {2 * FEE_RATE * 100:.3f}% '
                f'(в обе стороны). Таблица ниже показывает все котировки.</div>')
    return f"""
    <div class="sp-bars">{''.join(bars)}</div>
    {info}
    <div class="tbl-wrap short">
      <table class="tbl">
        <thead><tr><th>Пара</th><th>Купить</th><th class="num">Ask</th><th>Продать</th><th class="num">Bid</th><th class="num">Валовый</th><th class="num">Чистый</th></tr></thead>
        <tbody>{''.join(rows) or '<tr><td colspan="7" class="dim">Нет данных</td></tr>'}</tbody>
      </table>
    </div>
    <div class="tbl-foot"><span>Комиссия учтена дважды: {FEE_RATE*100:.2f}% × 2 · порог <b>{p['spread']:.2f}%</b></span>
    <span class="src">{'ccxt · ' + ', '.join(CRYPTO_EXCHANGES) if not ST.crypto_error else 'Посевные данные (биржи недоступны)'}</span></div>"""


def _calc_html(r: Request, bonds: list, fallback: list) -> str:
    """Общий рендер калькулятора для ОФЗ и корпоративных облигаций."""
    p = params(r)
    ranked = select(bonds, p["horizon"], p["minturn"], p["metric"])
    # Калькулятор не должен пустовать из-за жёстких фильтров таблицы:
    # при отсутствии выборки берём любой выпуск из текущего снимка.
    if not ranked:
        ranked = select(bonds, 30, 0, "ytm") or fallback
    secid = r.query_params.get("secid")
    b = next((x for x in ranked if x.secid == secid), None) if secid else (ranked[0] if ranked else None)
    if not b:
        return '<div class="empty"><b>Нет выпуска для расчёта</b><span>Измените фильтры.</span></div>'
    budgets = [p["budget"], p["budget"] * 2, p["budget"] * 3]
    cards, maxv = [], 1
    data = []
    for bud in budgets:
        reg = simulate(b, bud, "regular", p["mode"], p["commission"])
        iis = simulate(b, bud, "iis", p["mode"], p["commission"])
        data.append((bud, reg, iis))
        maxv = max(maxv, iis["total"])
    for bud, reg, iis in data:
        gain = iis["total"] - reg["final"]
        cards.append(f"""
        <div class="calc-card">
          <div class="calc-head"><span class="calc-bud">{money(bud)} ₽</span><span class="calc-gain">+{money(gain)} ₽</span></div>
          <div class="calc-bars">
            <div class="cb"><span class="cb-l">Обычный</span><div class="cb-t"><div class="cb-f reg" style="width:{reg['final']/maxv*100:.1f}%"></div></div><span class="cb-v">{money(reg['final'])}</span></div>
            <div class="cb"><span class="cb-l">ИИС-3</span><div class="cb-t"><div class="cb-f iis" style="width:{iis['total']/maxv*100:.1f}%"></div></div><span class="cb-v">{money(iis['total'])}</span></div>
          </div>
          <div class="calc-meta">
            <span>{reg['bonds_in']} → <b>{iis['bonds_out']}</b> шт</span>
            <span>CAGR <b class="ok">{iis['cagr']:.2f}%</b> / {reg['cagr']:.2f}%</span>
            <span>Вычет <b>{money(iis['deduction'])} ₽</b></span>
            <span>НДФЛ купонов <b>{money(reg['tax'])} ₽</b></span>
          </div>
        </div>""")
    return f"""
    <div class="calc-top">
      <div><span class="lbl">Выпуск</span><b>{escape(b.name)}</b> <span class="dim">{b.secid}</span></div>
      <div><span class="lbl">Погашение</span><b>{b.maturity}</b> <span class="dim">{b.years:.1f} лет · {b.n_coupons} купонов</span></div>
      <div><span class="lbl">Вход</span><b>{b.full_price:,.2f} ₽</b> <span class="dim">цена {b.price:.2f}% + НКД {b.accrued:.2f}</span></div>
      <div><span class="lbl">Модель</span><b>{p['mode']}</b> <span class="dim">реинвест в тот же выпуск</span></div>
    </div>
    <div class="calc-grid">{''.join(cards)}</div>"""


@router.get("/frag/calc", response_class=HTMLResponse)
async def render_calc(r: Request) -> str:
    """Сравнение обычного счёта и ИИС-3 для трёх бюджетов (ОФЗ)."""
    return _calc_html(r, ST.bonds, seed_bonds())


@router.get("/frag/corp_calc", response_class=HTMLResponse)
async def render_corp_calc(r: Request) -> str:
    """Тот же расчёт для корпоративных облигаций."""
    return _calc_html(r, ST.corp_bonds, seed_corp())


def _ladder_html(r: Request, bonds: list) -> str:
    """Общий рендер лесенки погашений для ОФЗ и корп. облигаций."""
    p = params(r)
    pool = select(bonds, p["horizon"] + 1.5, p["minturn"], p["metric"])
    rows = ladder(pool, p["horizon"], p["rungs"], p["budget"], p["metric"], p["commission"])
    if not rows:
        return '<div class="empty"><b>Не удалось построить лесенку</b><span>Увеличьте горизонт.</span></div>'
    total = sum(x["final"] for x in rows)
    ded = min(p["budget"], IIS_CAP) * NDFL
    items = []
    for x in rows:
        left = x["years"] / max(p["horizon"], 1) * 100
        items.append(f"""
        <div class="rung" data-secid="{x['secid']}" tabindex="0">
          <div class="rung-line"><div class="rung-dot" style="left:{min(98,left):.1f}%"></div></div>
          <div class="rung-body">
            <div class="rung-t"><b>{x['name']}</b><span class="dim">{x['maturity']} · {x['years']:.1f} лет</span></div>
            <div class="rung-n">
              <span>YTM <b>{x['ytm']:.2f}%</b></span><span>Цена <b>{x['price']:.2f}%</b></span>
              <span>Вложено <b>{money(x['budget'])} ₽</b></span><span>{x['bonds_in']} шт → <b>{money(x['final'])} ₽</b></span>
              <span class="ok">CAGR {x['cagr']:.2f}%</span>
            </div>
          </div>
        </div>""")
    warn = ('<div class="note warn">Горизонт меньше 5 лет — минимального срока ИИС-3. '
            'Ранние погашения нельзя выводить без потери льгот: реинвестируйте внутри счёта.</div>'
            if p["horizon"] < 5 else '')
    return f"""
    {warn}
    <div class="rungs">{''.join(items)}</div>
    <div class="ladder-sum">
      <div><span class="lbl">Ступеней</span><b>{len(rows)}</b></div>
      <div><span class="lbl">Бюджет</span><b>{money(p['budget'])} ₽</b></div>
      <div><span class="lbl">Сумма итогов ступеней</span><b>{money(total)} ₽</b><span class="dim">даты разные</span></div>
      <div><span class="lbl">Вычет на взносы</span><b class="ok">{money(ded)} ₽</b></div>
    </div>"""


@router.get("/frag/ladder", response_class=HTMLResponse)
async def render_ladder(r: Request) -> str:
    """Лесенка погашений под горизонт внутри ИИС-3 (ОФЗ)."""
    return _ladder_html(r, ST.bonds)


@router.get("/frag/corp_ladder", response_class=HTMLResponse)
async def render_corp_ladder(r: Request) -> str:
    """Лесенка погашений корпоративных облигаций."""
    return _ladder_html(r, ST.corp_bonds)
