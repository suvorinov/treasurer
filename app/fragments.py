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
from .pipeline import fragment as pipeline_fragment
from .pipeline import snapshot as pipeline_snapshot
from .research import CRYPTO_LIVE_TAGS, crypto_live_snapshot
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
    high_yield = sum(1 for b in rows if b.ytm >= 50)
    for b in rows:
        d = b.discount
        tone = "t-gold" if d >= 25 else "t-amber" if d >= 12 else "t-cyan" if d >= 5 else "t-slate"
        star = "on" if b.secid in watch else ""
        crown = '<span class="crown" title="Лидер по выбранной метрике">◆</span>' if b.secid == lead_id else ""
        soon = b.days_to_coupon <= 7
        kind = (b.bond_type or "Корп. облигация").replace("Облигация с ", "")
        risk = (' title="Высокая доходность: distressed или амортизация; '
                'ISS YTM может отличаться от простой формулы — проверьте график платежей"'
                if b.ytm >= 50 else "")
        body.append(f"""
        <tr class="row" data-secid="{b.secid}" tabindex="0">
          <td class="c-chk"><input type="checkbox" class="chk" data-secid="{b.secid}" aria-label="Выбрать {escape(b.name)}"></td>
          <td class="c-star"><button class="star {star}" data-watch="{b.secid}" title="В наблюдение" aria-label="Наблюдать">★</button></td>
          <td class="c-name"><div class="nm" title="{escape(b.issuer)}">{escape(b.name)}{crown}</div>
            <div class="sub">{b.secid} · {escape(kind)}</div></td>
          <td class="num">{b.price:.2f}<span class="unit">%</span></td>
          <td class="num"><span class="pill {tone}">{'-' if d >= 0 else '+'}{abs(d):.1f}%</span></td>
          <td class="num strong"{risk}>{b.ytm:.2f}<span class="unit">%</span></td>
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
    <span class="src">{'Мосбиржа ISS · TQCB' if not ST.corp_error else 'Посевные данные (сеть недоступна)'}</span>
    {f'<span class="warn">YTM ≥ 50%: {high_yield} distressed/амортиз. — проверьте cash-flow</span>' if high_yield else ''}</div>"""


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


def _crl_cls(value) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "flat"
    return "up" if number > 0 else ("down" if number < 0 else "flat")


def _crl_age(sec) -> str:
    if sec is None:
        return "—"
    try:
        sec = int(sec)
    except (TypeError, ValueError):
        return "—"
    if sec >= 3600:
        return f"{sec // 3600} ч {sec % 3600 // 60} мин"
    if sec >= 60:
        return f"{sec // 60} мин"
    return f"{sec} сек"


def crypto_live_fragment(snap: dict) -> str:
    """HTML-содержимое live-радара; без побочных эффектов и сетевых вызовов."""
    fresh = snap.get("freshness") or {}
    status = str(fresh.get("status") or "missing")
    fcls = {"ok": "ok", "stale": "stale", "error": "error"}.get(status, "")
    warn = ""
    if status != "ok":
        error = str(fresh.get("error") or "")
        built = str(snap.get("built_at") or "")
        if status == "missing":
            title = "Снимок live-радара ещё не опубликован."
            hint = ("Запустите <code>scripts/crypto_live.py</code> или подключите "
                    "cron-цикл <code>scripts/crypto_cron.sh</code>.")
        elif status == "stale":
            title = "Снимок live-радара устарел."
            hint = (f"Последняя публикация {built[:16].replace('T', ' ') if built else '—'} UTC"
                    f" · {_crl_age(fresh.get('age_sec'))} назад. Проверьте коллектор; "
                    "показан последний успешный срез.")
        elif status == "error":
            title = "Ошибка обновления live-радара."
            hint = "Показан последний успешный срез. Проверьте лог коллектора."
        else:
            title = "Статус свежести live-радара неизвестен."
            hint = "В снимке нет корректного времени публикации."
        error_html = f' <span class="dim">{escape(error)}</span>' if error else ""
        warn = (f'<div class="fresh-warn{" error" if status == "error" else ""}">'
                f'<b>{title}</b> {hint}{error_html}</div>')

    summary = snap.get("summary") or {}
    meta = snap.get("meta") or {}
    filters = snap.get("filters") or {}
    tag = str(filters.get("tag") or "")
    total = int(snap.get("total") or 0)
    shown = int(snap.get("shown") or 0)
    as_of = str(snap.get("as_of") or "")
    mode_label = str(snap.get("mode_label") or "—")
    breadth = summary.get("breadth_s", "—")
    median_1h = summary.get("median_1h_s", "—")
    btc_1h = summary.get("btc_1h_s", "—")
    best = summary.get("best_15m") if isinstance(summary.get("best_15m"), dict) else {}
    worst = summary.get("worst_15m") if isinstance(summary.get("worst_15m"), dict) else {}

    chips = [f'<button type="button" class="crl-chip {"on" if not tag else ""}" '
             f'data-crl-tag="">Все <b>{total}</b></button>']
    for key in snap.get("tag_order") or []:
        label, cls, title = CRYPTO_LIVE_TAGS.get(key, (key, "t-slate", key))
        count = int((snap.get("tag_counts") or {}).get(key, 0))
        chips.append(
            f'<button type="button" class="crl-chip {"on" if tag == key else ""}" '
            f'data-crl-tag="{escape(key)}" title="{escape(title)}">'
            f'{escape(label)} <b>{count}</b></button>')

    sort = str(filters.get("sort") or "qvol_24h_m")
    order = str(filters.get("order") or "desc")

    def th(key: str, label: str, numeric: bool = True) -> str:
        active = sort == key
        arrow = ("▼" if order == "desc" else "▲") if active else ""
        cls = " ".join(part for part in ("num" if numeric else "", "act" if active else "") if part)
        return (f'<th class="{cls}" data-crl-sort="{key}" '
                f'title="Сортировать: {escape(label)}">{escape(label)}'
                f'{f"<i>{arrow}</i>" if arrow else ""}</th>')

    body = []
    for row in snap.get("rows") or []:
        tags_html = "".join(
            f'<span class="crl-tag {escape(str(tag_meta.get("cls") or "t-slate"))}" '
            f'title="{escape(str(tag_meta.get("title") or ""))}">'
            f'{escape(str(tag_meta.get("label") or ""))}</span>'
            for tag_meta in (row.get("tags_meta") or []) if isinstance(tag_meta, dict))
        body.append(f"""
        <tr class="crl-row">
          <td class="dim">{int(row.get('rank') or 0)}</td>
          <td class="c-name"><div class="nm">{escape(str(row.get('base') or '—'))}</div>
            <div class="sub">{escape(str(row.get('symbol') or ''))}</div></td>
          <td class="num strong">{row.get('price_s', '—')}</td>
          <td class="num {row.get('change_24h_cls', 'flat')}">{row.get('change_24h_s', '—')}</td>
          <td class="num {row.get('ret_1m_cls', 'flat')}">{row.get('ret_1m_s', '—')}</td>
          <td class="num {row.get('ret_5m_cls', 'flat')}">{row.get('ret_5m_s', '—')}</td>
          <td class="num {row.get('ret_15m_cls', 'flat')}">{row.get('ret_15m_s', '—')}</td>
          <td class="num {row.get('ret_1h_cls', 'flat')}">{row.get('ret_1h_s', '—')}</td>
          <td class="num {row.get('rs_cls', 'flat')}">{row.get('rs_s', '—')}</td>
          <td class="num">{row.get('qvol_s', '—')}</td>
          <td class="num {row.get('vol_z_cls', 'flat')}">{row.get('vol_z_s', '—')}</td>
          <td class="num dim">{row.get('vol_1h_s', '—')}</td>
          <td class="num {row.get('spread_cls', 'flat')}">{row.get('spread_s', '—')}</td>
          <td class="num {row.get('x_spread_cls', 'flat')}">{row.get('x_spread_s', '—')}</td>
          <td class="num {row.get('funding_cls', 'flat')}">{row.get('funding_s', '—')}</td>
          <td class="num {row.get('oi_cls', 'flat')}">{row.get('oi_s', '—')}</td>
          <td><div class="crl-tags">{tags_html or '<span class="dim">—</span>'}</div></td>
        </tr>""")

    errors = meta.get("errors") if isinstance(meta.get("errors"), list) else []
    err_note = ""
    if errors:
        head = "; ".join(escape(str(item)) for item in errors[:3])
        more = f" · ещё {len(errors) - 3}" if len(errors) > 3 else ""
        err_note = f'<div class="note warn">Часть запросов не удалась: {head}{more}</div>'
    caveats = "".join(f"<li>{escape(item)}</li>" for item in (snap.get("caveats") or []))
    secondary = str(snap.get("secondary") or "")
    primary = str(snap.get("primary") or "")
    source = " + ".join(part for part in (primary, secondary) if part) or "ccxt"
    mode_cls = "up" if snap.get("mode") == "live" else "flat"
    age_title = (f"Возраст снимка: {_crl_age(fresh.get('age_sec'))}"
                 f" · TTL {fresh.get('ttl_sec', '—')} c")

    return f"""
    {warn}
    <div class="crl-status" id="crl-status" data-shown="{shown}" data-total="{total}">
      <span class="fresh {fcls}" id="crl-fresh" data-status="{status}" title="{escape(age_title)}">{escape(str(fresh.get('label') or status))}</span>
      <span class="cnt">срез {escape(as_of[:19].replace('T', ' ') if as_of else '—')} UTC</span>
      <span class="dim">режим <b class="{mode_cls}">{escape(mode_label)}</b> · {escape(source)}</span>
      <span class="dim">бары: {int(meta.get('with_bars') or 0)}/{int(meta.get('selected') or total)} · деривативы: {int(meta.get('with_derivatives') or 0)}</span>
    </div>

    <div class="crl-chips">{''.join(chips)}</div>

    <div class="crl-stats">
      <div class="crl-stat"><span>Широта 24h</span>
        <b class="{_crl_cls(summary.get('breadth_pct'))}">{escape(str(breadth))}</b>
        <small>{int(summary.get('advancers') or 0)} ↑ / {int(summary.get('decliners') or 0)} ↓</small></div>
      <div class="crl-stat"><span>Медиана 1h</span>
        <b class="{_crl_cls(summary.get('median_1h_pct'))}">{escape(str(median_1h))}</b>
        <small>BTC {escape(str(btc_1h))}</small></div>
      <div class="crl-stat"><span>Объёмные всплески</span>
        <b class="up">{int(summary.get('volume_spikes') or 0)}</b>
        <small>BRK {int(summary.get('breakouts') or 0)} · DUMP {int(summary.get('dumps') or 0)}</small></div>
      <div class="crl-stat"><span>Funding ≥ 30%</span>
        <b class="flat">{int(summary.get('high_funding') or 0)}</b>
        <small>OI-всплески {int(summary.get('oi_spikes') or 0)}</small></div>
      <div class="crl-stat"><span>Лучший 15m</span>
        <b class="up">{escape(str(best.get('base') or '—'))} {escape(str(best.get('value_s') or '—'))}</b>
        <small>худший {escape(str(worst.get('base') or '—'))} {escape(str(worst.get('value_s') or '—'))}</small></div>
    </div>

    <div class="tbl-wrap crl-table-wrap">
      <table class="tbl crl-table">
        <thead><tr>
          {th('rank', '#')}
          <th>Монета</th>
          {th('price', 'Цена')}
          {th('change_24h_pct', '24h')}
          {th('ret_1m_pct', '1m')}
          {th('ret_5m_pct', '5m')}
          {th('ret_15m_pct', '15m')}
          {th('ret_1h_pct', '1h')}
          {th('rs_btc_1h_pct', 'RS BTC')}
          {th('qvol_24h_m', 'Оборот $M')}
          {th('vol_z', 'Vol z')}
          {th('vol_1h_pct', 'Vol 1h')}
          {th('spread_bps', 'Спред bps')}
          {th('x_spread_bps', 'X-spr bps')}
          {th('funding_ann_pct', 'Funding ann')}
          {th('oi_change_1h_pct', 'OI 1h')}
          <th>Теги</th>
        </tr></thead>
        <tbody>{''.join(body) or f'<tr><td colspan="17" class="dim">Нет пар по текущему фильтру. Очистите поиск или тег.</td></tr>'}</tbody>
      </table>
    </div>
    <div class="tbl-foot">
      <span>Показано <b>{shown}</b> из <b>{total}</b> · сортировка <b>{escape(sort)}</b> {escape(order)} · TTL {int(fresh.get('ttl_sec') or 0)} c</span>
      <span class="src">{escape(source)} · публичные данные · без ключей и ордеров</span>
    </div>
    {err_note}
    <details class="crl-caveats">
      <summary>Ограничения и методика</summary>
      <ul>{caveats}</ul>
    </details>"""


def render_crypto_live(r: Request) -> str:
    """Фрагмент live-радара: query-параметры фильтруют только опубликованный снимок."""
    qp = r.query_params
    snap = crypto_live_snapshot(
        q=qp.get("q", ""),
        sort=qp.get("sort", "qvol_24h_m"),
        order=qp.get("order", "desc"),
        tag=qp.get("tag", ""),
        min_qvol=qp.get("min_qvol", 0.0),
        limit=qp.get("limit", 60),
    )
    return crypto_live_fragment(snap)


@router.get("/frag/pipeline", response_class=HTMLResponse)
async def render_pipeline_frag() -> str:
    """Статус пайплайна для глобальной панели и индикатора в шапке."""
    return pipeline_fragment(pipeline_snapshot())


@router.get("/frag/crypto_live", response_class=HTMLResponse)
async def render_crypto_live_frag(r: Request) -> str:
    """HTML-фрагмент live-радара для polling с /crypto."""
    return render_crypto_live(r)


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
