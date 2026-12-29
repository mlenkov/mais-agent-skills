---
name: keyword-plan
description: "Use for a full Yandex Direct Search keyword plan with demand forecast: «keyword plan», «собери семантическое ядро для Директа», «спланируй поисковые кампании», «частотность + прогноз по продуктам», «обнови keyword plan». Runs in a client project directory with brief.md/project.yaml. NOT for one-off Wordstat lookups, site-audit-v1, ad copy/media plans, SEO semantics, VK Ads or РСЯ."
---

# keyword-plan

Конвейер «бриф → семантическое ядро для Яндекс.Директ (Поиск) → прогноз спроса».

**Единый источник истины:** `contracts/taxonomy.yaml` (закрытый enum 2 ядер / 6 кластеров, нейминг кампаний, лимиты Директа, гейты). Ни один подскилл, скрипт или агент не создаёт, не переименовывает и не объединяет кластеры.

## When to use

- Явные запросы: «keyword plan», «собери семантику/семантическое ядро для Директа», «спланируй поисковые кампании», «частотность + прогноз по продуктам», «обнови keyword plan» (update-режим со старым XLSX).
- Запуск в каталоге клиента с `brief.md` или `project.yaml` и запросом про поисковую рекламу.

**Не использовать:** разовый lookup частотности; аудит сайта (`site-audit-v1`); тексты объявлений и медиаплан бюджета; SEO-семантика; VK Ads; РСЯ. Нет сайта/брифа → сначала вопросы, продукты не додумывать.

## Гарантии и ограничения

- Каждое число в итоговом XLSX пересчитывается из сохранённых сырых ответов Wordstat (`data/raw/*.json`, `data/wordstat.csv`).
-Evidence append-only; нижестоящая стадия не правит вышестоящие файлы; любую стадию можно перезапустить изолированно.
- Оркестратор передаёт между стадиями **пути к артефактам**, а не их содержимое.
- Доступ к Яндексу (Wordstat, Поиск, Директ, Метрика) — через MAIS MCP (`mcp__atlas-mcp` / `mcp__mais` в конфиге проекта).

## Структура

```text
.opencode/skills/keyword-plan/
├── SKILL.md                  # оркестратор: триггеры, роутинг, сквозные гейты
├── prompts/
│   ├── 01-intake.md          # бриф, вопросы, обход сайта/фида, бренды (G0–G2)
│   ├── 02-wordstat.md        # маски, пороги, батчи ≤12 мес, кэш, динамика (G3, G7)
│   ├── 03-clusterize.md      # леммы, it-agency, кросс-минус, посадочные (G4–G6, G9)
│   ├── 04-forecast.md        # 3 модели, бэктест, MAPE-гейт (G8)
│   └── 05-report.md          # XLSX+YAML, автоген Сводки, финальная валидация (G10)
├── contracts/                # taxonomy.yaml + yaml-схемы артефактов стадий
├── scripts/                  # wordstat_client, lemmas, clusterize, cross_minus, forecast, build_xlsx, validate
├── references/               # project-specific workflow/plan references
└── tests/fixtures/           # golden (переразмеченный), dirty, экспорт Google-таблицы
```

Рабочие артефакты сессии создаются в каталоге проекта:
`data/raw/*.json`, `data/wordstat.csv`, `state.yaml`, `keyword-plan.yaml`,reports/Keyword plan — {brand} — {YYYY-MM}.xlsx`.

## Оркестрация (последовательность стадий)

Перед стартом прочитать `contracts/taxonomy.yaml`. Затем выполнять стадии по порядку, загружая нужный `prompts/NN-*.md` через `read`:

1. **01-intake** → `data/brief.resolved.yaml`, `data/products.yaml`, `data/brands.yaml` (гейты G0–G2). Блокирующие вопросы задаются **до** любого драфта.
2. **02-wordstat** → `data/raw/*.json`, `data/wordstat.csv`, `data/dynamics.json` (G3, G7).
3. **03-clusterize** → `data/semantic-core.yaml`, `data/lemmas.yaml`, `data/minus-phrases.yaml`, `data/structure.yaml` (G4–G6, G9).
4. **04-forecast** → `data/forecast.yaml` (G8; обязателен `scripts/forecast.py`).
5. **05-report** → `reports/Keyword plan — {brand} — {YYYY-MM}.xlsx` (8 вкладок) + `keyword-plan.yaml` (G10).

Статусы гейтов и решения записываются в `state.yaml` (`passed` / `failed` / `not_done`). `not_done` — не «0» и не «отсутствует».

## Сквозные гейты (детерминированные)

| Гейт | Условие |
|---|---|
| G0 | Есть URL сайта и гео (регионы Wordstat с ID). Иначе — вопросы, не драфт. |
| G1 | Дерево продуктов только из evidence (обход сайта/фид). `not_done` ≠ «отсутствует». |
| G2 | Бренды/алиасы (кириллица, латиница, юрлицо, опечатки) согласованы вопросом в чате. |
| G3 | Пороги/лимиты из брифа; сырые ответы Wordstat сохранены; окна динамики ≤12 мес батчами; сбои API ≠ нули. |
| G4 | Кластер строго из `canonical_clusters`; неизвестное значение → fail. Legacy-метки эталона маппятся только через `legacy_to_canonical`. |
| G5 | Лемматическая кластеризация, кросс-минус, лимиты Директа, правило сплита соблюдены. |
| G6 | Леммы и структура пересчитываются из «Семантического ядра» (единый источник истины); проценты групповые; межвкладочная согласованность. |
| G7 | Динамика по фразам ядра; пропуски помечены; неполный месяц исключён. |
| G8 | Бэктест train/test и MAPE; при MAPE > 50% точечный прогноз запрещён (диапазон/сезонное среднее с пометкой); «точность = 100−MAPE» не публиковать. |
| G9 | Посадочная у 100% фраз ядра; URL проверен (200 + релевантность). |
| G10 | Схема XLSX 8 вкладок; YAML↔XLSX совпадают; «Сводка» автогенерируется, не копируется. |

## Свобода агента

Какие статусы снять при укрупнении (в рамках правил), разрешение неоднозначных лемм (с логом решений), эвристика детализации масок, формулировки вопросов, рекомендации по USP. Всё остальное — по `contracts/taxonomy.yaml`.
