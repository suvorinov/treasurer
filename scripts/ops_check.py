#!/usr/bin/env python3
"""Проверка свежести сбора и внешние алерты.

Читает только опубликованные артефакты: `freshness.json`, `crypto_radar.json`,
heartbeat-файлы и lock-файлы. Ничего не пересчитывает и не меняет `/api/state`.

Алерты (опционально):
  ALERT_WEBHOOK_URL              POST JSON {"text": "..."} (Slack-совместимо)
  ALERT_TELEGRAM_BOT_TOKEN       токен бота
  ALERT_TELEGRAM_CHAT_ID         chat_id получателя

Значения также читаются из `.env` в корне проекта, но переменные окружения
имеют приоритет. Повторные одинаковые алерты подавляются на 6 часов.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LATEST = ROOT / "data" / "research" / "latest"
HEARTBEATS = ROOT / "data" / "research" / "heartbeats"
SIGNAL_LOCK = ROOT / "data" / "research" / "signal.lock"
REFRESH_LOCK = ROOT / "data" / "research" / "refresh.lock"
RADAR_LOCK = ROOT / "scripts" / "intraday_data" / "crypto_live.lock"
RADAR_FILE = LATEST / "crypto_radar.json"
STATE = ROOT / "data" / "research" / "alert_state.json"

SIGNAL_DATASETS = ("intraday_signal", "intraday_ledger")
ANALYTICS_DATASETS = (
    "today_v3", "forecast_v3", "alt_stats",
    "attractiveness", "plan", "actions",
)
RADAR_TTL = 90
REPEAT_SEC = 6 * 3600


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def load_json(path: Path, default):
    if not path.is_file():
        return default
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default
    return data


def _age(value: object) -> int | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return max(0, int((datetime.now(timezone.utc) - dt).total_seconds()))
    except ValueError:
        return None


def _meta_age(meta: dict) -> tuple[int | None, str]:
    """Для intraday-срезов возраст честнее считать от as_of, для дневных — от built_at."""
    as_of = str(meta.get("as_of") or "").strip()
    built_at = str(meta.get("built_at") or "").strip()
    if as_of and ("T" in as_of or " " in as_of):
        age = _age(as_of)
        if age is not None:
            return age, "as_of"
    return _age(built_at), "built_at"


def fmt_age(sec: int | None) -> str:
    if sec is None:
        return "—"
    if sec < 90:
        return f"{sec} с"
    if sec < 5400:
        return f"{sec // 60} мин"
    if sec < 3 * 86400:
        return f"{sec // 3600} ч"
    return f"{sec // 86400} д"


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _lock_state(path: Path, stale_after: int) -> dict:
    if not path.is_file():
        return {"exists": False, "running": False, "pid": None, "age_sec": None}
    try:
        age = max(0, int(time.time() - path.stat().st_mtime))
    except OSError:
        return {"exists": False, "running": False, "pid": None, "age_sec": None}
    pid = None
    try:
        first = path.read_text(encoding="utf-8").splitlines()[0].strip()
        if first.isdigit():
            pid = int(first)
    except (OSError, IndexError):
        pass
    running = _pid_alive(pid) if pid is not None else age <= stale_after
    return {"exists": True, "running": running, "pid": pid, "age_sec": age}


def _load_dotenv() -> None:
    path = ROOT / ".env"
    if not path.is_file():
        return
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key:
            os.environ.setdefault(key, value)


def _channels() -> list[str]:
    channels = []
    if os.getenv("ALERT_WEBHOOK_URL", "").strip():
        channels.append("webhook")
    token = (os.getenv("ALERT_TELEGRAM_BOT_TOKEN")
             or os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
    chat = (os.getenv("ALERT_TELEGRAM_CHAT_ID")
            or os.getenv("TELEGRAM_CHAT_ID") or "").strip()
    if token and chat:
        channels.append("telegram")
    return channels


def _post_json(url: str, payload: dict) -> None:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url, data=body, method="POST",
        headers={"Content-Type": "application/json; charset=utf-8"},
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        if resp.status >= 300:
            raise RuntimeError(f"HTTP {resp.status}")


def _post_form(url: str, payload: dict) -> None:
    body = urllib.parse.urlencode(payload).encode("utf-8")
    req = urllib.request.Request(
        url, data=body, method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        if resp.status >= 300:
            raise RuntimeError(f"HTTP {resp.status}")


def send_alert(text: str) -> tuple[bool, list[str]]:
    """Отправляет текст во все настроенные каналы. Ошибки не роняют проверку.

    Успех хотя бы одного канала считается доставкой: иначе неверно
    настроенный второй канал заставлял бы повторять рабочий алерт каждые
    5 минут. Ошибки каналов печатаются в stderr.
    """
    used: list[str] = []
    webhook = os.getenv("ALERT_WEBHOOK_URL", "").strip()
    if webhook:
        try:
            _post_json(webhook, {"text": text})
            used.append("webhook")
        except Exception as exc:  # noqa: BLE001 - алерт не должен ломать cron
            print(f"alert webhook failed: {exc}", file=sys.stderr)
    token = (os.getenv("ALERT_TELEGRAM_BOT_TOKEN")
             or os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
    chat = (os.getenv("ALERT_TELEGRAM_CHAT_ID")
            or os.getenv("TELEGRAM_CHAT_ID") or "").strip()
    if token and chat:
        try:
            _post_form(f"https://api.telegram.org/bot{token}/sendMessage", {
                "chat_id": chat,
                "text": text[:3500],
                "disable_web_page_preview": "true",
            })
            used.append("telegram")
        except Exception as exc:  # noqa: BLE001
            print(f"alert telegram failed: {exc}", file=sys.stderr)
    return bool(used), used


def collect() -> tuple[list[str], list[str]]:
    problems: list[str] = []
    infos: list[str] = []
    fresh = load_json(LATEST / "freshness.json", {})
    datasets = fresh.get("datasets") if isinstance(fresh, dict) else {}
    if not isinstance(datasets, dict):
        datasets = {}

    signal_lock = _lock_state(SIGNAL_LOCK, 900)
    refresh_lock = _lock_state(REFRESH_LOCK, 3600)
    radar_lock = _lock_state(RADAR_LOCK, 120)
    signal_running = signal_lock["running"]
    refresh_running = refresh_lock["running"]
    radar_running = radar_lock["running"]
    radar_busy = radar_running and (radar_lock["age_sec"] or 0) <= 300

    if signal_running:
        infos.append(f"signal: обновление выполняется ({fmt_age(signal_lock['age_sec'])})")
        if (signal_lock["age_sec"] or 0) > 900:
            problems.append(f"signal: обновление идёт слишком долго ({fmt_age(signal_lock['age_sec'])})")
    elif signal_lock["exists"]:
        problems.append(f"signal: lock остался от завершившегося процесса ({fmt_age(signal_lock['age_sec'])})")

    if refresh_running:
        infos.append(f"analytics: обновление выполняется ({fmt_age(refresh_lock['age_sec'])})")
        if (refresh_lock["age_sec"] or 0) > 3600:
            problems.append(f"analytics: обновление идёт слишком долго ({fmt_age(refresh_lock['age_sec'])})")
    elif refresh_lock["exists"]:
        problems.append(
            f"analytics: lock остался от завершившегося процесса ({fmt_age(refresh_lock['age_sec'])})")

    for name in (*SIGNAL_DATASETS, *ANALYTICS_DATASETS):
        meta = datasets.get(name) if isinstance(datasets.get(name), dict) else {}
        if (name in SIGNAL_DATASETS and signal_running) or \
           (name in ANALYTICS_DATASETS and refresh_running):
            continue
        if not meta:
            problems.append(f"{name}: нет данных в freshness.json")
            continue
        status = str(meta.get("status") or "missing")
        try:
            ttl = int(meta.get("ttl_sec") or 0)
        except (TypeError, ValueError):
            ttl = 0
        age, basis = _meta_age(meta)
        as_of = str(meta.get("as_of") or "—")
        error = str(meta.get("error") or "")
        if status == "error":
            problems.append(f"{name}: ошибка — {error or 'без описания'}")
        elif status not in ("ok", "stale"):
            problems.append(f"{name}: статус {status}")
        elif status == "stale" or (ttl > 0 and age is not None and age > ttl):
            suffix = " (as_of)" if basis == "as_of" else ""
            problems.append(
                f"{name}: устарело {fmt_age(age)}{suffix} при TTL {fmt_age(ttl)}, as_of {as_of}"
            )
        elif age is None:
            problems.append(f"{name}: не удалось определить возраст, as_of {as_of}")

    radar = load_json(RADAR_FILE, {})
    if not isinstance(radar, dict) or not radar:
        if radar_busy:
            infos.append("radar: первый снимок ещё собирается")
        else:
            problems.append("radar: снимок ещё не опубликован")
    else:
        age = _age(radar.get("built_at") or radar.get("as_of"))
        try:
            ttl = int(radar.get("ttl_sec") or RADAR_TTL)
        except (TypeError, ValueError):
            ttl = RADAR_TTL
        meta = radar.get("meta") if isinstance(radar.get("meta"), dict) else {}
        errors = meta.get("errors") if isinstance(meta.get("errors"), list) else []
        if str(radar.get("mode")) == "error" or radar.get("error"):
            problems.append(f"radar: ошибка — {radar.get('error') or 'режим error'}")
        elif age is None or age > max(ttl * 2, 180):
            # После сна/выключения снимок законно старый, пока идёт первый
            # цикл. Не шумим, но зависший цикл всё равно попадёт в алерт.
            if not radar_busy:
                problems.append(f"radar: снимок устарел ({fmt_age(age)} при TTL {fmt_age(ttl)})")
        elif errors:
            infos.append(f"radar: ошибок API {len(errors)}")
        else:
            infos.append(f"radar: свежо ({fmt_age(age)})")
    if radar_running:
        if (radar_lock["age_sec"] or 0) > 300:
            problems.append(f"radar: цикл идёт слишком долго ({fmt_age(radar_lock['age_sec'])})")
        else:
            infos.append(f"radar: цикл выполняется ({fmt_age(radar_lock['age_sec'])})")

    hb = load_json(HEARTBEATS / "signal.json", {})
    if isinstance(hb, dict) and hb:
        hb_status = str(hb.get("status") or "")
        hb_age = _age(hb.get("updated_at"))
        if hb_status == "error" and not signal_running:
            last_ok = str(hb.get("last_success_at") or "")
            infos.append(
                f"signal: последняя попытка с ошибкой — {str(hb.get('error') or '')[:160]}; "
                f"последний успех {last_ok or '—'}"
            )
        elif hb_status == "running" and not signal_running and (hb_age or 0) > 900:
            problems.append(f"signal: heartbeat завис в running ({fmt_age(hb_age)})")

    return problems, infos


def _signature(problems: list[str]) -> str:
    """Стабильный ключ проблемы: возраст и таймстемпы не должны менять подпись.

    Иначе «устарело 25 мин» и «устарело 30 мин» считались бы разными
    проблемами и дедупликация алертов на 6 часов не работала бы.
    """
    normalized = []
    for item in problems:
        text = re.sub(r"\d+", "#", item)
        normalized.append(text.strip())
    return hashlib.sha256("\n".join(normalized).encode("utf-8")).hexdigest()[:16]


def _message(problems: list[str], infos: list[str]) -> str:
    lines = [f"[Казначей] сбор данных: внимание ({len(problems)})"]
    lines.extend(f"- {item}" for item in problems)
    if infos:
        lines.append("В работе: " + "; ".join(infos))
    lines.append(f"Проверено: {now_iso()}")
    return "\n".join(lines)


def _save_state(state: dict, path: Path = STATE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _merge_state(previous: dict, **fields) -> dict:
    state = previous if isinstance(previous, dict) else {}
    return {**state, **fields}


def _as_float(value: object) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def main() -> int:
    ap = argparse.ArgumentParser(description="Проверить свежесть сбора и отправить алерты")
    ap.add_argument("--quiet", action="store_true", help="печатать только проблемы")
    ap.add_argument("--json", action="store_true", help="вывести отчёт в JSON")
    ap.add_argument("--no-send", action="store_true", help="не отправлять внешние алерты")
    ap.add_argument("--state", type=Path, default=STATE, help="файл состояния дедупликации")
    args = ap.parse_args()

    _load_dotenv()
    problems, infos = collect()
    channels = _channels()
    previous = load_json(args.state, {})
    if not isinstance(previous, dict):
        previous = {}
    now = time.time()
    signature = _signature(problems)

    if args.json:
        print(json.dumps({
            "ok": not problems,
            "generated_at": now_iso(),
            "problems": problems,
            "infos": infos,
            "channels": channels,
        }, ensure_ascii=False, indent=2))
        return 1 if problems else 0

    if problems:
        message = _message(problems, infos)
        should_send = (bool(channels) and not args.no_send
                       and (signature != previous.get("signature")
                            or now - _as_float(previous.get("sent_at")) > REPEAT_SEC))
        should_print = (not args.quiet
                        or signature != previous.get("printed_signature")
                        or now - _as_float(previous.get("printed_at")) > REPEAT_SEC)
        state = _merge_state(previous, problems=problems)
        if should_send:
            sent, used = send_alert(message)
            if sent:
                state = _merge_state(state, signature=signature, sent_at=now,
                                     problems=problems, channels=used)
            else:
                print(f"alert: каналы {', '.join(channels)} не приняли сообщение",
                      file=sys.stderr)
        if should_print:
            print(message)
            state = _merge_state(state, printed_signature=signature, printed_at=now)
        if state != previous:
            _save_state(state, args.state)
        return 1

    recovered = bool(previous.get("problems"))
    if recovered:
        message = f"[Казначей] сбор данных восстановлен\nПроверено: {now_iso()}"
        if channels and not args.no_send:
            sent, _ = send_alert(message)
            if sent:
                previous = _merge_state(previous, signature="", sent_at=now,
                                        problems=[], channels=[])
        if not args.quiet:
            print(message)
        _save_state(_merge_state(previous, signature="", problems=[],
                                 printed_signature="", printed_at=now), args.state)
    elif not args.quiet:
        print(f"OK: сбор свежий · {now_iso()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
