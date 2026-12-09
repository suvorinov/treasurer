# «Казначей» — единый пульт управления сервисом.
#
# Быстрый старт:
#   make help          — список всех команд
#   make build         — venv, зависимости, проверки
#   make start         — сервер в фоне
#   make summary       — состояние сервиса, свежесть и paper-сигнал
#
# Переопределяемые параметры:
#   make run PORT=9000
#   make sync REMOTE=user@host:/path
#   make ofz OFZ_ARGS="calc --secid SU26238RMFS4 --budgets 100000 200000"

SHELL := /bin/bash
.ONESHELL:
.DEFAULT_GOAL := help
.SUFFIXES:

PYTHON       ?= .venv/bin/python
VENV         ?= .venv
APP          ?= app.app:app
ENV_HOST     := $(shell sed -n 's/^HOST=//p' .env 2>/dev/null | tr -d '\r' | tail -1)
ENV_PORT     := $(shell sed -n 's/^PORT=//p' .env 2>/dev/null | tr -d '\r' | tail -1)
ENV_FEE_RATE := $(shell sed -n 's/^FEE_RATE=//p' .env 2>/dev/null | tr -d '\r' | tail -1)
HOST         ?= $(if $(ENV_HOST),$(ENV_HOST),0.0.0.0)
PORT         ?= $(if $(ENV_PORT),$(ENV_PORT),8600)
FEE_RATE     ?= $(if $(ENV_FEE_RATE),$(ENV_FEE_RATE),0.0001)
RUN_DIR      ?= .run
PIDFILE      := $(RUN_DIR)/treasurer.pid
SERVER_LOG   := $(RUN_DIR)/treasurer.log
LINES        ?= 120

REMOTE       ?= suvorinov@dev.dev:/home/suvorinov/treasurer
SYNC_EXCLUDES ?= $(HOME)/.config/exclude_working.txt
SYNC_FLAGS   ?= -aq
SYNC_DATA_FLAGS ?= -aq --exclude=logs/ --exclude=*.lock --exclude=backups/

RADAR_TOP       ?= 60
RADAR_DERIV     ?= 20
RADAR_INTERVAL  ?= 15
RADAR_DURATION  ?= 55
RADAR_MIN_ROWS  ?= 10
SEED_TOP        ?= 40
LIMIT           ?= 40
FORCE           ?= 0
MIN_SPREAD      ?= 0.0001
OFZ_ARGS        ?= best --horizon 15 --top 10
FRESHNESS_ARGS  ?=

PYTHON_ABS   := $(abspath $(PYTHON))

##@ Сборка и проверки

install: $(VENV)/.installed ## Создать venv и установить зависимости
$(VENV)/.installed: requirements.txt
	@python3 -m venv $(VENV)
	@$(VENV)/bin/python -m pip install -q --upgrade pip
	@$(VENV)/bin/python -m pip install -q -r requirements.txt
	@touch $@
	@echo "OK: зависимости установлены в $(VENV)"

build: check ## Полная локальная сборка: venv, compileall, bash -n, diff check

check: install ## Быстрые проверки: compileall, bash -n, git diff --check
	@$(PYTHON) -m compileall -q app scripts
	@for f in run.sh sync.sh scripts/*.sh; do bash -n "$$f" || exit 1; done
	@git diff --check
	@echo "OK: compileall, bash -n, git diff --check"

doctor: ## Проверить окружение, команды, .env, порт и SQLite
	@echo "Проект:  $(CURDIR)"
	@printf 'Python:  '; $(PYTHON) --version 2>/dev/null || echo "нет $(VENV) — выполните make install"
	@printf '.env:    '; test -f .env && echo "есть" || echo "нет (будут значения по умолчанию)"
	@for c in make python3 curl rsync crontab docker; do \
	  printf '%-9s ' "$$c"; command -v "$$c" >/dev/null 2>&1 && command -v "$$c" || echo "—"; \
	done
	@set -a; [ -f .env ] && . ./.env; set +a; port="$(PORT)"; \
	  if command -v ss >/dev/null 2>&1 && ss -ltn 2>/dev/null | grep -q ":$$port "; then \
	    echo "Порт $$port: занят"; \
	  else \
	    echo "Порт $$port: свободен"; \
	  fi
	@if [ -f data/terminal.db ]; then echo "SQLite:  $$(du -h data/terminal.db | cut -f1)"; else echo "SQLite:  ещё не создан"; fi

clean: ## Удалить __pycache__, *.pyc и кеши инструментов
	@find . -path './.venv' -prune -o -type d -name '__pycache__' -print0 | xargs -0 -r rm -rf
	@find . -path './.venv' -prune -o -type f -name '*.py[co]' -delete
	@rm -rf .pytest_cache .mypy_cache .ruff_cache
	@echo "OK: кеши Python удалены"

distclean: clean ## clean + удалить .venv и .run (данные не трогает)
	@rm -rf $(VENV) $(RUN_DIR)
	@echo "OK: удалены $(VENV) и $(RUN_DIR); данные в data/ сохранены"

##@ Запуск и сервис

run: ## Запустить dev-сервер с autoreload (через run.sh)
	@PORT="$(PORT)" HOST="$(HOST)" ./run.sh

serve: install ## Запустить сервер на переднем плане без autoreload
	@set -a; [ -f .env ] && . ./.env; set +a; \
	  export PORT="$(PORT)" HOST="$(HOST)"; \
	  exec $(PYTHON) -m uvicorn $(APP) --host "$$HOST" --port "$$PORT"

start: install ## Запустить сервер в фоне (PID и лог в .run/)
	@mkdir -p $(RUN_DIR)
	@if [ -f $(PIDFILE) ] && kill -0 "$$(cat $(PIDFILE))" 2>/dev/null; then \
	  echo "Уже запущен: PID $$(cat $(PIDFILE))"; exit 0; \
	fi
	@set -a; [ -f .env ] && . ./.env; set +a; \
	  export PORT="$(PORT)" HOST="$(HOST)"; \
	  setsid nohup $(PYTHON) -m uvicorn $(APP) --host "$$HOST" --port "$$PORT" \
	    >> $(SERVER_LOG) 2>&1 < /dev/null & \
	  echo $$! > $(PIDFILE); \
	  for i in $$(seq 1 20); do \
	    if curl -fsS --max-time 1 "http://127.0.0.1:$$PORT/health" >/dev/null 2>&1; then \
	      echo "Запущен: PID $$(cat $(PIDFILE)) · http://127.0.0.1:$$PORT"; exit 0; \
	    fi; \
	    kill -0 "$$(cat $(PIDFILE))" 2>/dev/null || break; \
	    sleep 0.5; \
	  done; \
	  echo "Не удалось запустить; последние строки $(SERVER_LOG):"; \
	  tail -n 30 $(SERVER_LOG); rm -f $(PIDFILE); exit 1

stop: ## Остановить фоновый сервер
	@if [ ! -f $(PIDFILE) ]; then echo "Сервис не запущен (нет $(PIDFILE))"; exit 0; fi
	@pid=$$(cat $(PIDFILE)); \
	  if kill -0 "$$pid" 2>/dev/null; then \
	    if [ -r "/proc/$$pid/cmdline" ] && tr '\0' ' ' < "/proc/$$pid/cmdline" | grep -q 'uvicorn.*app\.app'; then \
	      kill "$$pid"; \
	      for i in $$(seq 1 10); do kill -0 "$$pid" 2>/dev/null || break; sleep 1; done; \
	      kill -0 "$$pid" 2>/dev/null && kill -9 "$$pid"; \
	      echo "Остановлен: PID $$pid"; \
	    else \
	      echo "PID $$pid не похож на uvicorn «Казначея»; не трогаю процесс"; \
	    fi; \
	  else \
	    echo "Процесс $$pid уже не работает"; \
	  fi
	@rm -f $(PIDFILE)

restart: stop start ## Перезапустить фоновый сервер

status: ## Показать PID и health фонового сервера
	@if [ -f $(PIDFILE) ] && kill -0 "$$(cat $(PIDFILE))" 2>/dev/null; then \
	  echo "Фоновый процесс (make start): запущен (PID $$(cat $(PIDFILE)))"; \
	else \
	  echo "Фоновый процесс (make start): не запущен"; \
	fi
	@set -a; [ -f .env ] && . ./.env; set +a; \
	  printf 'Health: '; \
	  curl -fsS --max-time 3 "http://127.0.0.1:$(PORT)/health" || printf 'недоступен'; echo

health: ## Проверить /health
	@set -a; [ -f .env ] && . ./.env; set +a; \
	  curl -fsS --max-time 5 "http://127.0.0.1:$(PORT)/health"; echo

logs: ## Смотреть лог фонового сервера (LINES=120)
	@[ -f $(SERVER_LOG) ] || { echo "Лога нет: $(SERVER_LOG)"; exit 1; }
	@tail -n $(LINES) -f $(SERVER_LOG)

open: ## Открыть терминал в браузере
	@set -a; [ -f .env ] && . ./.env; set +a; \
	  xdg-open "http://127.0.0.1:$(PORT)" >/dev/null 2>&1 || \
	  echo "Откройте http://127.0.0.1:$(PORT)"

##@ Данные и аналитика

collect: radar signal ## Быстрый сбор живых данных: радар + сигнал
refresh: collect analytics ## Полный цикл: живые данные + суточная аналитика

radar: install ## Один снимок live-радара (RADAR_TOP=60)
	@$(PYTHON) scripts/crypto_live.py --top $(RADAR_TOP) --deriv-top $(RADAR_DERIV) \
	  --min-rows $(RADAR_MIN_ROWS)

radar-loop: install ## Радар в цикле (RADAR_INTERVAL=15, RADAR_DURATION=55)
	@$(PYTHON) scripts/crypto_live.py --loop --interval $(RADAR_INTERVAL) \
	  --duration $(RADAR_DURATION) --top $(RADAR_TOP) --deriv-top $(RADAR_DERIV) \
	  --min-rows $(RADAR_MIN_ROWS) --quiet

signal: install ## Обновить paper-сигнал и ledger с докачкой баров
	@$(PYTHON) scripts/refresh_research.py --signal-only --signal-update

signal-fast: install ## Пересчитать paper-сигнал без сети
	@$(PYTHON) scripts/refresh_research.py --signal-only

analytics: install ## Суточная аналитика (пересчёт только если срезы устарели)
	@./scripts/daily_analytics.sh

analytics-force: install ## Суточная аналитика с принудительным пересчётом
	@FORCE_DAILY=1 ./scripts/daily_analytics.sh

candles: install ## Докачать дневные свечи и собрать dd_today (run_daily)
	@PY=$(PYTHON_ABS) ./scripts/run_daily.sh

research-full: install ## Полный research-конвейер (FORCE=1 — пересчитать всё)
	@PY=$(PYTHON_ABS) FORCE=$(FORCE) ./scripts/run_all.sh

seed: install ## Докачать историю топ-N пар для сигнала (SEED_TOP=40)
	@$(PYTHON) scripts/intraday_signal.py --seed-top $(SEED_TOP) --limit $(LIMIT)

alt-stats: install ## Пересчитать 3-летнюю статистику альтов и опубликовать
	@$(PYTHON) scripts/dd_alt_stats.py
	@$(PYTHON) scripts/refresh_research.py --skip-candles --skip-micro --skip-enrich \
	  --skip-signal --skip-v3 --skip-core

forecast: install ## Пересчитать прогноз альтов и опубликовать
	@$(PYTHON) scripts/dd_forecast.py
	@$(PYTHON) scripts/refresh_research.py --v3-mode publish --skip-candles --skip-micro \
	  --skip-enrich --skip-signal --skip-core --skip-alt-stats

publish: install ## Опубликовать готовые research-срезы в data/research/latest
	@$(PYTHON) scripts/refresh_research.py --skip-candles --skip-micro --skip-enrich --skip-signal

freshness: install ## Показать свежесть срезов (FRESHNESS_ARGS=--allow-missing)
	@$(PYTHON) scripts/check_freshness.py --require all $(FRESHNESS_ARGS)

ofz: install ## CLI ОФЗ (OFZ_ARGS="best --horizon 15 --top 10")
	@set -a; [ -f .env ] && . ./.env; set +a; \
	  $(PYTHON) scripts/ofz_tool.py $(OFZ_ARGS)

monitor: install ## Консольный монитор спредов
	@set -a; [ -f .env ] && . ./.env; set +a; \
	  cd scripts && MIN_SPREAD_THRESHOLD="$(MIN_SPREAD)" \
	  FEE_RATE="$(FEE_RATE)" $(PYTHON_ABS) monitor.py

seed-db: install ## Инициализировать SQLite и посевные данные (существующую не удаляет)
	@$(PYTHON) -c "from app.db import init_db, seed_defaults; init_db(); seed_defaults(); print('OK: SQLite инициализирована')"

##@ Синхронизация и резервное копирование

sync: ## Синхронизировать проект на REMOTE через rsync
	@command -v rsync >/dev/null 2>&1 || { echo "rsync не установлен"; exit 1; }
	@if [ -f "$(SYNC_EXCLUDES)" ]; then \
	  echo "rsync $(CURDIR)/ → $(REMOTE)/ (exclude-from $(SYNC_EXCLUDES))"; \
	  rsync $(SYNC_FLAGS) --exclude-from="$(SYNC_EXCLUDES)" "$(CURDIR)/" "$(REMOTE)/"; \
	else \
	  echo "rsync $(CURDIR)/ → $(REMOTE)/ (без exclude-файла)"; \
	  rsync $(SYNC_FLAGS) --exclude=.venv --exclude=.git --exclude=.run --exclude=data \
	    "$(CURDIR)/" "$(REMOTE)/"; \
	fi
	@echo "OK: синхронизация завершена"

sync-dry: SYNC_FLAGS := -anv --itemize-changes
sync-dry: sync ## Показать, что будет синхронизировано (dry-run)

sync-data: ## Синхронизировать только runtime-данные на REMOTE
	@command -v rsync >/dev/null 2>&1 || { echo "rsync не установлен"; exit 1; }
	@for d in data scripts/intraday_data scripts/dd2_data research/dd2_data; do \
	  if [ -d "$$d" ]; then \
	    echo "rsync $$d/ → $(REMOTE)/$$d/"; \
	    rsync $(SYNC_DATA_FLAGS) "$$d/" "$(REMOTE)/$$d/"; \
	  fi; \
	done
	@echo "OK: данные синхронизированы"

backup: install ## Бэкап SQLite и published-данных в data/backups/
	@ts=$$(date +%Y%m%d-%H%M%S); dest="data/backups/$$ts"; mkdir -p "$$dest"
	@$(PYTHON) -c "import sqlite3; s=sqlite3.connect('data/terminal.db'); d=sqlite3.connect('$$dest/terminal.db'); s.backup(d); d.close(); s.close()" \
	  2>/dev/null || { echo "SQLite-бэкап через API не удался, копирую файл"; cp data/terminal.db "$$dest/" 2>/dev/null || true; }
	@cp -a data/research/latest "$$dest/research-latest" 2>/dev/null || true
	@tar -czf "data/backups/treasurer-$$ts.tar.gz" -C "$$dest" .
	@rm -rf "$$dest"
	@echo "OK: data/backups/treasurer-$$ts.tar.gz"

##@ Cron

cron-print: ## Показать готовый cron-блок с текущим путём проекта
	@echo "# Блок «Казначея» для crontab (путь $(CURDIR)):"
	@echo "# BEGIN KAZNACHEY (managed by make cron-install)"
	@sed "s|/path/to/treasurer|$(CURDIR)|g" deploy/crontab.example | grep -Ev '^[[:space:]]*(#|$$)'
	@echo "# END KAZNACHEY"

cron-install: ## Установить блок «Казначея» в crontab (с маркерами)
	@command -v crontab >/dev/null 2>&1 || { echo "crontab не установлен"; exit 1; }
	@tmp=$$(mktemp)
	@{ crontab -l 2>/dev/null || true; } | sed '/BEGIN KAZNACHEY/,/END KAZNACHEY/d' > "$$tmp"
	@{ cat "$$tmp"; echo "# BEGIN KAZNACHEY (managed by make cron-install)"; \
	   sed "s|/path/to/treasurer|$(CURDIR)|g" deploy/crontab.example | grep -Ev '^[[:space:]]*(#|$$)'; \
	   echo "# END KAZNACHEY"; } > "$$tmp.new"
	@mv "$$tmp.new" "$$tmp"; crontab "$$tmp"; rm -f "$$tmp"
	@echo "OK: cron-блок установлен"
	@crontab -l | sed -n '/BEGIN KAZNACHEY/,/END KAZNACHEY/p'

cron-remove: ## Удалить блок «Казначея» из crontab
	@if crontab -l 2>/dev/null | grep -q 'BEGIN KAZNACHEY'; then \
	  tmp=$$(mktemp); crontab -l | sed '/BEGIN KAZNACHEY/,/END KAZNACHEY/d' > "$$tmp"; \
	  crontab "$$tmp"; rm -f "$$tmp"; echo "OK: cron-блок удалён"; \
	else \
	  echo "Блок «Казначея» в crontab не найден"; \
	fi

cron-status: ## Показать установленный cron-блок
	@if crontab -l 2>/dev/null | grep -q 'BEGIN KAZNACHEY'; then \
	  crontab -l | sed -n '/BEGIN KAZNACHEY/,/END KAZNACHEY/p'; \
	else \
	  echo "Блок не установлен. Выполните: make cron-install"; \
	fi

cron-logs: ## Последние строки cron-логов (LINES=120)
	@for f in scripts/dd2_data/logs/cron.log scripts/dd2_data/logs/daily_analytics.log \
	          scripts/intraday_data/logs/cron.log scripts/intraday_data/logs/signal_cron.log \
	          scripts/intraday_data/logs/crypto_live.log; do \
	  if [ -f "$$f" ]; then echo "--- $$f"; tail -n $(LINES) "$$f"; fi; \
	done

cron-watch: ## Следить за cron-логами в реальном времени
	@tail -n $(LINES) -F scripts/dd2_data/logs/cron.log \
	  scripts/intraday_data/logs/cron.log 2>/dev/null

##@ Docker

docker-build: ## Собрать Docker-образ
	@docker compose build

docker-up: ## Поднять контейнер в фоне
	@docker compose up -d

docker-rebuild: ## Пересобрать и поднять контейнер
	@docker compose up -d --build

docker-down: ## Остановить контейнер
	@docker compose down

docker-restart: ## Перезапустить контейнер
	@docker compose restart

docker-ps: ## Показать статус контейнера
	@docker compose ps

docker-logs: ## Смотреть логи контейнера (LINES=120)
	@docker compose logs -f --tail=$(LINES)

##@ Сводка

summary: install status ## Сводка: сервис, свежесть, сигнал, ledger, радар
	@$(PYTHON) scripts/status_summary.py

##@ Справка

help: ## Показать эту справку
	@printf '\n\033[1m«Казначей»\033[0m — управление сервисом\n'
	@awk 'BEGIN {FS = ":.*## "}; \
	  /^##@/ {printf "\n\033[1;33m%s\033[0m\n", substr($$0, 5)}; \
	  /^[a-zA-Z0-9_.-]+:.*## / {printf "  \033[36m%-18s\033[0m %s\n", $$1, $$2}' $(MAKEFILE_LIST)
	@printf '\nПримеры:\n'
	@printf '  make build && make start && make summary\n'
	@printf '  make collect                  # радар + сигнал\n'
	@printf '  make refresh                  # данные + аналитика\n'
	@printf '  make cron-print               # проверить cron перед установкой\n'
	@printf '  make ofz OFZ_ARGS="best --horizon 10 --top 5"\n\n'

.PHONY: help install build check doctor clean distclean run serve start stop restart \
	status health logs open collect refresh radar radar-loop signal signal-fast \
	analytics analytics-force candles research-full seed alt-stats forecast publish \
	freshness ofz monitor seed-db sync sync-dry sync-data backup cron-print \
	cron-install cron-remove cron-status cron-logs cron-watch docker-build docker-up \
	docker-rebuild docker-down docker-restart docker-ps docker-logs summary
