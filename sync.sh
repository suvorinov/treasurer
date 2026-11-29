#!/usr/bin/env bash
# Синхронизация с сервером, на время отладки

rsync -aq --exclude-from=/home/suvorinov/.config/exclude_working.txt \
/home/suvorinov/working/treasurer/ \
suvorinov@dev.dev:/home/suvorinov/treasurer
