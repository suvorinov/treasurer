#!/usr/bin/env python3
"""Идемпотентная установка cron-блока «Казначея».

Зачем это нужно: `make cron-install` раньше добавлял managed-блок, но не
удалял такие же команды, прописанные вручную вне блока. В итоге signal и
analytics запускались дважды, второй экземпляр уходил в LOCK, а ошибка
маскировалась проверкой свежести.

Команды:
  install  удалить старый managed-блок и дубли его команд вне блока,
           затем добавить ровно один блок из deploy/crontab.example;
  check    проверить, что каждая команда встречается ровно один раз,
           а содержимое блока совпадает с шаблоном;
  remove   удалить только managed-блок, не трогая остальные строки;
  print    напечатать готовый блок с текущим путём проекта.

Для тестов можно указать `--file PATH` вместо системного crontab.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "deploy" / "crontab.example"
BEGIN = "# BEGIN KAZNACHEY (managed by make cron-install)"
END = "# END KAZNACHEY"
BACKUP = ROOT / "data" / "research" / "crontab.backup"


def _normalize(line: str) -> str:
    return " ".join(line.split())


def _is_command(line: str) -> bool:
    """Строка crontab с расписанием, а не комментарий/переменная окружения."""
    text = line.strip()
    if not text or text.startswith("#"):
        return False
    if re.match(r"^[A-Za-z_][A-Za-z0-9_]*\s*=", text):
        return False
    return True


def render_lines() -> list[str]:
    """Строки managed-блока с подставленным путём проекта."""
    raw = EXAMPLE.read_text(encoding="utf-8").replace("/path/to/treasurer", str(ROOT))
    return [line.rstrip() for line in raw.splitlines()
            if line.strip() and not line.lstrip().startswith("#")]


def managed_commands() -> list[str]:
    return [_normalize(line) for line in render_lines() if _is_command(line)]


def _strip_managed(lines: list[str]) -> tuple[list[str], list[str], int, int]:
    """Возвращает (строки вне блока, строки внутри, число BEGIN, число END)."""
    outside: list[str] = []
    inside: list[str] = []
    begins = ends = 0
    in_block = False
    for line in lines:
        stripped = line.strip()
        if stripped == BEGIN:
            begins += 1
            in_block = True
            continue
        if stripped == END:
            ends += 1
            in_block = False
            continue
        if in_block:
            inside.append(line)
        else:
            outside.append(line)
    return outside, inside, begins, ends


def install_text(text: str) -> str:
    lines = text.splitlines()
    outside, _, _, _ = _strip_managed(lines)
    commands = set(managed_commands())
    kept = [line for line in outside if _normalize(line) not in commands]
    while kept and not kept[-1].strip():
        kept.pop()
    block = [BEGIN, *render_lines(), END]
    if kept:
        kept.append("")
    return "\n".join([*kept, *block]).rstrip() + "\n"


def remove_text(text: str) -> str:
    outside, _, _, _ = _strip_managed(text.splitlines())
    return "\n".join(outside).rstrip() + "\n"


def check_text(text: str) -> list[str]:
    lines = text.splitlines()
    outside, inside, begins, ends = _strip_managed(lines)
    problems: list[str] = []
    if begins != 1:
        problems.append(f"BEGIN KAZNACHEY: {begins}, ожидается 1")
    if ends != 1:
        problems.append(f"END KAZNACHEY: {ends}, ожидается 1")
    expected = render_lines()
    actual = [line for line in inside if line.strip()]
    if actual != expected:
        problems.append("содержимое блока отличается от deploy/crontab.example")
    for command in managed_commands():
        hits = [i + 1 for i, line in enumerate(lines) if _normalize(line) == command]
        if len(hits) != 1:
            short = command if len(command) <= 100 else command[:97] + "..."
            where = ", ".join(str(x) for x in hits) if hits else "нет"
            problems.append(f"{short}: {len(hits)} вхождений (строки: {where})")
    return problems


def _read(path: Path | None) -> str:
    if path is not None:
        return path.read_text(encoding="utf-8") if path.is_file() else ""
    proc = subprocess.run(["crontab", "-l"], capture_output=True, text=True)
    if proc.returncode == 0:
        return proc.stdout
    error = (proc.stderr or "").lower()
    if "no crontab" in error:
        return ""
    raise SystemExit(f"crontab -l: {(proc.stderr or '').strip() or proc.returncode}")


def _write(path: Path | None, text: str, current: str) -> None:
    if path is not None:
        path.write_text(text, encoding="utf-8")
        return
    BACKUP.parent.mkdir(parents=True, exist_ok=True)
    BACKUP.write_text(current, encoding="utf-8")
    fd, name = tempfile.mkstemp(prefix="treasurer-crontab-", text=True)
    tmp = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        proc = subprocess.run(["crontab", str(tmp)], capture_output=True, text=True)
        if proc.returncode != 0:
            raise SystemExit(f"crontab: {(proc.stderr or '').strip() or proc.returncode}")
    finally:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass


def _report(problems: list[str]) -> int:
    if problems:
        print("FAIL: cron-блок требует внимания:")
        for item in problems:
            print(f"  - {item}")
        print("Исправление: make cron-install")
        return 1
    count = len(managed_commands())
    print(f"OK: cron-блок: {count} команд, дублей нет")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Управление cron-блоком «Казначея»")
    ap.add_argument("action", nargs="?", default="install",
                    choices=("install", "check", "remove", "print"))
    ap.add_argument("--file", type=Path, help="работать с файлом, а не с crontab")
    ap.add_argument("--dry-run", action="store_true", help="показать результат, не записывать")
    args = ap.parse_args()

    if args.action == "print":
        print("\n".join([BEGIN, *render_lines(), END]))
        return 0

    current = _read(args.file)
    if args.action == "check":
        return _report(check_text(current))

    if args.action == "remove":
        updated = remove_text(current)
        if args.dry_run:
            print(updated, end="")
            return 0
        if updated == current:
            print("OK: managed-блок не найден")
            return 0
        _write(args.file, updated, current)
        print(f"OK: managed-блок удалён{' (backup: ' + str(BACKUP) + ')' if args.file is None else ''}")
        return 0

    updated = install_text(current)
    if args.dry_run:
        print(updated, end="")
        return 0
    if updated == current:
        print("OK: cron уже в целевом состоянии")
        return _report(check_text(updated))
    _write(args.file, updated, current)
    suffix = f" (backup: {BACKUP})" if args.file is None else ""
    print(f"OK: cron-блок установлен{suffix}")
    return _report(check_text(updated))


if __name__ == "__main__":
    raise SystemExit(main())
