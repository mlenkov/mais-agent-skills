# keyword-plan

Конвейер «бриф → семантическое ядро для Яндекс.Директ (Поиск) → прогноз спроса».

Единый источник истины по таксономии, неймингу кампаний и лимитам Директа: `contracts/taxonomy.yaml`.
Ни один подскилл, скрипт или агент не создаёт, не переименовывает и не объединяет кластеры.

## Структура

```text
keyword-plan/
├── SKILL.md                  # триггеры, роутинг, сквозные гейты G0–G10
├── prompts/01-intake.md      # бриф, обход сайта/фида, деградация evidence (G0–G2)
├── prompts/02-wordstat.md    # сбор топ-запросов и классификация (G3)
├── prompts/03-clusterize.md  # кластеризация, леммы, кросс-минус, посадочные (G4–G6, G9)
├── prompts/04-forecast.md    # динамика и прогноз (G7, G8)
├── prompts/05-report.md      # XLSX 8 вкладок и финальная валидация (G10)
├── contracts/                # taxonomy.yaml + схемы артефактов стадий
└── scripts/                  # intake/wordstat/clusterize/lemmas/cross_minus/forecast/build_xlsx/validate
```

## Основные гарантии

- Числа в XLSX пересчитываются из сохранённых сырых ответов Wordstat (`data/raw/*.json`, `data/wordstat.csv`).
- Raw-first: сырой ответ сохраняется и перечитывается до следующего вызова (`common.save_raw_verified`).
- «Семантическое ядро» — единый источник истины; `lemmas.yaml`, `structure.yaml` и XLSX пересчитываются из него, а не редактируются вручную.
- SERP-evidence и прежние решения императивны при rebuild: generic-правило не отменяет подтверждённое решение; отсутствующие в новом CSV фразы сохраняются как `stale`.
- Отсутствующий артефакт стадии → гейт `not_done`, не `passed`. Наследование `G7/G8` после rebuild заблокировано кодом.
- Прямые сетевые вызовы из скриптов запрещены: доступ к Wordstat/Поиску/Direct идёт через MCP-слой агента.

## Использование

Прочитать `SKILL.md` и `contracts/taxonomy.yaml`, затем выполнять `prompts/01-intake.md` → `05-report.md` по порядку, загружая нужный промпт.

Интерфейсы скриптов выяснять через `--help` и исходный код.

## Тесты и фикстуры

`scripts/run_tests.py`, `scripts/validate_fixtures.py` и `scripts/test_debt_d1d4d5.py` Expectations-тесты используют локальные golden-фикстуры (`tests/fixtures/`), которые содержат клиентские данные и потому **не включены** в публичную версию. Для запуска тестов подложите собственный набор фикстур в формате `tests/fixtures/manifest.yaml`, либо запускайте отдельные проверки (`python3 scripts/<script>.py --help`, smoke-фазу).
