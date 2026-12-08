# PB-20 — каталог и независимый NPC в кампании

Кандидат для [Issue #61](https://github.com/LunierVeil/Laterna-VTT/issues/61),
база `be76c9d85905f8abacb3090762e659670c016ea8`. Независимая приёмка ещё
требуется. [Каталог A](PB20A_SRD_BESTIARY.md),
[адаптер B1](PB20B1_SRD_NPC_ADAPTER.md) и [контракт NPC](PB21A_NPC_CONTRACT.md)
переиспользуются; содержимое 58 записей не изменяется.

## AS-IS и минимальная интеграция

| Критерий | На базе | Изменение кандидата |
| --- | --- | --- |
| ≥50 EN statblocks, offline catalog, manifest | 58 проверенных записей, immutable templates | Без изменений каталога |
| Выбор и полный просмотр | Только Python API | ГМ открывает бестиарий из «Мобы и NPC», ищет EN название, читает statblock и атрибуцию |
| Независимая копия в активной кампании | In-memory HomebrewDraft и адаптер | `character.from_srd` создаёт `Character(system="mob")` и отдельный UUID снимка |
| Сохранение и повторное открытие | Character/SQLite и команды листа | Канонический mob JSON в существующем `data_json`, без новой таблицы |
| Редактирование полного содержимого | Mob fields, traits/reactions, RichText, оборудование | Добавлены Actions/Legendary и уточнения SRD для импортированных листов |
| Исходник, structured fields, provenance и версия | In-memory snapshot/manifest | Неизменяемый `data.srd_import`; просмотр доступен кнопкой в листе |
| Две копии и неизменный каталог | Изолированные in-memory snapshots | Разные Character/snapshot UUID; копирование листа также выделяет UUID снимка |
| Совместимость листов и токенов | `dnd5e`/`mob`, `Token.character_id`, независимый `Token.hp` | Ключи, SQL-схема, команды и существующая token projection сохраняются |
| Права и изоляция | Trusted campaign context, owner/GM character boundary | Импорт только ГМ, owner/campaign берутся с сервера; рассылка через существующий character publisher |

## Канонические данные и mapping

Редактируется **только существующий mob JSON в Character.data**. `Character.id`
идентифицирует лист, `Token.id` — игровой экземпляр. `NpcDraft` остаётся
промежуточным контрактом существующего адаптера; вторая редактируемая модель
рядом с mob не сохраняется. Интеграция не объявляет весь PB-21 реализованным.

`data.srd_import` — архив момента импорта: полный HomebrewDraft с `origin`,
полный manifest и `catalog_schema_version`. У него нет редактора, команды
`character.update/list/counter` запрещают запись в этот корень и его потомков.
Каталог не перечитывается для открытия или редактирования сохранённого листа.
Правки листа не меняют исходник; новая версия каталога не обновляет копии.
`character.copy` сохраняет содержимое архива и origin, выделяя новый UUID
независимого снимка. Card IDs локальны листу и при копировании сохраняются.

| NpcDraft | Канонический mob |
| --- | --- |
| `name`, `sheetId` | `Character.name`, `Character.id` |
| `creatureType`, `size`, `alignment`, `movement` | `kind`, `size`, `alignment`, `speed` |
| `armorClass.value/details`, `hp.max/hitDice` | `ac`, `ac_details`, `hp.max`, `hit_dice` |
| `abilityScores`, `savingThrows`, `skills` | `abilities`, `savingThrows`, `skills`; строки пар получают постоянные локальные ID |
| `challengeRating`, `xp`, `senses`, `languages` | `cr`, `xp`, `senses`, `languages` |
| Раздельные защиты и qualifiers | `damage_vulnerabilities/resistances/immunities`, `condition_immunities` |
| Sections `label/text/id` | Существующие карточки `title/doc/id`; разрывы строк текста сохраняются в RichText paragraphs |
| Role/usage | Дополнительные поля той же карточки; печатные условия остаются в названии и тексте |
| `legendaryIntro`, `sourceNote` | `legendary_intro`, `source_note` |
| Provenance, rulesEdition | Неизменяемые `snapshot.origin` и manifest архива |

Составные legacy-поля `defenses` и `saves_skills` не предлагаются для правки
SRD-листа параллельно с его раздельными полями. Старые mob/PC используют
свои прежние схемы. Неизвестные поля JSON и карточек, RichText и оборудование
сохраняются при дальнейшей правке. Формулы атак не извлекаются эвристически:
напечатанные действия доступны как ручные карточки с полным текстом.

## Серверные границы и сохранность

`GET /api/bestiary` требует игровую сессию, актуальную пару campaign/generation
и роль ГМ. Ответ — только статический каталог, `private, no-store`.
Команда `character.from_srd` принимает `template_id`, отвергает неизвестные и
нестроковые ID. UUID листа, снимка и карточек выделяет сервер. Подставленные
`campaign_id`, `owner_id` и `is_gm` не определяют права или принадлежность.
Валидация каталога, адаптер и существующие проверки JSON/размера выполняются
до записи. Изменения проходят обычную campaign transaction и рассылку листа
только владельцу/ГМ, включая действующие проверки сессии перед публикацией.

Доступ к сохранённой копии, копирование, изменение, удаление и связь с токеном
используют существующую проверку кампании и owner/GM. Здесь не вводятся
sharing/selected recipients, новые медиа или полноценный AccessPolicy PB-12/13.
Фильтрация токенов остаётся существующей projection и не называется AccessPolicy.

Alembic, DataHome, backup/restore и upgrade lifecycle не меняются. Миграций нет.
Пользовательские DB/uploads/ключи для разработки и проверок не используются.
`hp.max` остаётся максимумом листа, а `Token.hp` — текущими HP экземпляра.
Правка листа не записывает HP токенов; новые экземпляры получают актуальный
максимум. Политика отображения HP выше уменьшенного максимума остаётся отдельным
решением PB-21, текущее значение не заменяется максимумом листа.

## Проверяемая приёмка

| Проверка | Наблюдаемый результат | Доказательство |
| --- | --- | --- |
| Создание, отказ, ACL и две копии | Разные UUID, server-owned campaign/owner, неизвестный ID отклонён, private copy отсутствует в player REST/WS | `test_bestiary_campaign.py` |
| Все 58 mapping и полный текст | Исходник равен каталогу, точные тексты карточек переживают RichText mapping, JSON укладывается в существующие пределы | 58 параметризованных случаев в том же модуле |
| Изоляция кампаний | Даже GM другой кампании не может изменить/скопировать/удалить лист или привязать токен | `test_foreign_campaign_denied_and_fresh_process_reads_complete_snapshot` |
| Долговечность | Новый процесс читает полный JSON после закрытия engine; browser suite перезапускает API и открывает лист повторно | Python тест и Chromium catalog |
| HP, IDs и legacy | Три токена сохраняют 2/5/7 HP, изменение карточек не меняет ID, неизвестные поля и gear сохраняются | Новый Python модуль, действующие handler tests и Chromium catalog/sheets |
| UI | Поиск, исходный statblock/license, создание двух копий, правка Actions, compact width, Escape закрывает только исходник | Chromium catalog |
| Регрессии | PC/mob, оборудование, старые sections, token commands | Handler tests, frontend unit, Chromium sheets |

TDD: backend RED — endpoint отсутствует (404 вместо отказа игроку 403),
GREEN — endpoint и создание работают. Browser RED — отсутствует кнопка
бестиария; GREEN — выбор, создание и редактирование копии. При расширении
проверок исправлены тестовые fixtures и ожидание штатной загрузки после reload;
assertions и timeouts не ослаблялись.

Команды для воспроизведения из корня:

```bash
server/.venv/bin/python -m pytest server/tests -q -n 4 --dist loadfile
server/.venv/bin/python -m unittest discover -s scripts/tests -q
npm --prefix web test
npm --prefix web run typecheck
npm --prefix web run build
PYTHON="$PWD/server/.venv/bin/python" node --test web/tests/srd-npc-adapter.contract.mjs
npm --prefix web run test:browser -- --suite catalog
npm --prefix web run test:browser -- --suite sheets
```

## Границы системы (System Boundary Guard · технический долг Beta 0.8)

SRD-типы, валидация архива (`web/src/systems/dnd5e/model/bestiary.ts`) и UI бестиария (`SrdBestiary.tsx`) изолированы внутри `systems/dnd5e/`; HTTP-транспорт (`fetchBestiary`) и сброс кампании инжектируются хостом `CharactersPanel`. Осознанно зафиксированные D&D-specific привязки вне `systems/dnd5e/` (для выделения в Beta 0.8 `SYS-FOUNDATION`, без преждевременного SDK):

- `server/app/main.py` (`GET /api/bestiary`) — системно-специфичный endpoint каталога; будущая граница: роутер/реестр каталогов по `system`.
- `server/app/handlers.py` (`character.from_srd`, `_editable_character_path` для `srd_import`, `character_copy` обновление `srd_import.snapshot.id`) — будущая граница: серверный `SystemSheetAdapter` по `system` с сохранением wire keys `dnd5e`/`mob`.
- `web/src/entities/character/ui/catalog-slot.ts` (`onFromSrd`) и `web/src/features/character-management/ui/CharactersPanel.tsx` (`character.from_srd`) — будущая граница: системно-нейтральный слот создания из каталога шаблонов.
- `server/app/bestiary/campaign_npc.py` — уже изолирован в пакете `bestiary/`; будущая граница: перенос в backend-модуль системы `dnd5e`.
- Неблокирующие заметки: синхронное чтение `load_catalog()` остаётся без кэширования до профилирования (F03); синхронизация хранимого `abilities.*.modifier` при изменении `abilities.*.score` передана в PB-21 (F04, UI вычисляет модификатор динамически).

Локальное окружение кандидата: Node 24.22.3, доступный venv Python 3.14.10.
Поддерживаемый Python 3.12 проверяется действующим Fast CI. Локальные результаты
и точные SHA/run приведены в Draft PR; они не заменяют независимую приёмку,
Full CI и `CI required` актуального test merge. Windows/storage qualification
здесь повторно не заявляется.

## Остаточный PB-21

| Область | Общая часть PB-20 | Что остаётся в PB-21 |
| --- | --- | --- |
| Обычные действия | Полный SRD-текст, ручные карточки Actions | Удобная ручная настройка атак и формул сложного NPC |
| Бонусные действия | Упоминания внутри исходных карточек сохранены; mapper поддерживает источник с отдельной секцией | Отдельный редактор секции и ручные сценарии |
| Реакции | Existing cards с исходным текстом | Полная приёмка ручной работы сложного NPC |
| Легендарные действия | Пролог и карточки сохранены и редактируются | Ручные счётчики, стоимость/восстановление и удобство ведения |
| Lair actions | В каталоге нет самостоятельного исходного раздела | Авторская секция и её UX |
| Spellcasting | Полные traits и role hints без автоматизации | Ручная работа со spells/slots/counters и согласование ресурсов листа/экземпляра |
| Карточки и оборудование | Существующие редакторы, IDs, opaque fields и RichText сохраняются | Приёмка всех новых ручных сценариев и counters |
| Лист/токен/HP | Один редактируемый mob, отдельный `Token.hp`, долговечная копия | Политика уменьшения max HP, ресурсы экземпляра и полный NPC editor UX |

PB-21 не начинает самостоятельную реализацию до независимой приёмки PB-20.
PB-20 и PB-21 остаются отдельными открытыми пакетами; этот документ не отмечает их DONE.
