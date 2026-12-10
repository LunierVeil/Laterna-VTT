# CI/CD и выпуск кандидата

## Подтверждённый baseline DOCS-00

Master `ff9681769978e295a763bcdea8aba536b7967566`, FSD-09b завершён (PR #25).
[Full CI №41884690439](https://github.com/LunierVeil/Laterna-VTT/actions/runs/41884690439)
успешен непосредственно на этом merge-коммите: resolve, backend, frontend,
четыре Chromium jobs и CI required — все success. Manifest содержит **13 suites**,
38 cases: sheets 9 / tokens 8 / scenes 5 / interaction 16, без failed/skipped/cancelled.
Локально на том же исходном коде подтверждены 169 backend, 118 frontend unit и
31 scripts unittest, typecheck/build; это привязанный к срезу результат, не вечный count.

DOCS-00 не меняет workflows, manifest или gate и не запускает Actions без push/PR.
Для будущего готового PR требуется новый Full CI на актуальном test merge SHA;
предыдущий зелёный master не подменяет его. Windows release не запускается от
обычного push master/PR: только v* tag либо отдельный ручной dispatch; публикация
всегда требует отдельного разрешения.

## Fast CI и Full CI

`fast-ci.yml` запускает backend и frontend при push в рабочие ветки и для draft PR.
Он проверяет pytest, служебные unittest, TypeScript, frontend unit и production build.
Chromium не устанавливается. Этот workflow не создаёт контекст `CI required`.
Fast CI и Full CI выполняют весь backend pytest одним запуском с четырьмя
process workers (`--dist loadfile`). Зависимости workers установлены из
`server/requirements-ci.txt` только в backend jobs. Каждый процесс использует
временное состояние из conftest. TypeScript проверяется один раз внутри
`npm run build`, а `npm test` остаётся отдельной проверкой.

`ci.yml` (Full CI) запускается для готовых PR в master, после push в master,
вручную через workflow_dispatch и как reusable workflow для Windows candidate.
События ready_for_review и converted_to_draft учитываются явно. Для draft полный
набор не запускается, а gate не становится зелёным: быстрые проверки не дают
разрешения на merge. Устаревшие запуски одного PR/ветки отменяются.

Ref один раз разрешается в SHA. Backend, frontend и все Chromium-группы получают
одинаковый checkout. Backend/frontend сообщают SHA, run ID и attempt только после
успешных проверок. Chromium работает семью независимыми jobs (fail-fast=false):

| Группа | Suites | Проверок |
| --- | --- | --- |
| sheets | sheets, initiative, sheet-lifecycle | 7 |
| sheet-layout | sheet-layout, components-v03, design-system | 10 |
| tokens | tokens | 7 |
| scenes | scenes, ui | 7 |
| interaction | chat-dice, catalog | 4 |
| auth | auth, network, smoke | 3 |
| http-uuid | catalog, tokens на реальном insecure LAN HTTP | 8 |

Обычные группы сохраняют 37 UI-тестов и самостоятельный smoke_test.py (38 проверок, включая три
проверки Design System Foundation и четыре Components v0.3): исходный B10 разделён
на PC/NPC с теми же вкладками, режимами, ширинами и assertions. Каждый
случай сохраняет прежний timeout. Каждая обычная suite
имеет отдельную временную SQLite, uploads, ключ, API/Vite, порты, браузер и contexts.
HTTP-группа повторяет прежнюю отдельную команду с теми же восьмью сценариями
через `npm run test:browser -- --group http-uuid`, со своей временной средой и JUnit.
Запуск внутри группы последовательный. Группы работают на разных GitHub
runners c Chromium headless shell установленной версии Playwright.
`BROWSER_RESULTS_DIR` разделён по группе и suite. В диагностику входят runner.log,
JUnit, server/Vite logs, screenshots и startup.json с временами создания canvas.
Базы и ключи в artifacts не включаются.

PB-10 добавляет один owner/campaign browser testcase: обычный inventory — 39
случаев; восемь HTTP UUID сценариев сохранены. Native qualification opt-in
переиспользует PB-08 harness через `pb10-qualification.py` для перехода на child
revision и explicit restore. Power-loss выполняется отдельно на управляемых ВМ.

[`inventory.json`](../web/tests/browser/inventory.json) задаёт ожидаемые имена
testcase по suite и раскладку. При добавлении или переносе testcase обновите
соответствующую запись в inventory и проверьте JUnit выбранной группы. Если
меняются группы, синхронизируйте матрицу workflow. Launcher и gate используют
этот же файл. Gate сверяет пару «файл suite, имя testcase» в JUnit и повторно
проверяет список в evidence. Неполный или failed/skipped/disabled прогон,
неизвестные и повторные testcase отклоняются. Семь evidence
артефактов связываются с SHA, github.run_id и github.run_attempt. `CI required`
исполняется через always() и отклоняет failed/cancelled/skipped jobs, отсутствующие
или повторные группы, старые SHA/run/attempt и несоответствие candidate SHA.
Выход tested_sha появляется только после полного успешного gate.

Для PR gate повторно читает GitHub API: PR должен оставаться открытым и готовым,
head/base SHA должны совпадать с событием, merge_commit_sha — с проверенным SHA.
При push master проверяется, что ветка не продвинулась. Ошибка API закрывает gate.
Частичный Re-run failed jobs может содержать результаты прежней попытки и будет
отклонён; используйте Re-run all jobs. Gate не ищет зелёные результаты других runs.

После завершения gate PR/ветка ещё могут измениться. Защита master должна требовать
`CI required` и актуальность ветки относительно base (strict required checks).
Без настройки branch protection локальная логика workflow не может атомарно
запретить merge. Изменения защиты master в этой задаче не выполняются.

Все Actions закреплены по SHA; checkout не сохраняет credentials. Нет
pull_request_target. Full CI получает contents:read и pull-requests:read;
право contents:write остаётся только у отдельного publish job.
Пакетные кэши привязаны к lockfile/requirements, готовые venv/node_modules и
кампании не кэшируются. Backend requirements пока задают диапазоны версий.

Локальная проверка workflow: actionlint 1.7.7, `server/.venv/bin/python -m unittest
discover -s scripts/tests -v`. Контрактные тесты проверяют покрытие всех suites
матрицей, количество тестов, pins Actions и цепочку Windows candidate.
Локальные результаты не заменяют настоящий запуск GitHub Actions.

## Windows release

`.github/workflows/windows-release.yml`: push нового тега `v*` или ручной `workflow_dispatch`. Обычный push master НЕ запускает выпуск. Ручной `publish=false` по умолчанию только проверяет и собирает кандидата.

Цепочка с техническими зависимостями:

```
candidate (SHA, existing tag validation)
  -> checks (reusable CI: backend + frontend + browser + CI required)
  -> windows (checkout tested_sha, compare candidate SHA, npm ci/build,
              portable embedded-Python ZIP, extracted-package smoke)
  -> publish (only when requested; protected release environment)
```

`windows` не стартует при failed/skipped/cancelled checks. Отдельная проверка подтверждает равенство candidate SHA, tested SHA и checkout HEAD. ZIP содержит SOURCE_COMMIT.txt и соседний SHA-256. Встроенный Python 3.12.10 x64, только готовые Windows wheels: не зависит от Python/пакетов/ключей сборщика. Сохраняются laterna.bat/ps1 и FIRST_SESSION. Пакет не содержит базы, uploads или реального ключа.

`scripts/test-windows-package.ps1` распаковывает именно ZIP в новый temp, запускает приложение через его python.exe с явным --app-dir (embedded ._pth не включает рабочий каталог), ждёт health и проверяет страницу, создаёт временного ГМ, затем тем же embedded Python запускает весь исходный smoke_test.py через package-smoke.py. DB/uploads/key изолированы вне распакованного приложения. Процесс останавливается в finally; temp удаляется; stdout/stderr доступны как диагностические artifacts при ошибке. Меню интерактивного launcher и физический Porthole всё ещё проверяются человеком.

Только `publish` получает `contents: write`; build/test jobs read-only. Перед публикацией снова проверяются tag -> SHA (включая удалённый ref), checksum ZIP и отсутствие существующего релиза. Создаётся draft, файлы загружаются без clobber, сверяются имена/размеры, затем draft публикуется как prerelease. Ошибка до последнего шага оставляет только неопубликованный draft. Ничего уже опубликованного не редактируется/не удаляется. Повторный запуск для существующего релиза/draft останавливается; владелец разбирает неуспешный draft вручную. Публикация уже прошедшего последнего API-запроса может завершиться до отмены job - это стандартная граница внешнего атомарного действия, не механизм отката опубликованного релиза.

## Кандидат без публикации

Для ручной проверки кандидата: Actions -> Windows release -> Run workflow:

- workflow branch: master после merge; до merge — ветка с новой конфигурацией CI;
- candidate_ref: конкретный полный SHA;
- publish: false;
- release_tag: пусто.

Либо у владельца локально:

```bash
gh workflow run windows-release.yml --ref master -f candidate_ref=FULL_SHA -f publish=false
```

Дождаться всех checks/windows, скачать ZIP и sha256 из artifacts, сверить checksum, распаковать в новую папку и проверить меню/запуск с компьютера без установленного Python. Это не создаёт теги или GitHub Release.

## Выпуск после отдельного разрешения

1. Выбрать уже проверенный коммит через PR, проверить README/package version и `docs/RELEASE_ALPHA.md` именно этого коммита. Не переносить теги Legacy на новый root.
2. Либо создать новый защищённый `vX.Y.Z...` тег на этом коммите и push только этого тега; либо использовать уже существующий matching tag и ручной workflow publish=true/release_tag. В этой подготовке ни один вариант не выполняется.
3. Повторно пройдут полные проверки и Windows package smoke. Артефакты одного запуска не подменяются артефактами другого.
4. В environment `release` после bootstrap настроить разрешённые tags и approval владельца/доверенного reviewer. Для единственного владельца не запрещать собственное approval. Без environment protection GitHub не добавляет ручной барьер автоматически; tag-trigger всё равно требует всех jobs.
5. Только после success и approval публикуется prerelease. Проверить SHA и checksum на GitHub. Production-релизы и смена prerelease-статуса пока отдельное решение.

Локальная Cloud Environment работает на Linux. Windows ZIP/startup/smoke проверены на GitHub Windows runner для указанного ниже candidate; интерактивный launcher и Porthole остаются ручными проверками. Зависимости Python пока имеют диапазоны; каждый кандидат заново устанавливает их и проверяет собранный пакет. Полного побитового воспроизведения между датами/платформами не обещаем.


## Подготовка PR и защита master

Временный push-триггер Windows candidate для рабочей ветки удалён. Обычный push
в любую ветку и события PR не запускают Windows release. Сохранены теги `v*` и
ручной workflow_dispatch. Для candidate выбирайте publish=false и пустой release_tag.
До merge выбирайте workflow branch `ci/restore-pipeline-optimization`, чтобы
использовать новую конфигурацию Full CI; candidate_ref задавайте полным SHA.

Для PR из рабочей ветки в master проверьте Full CI: backend, frontend,
шесть обычных browser-групп, `browser (http-uuid)` и CI required. PR должен быть готовым к review (не draft).
Сверьте refs/pull/<number>/merge с SHA resolve/checkout и tested_sha успешного gate,
а его родителей — с актуальными head/base. После изменения head/base нужен новый
полный прогон; старые результаты кандидата не подтверждают новый merge-коммит.
Windows release и publish на событии PR должны отсутствовать.

Для master настройте Branch Protection или активный Ruleset:

- Require a pull request before merging.
- Require status checks to pass: `CI required` из Full CI, источник GitHub Actions.
  Выберите точное имя контекста после появления проверки на PR; не подставляйте
  `checks / CI required` из reusable Windows candidate. Gate уже требует backend,
  frontend и все семь Chromium-групп; Fast CI его не заменяет.
- Require branches to be up to date before merging (strict required checks).
- Запретить force-push и удаление master; исключить обход обязательного PR/gate,
  в том числе административный bypass.

Для единственного владельца не задавайте обязательный чужой approval без
доступного reviewer. Merge queue не включайте без добавления события merge_group
в workflow. Настройки защиты в рамках этой подготовки не изменяются.

Проверенный Windows candidate: [run 41454906403](https://github.com/LunierVeil/Laterna-VTT/actions/runs/41454906403),
SHA e95f9d19b3ea43b33fc63fc4ba4094d255738ae7: Full CI и Windows ZIP smoke успешны,
publish пропущен. Этот результат не заменяет проверку будущего merge-коммита PR.

## Известные открытые ручные проверки и профиль замера

Автоматические проверки CI не заменяют следующие открытые ручные проверки (статус каждой проверки остаётся открытым до получения фактических полевых доказательств; полные исторические процедуры зафиксированы в публичной истории репозитория — [CHECKLIST.md @ `191deac`](https://github.com/LunierVeil/Laterna-VTT/blob/191deac553efe8d23a6a40fe0e71275d5f3ec557/docs/CHECKLIST.md)):

- **B01 / B02 (OPEN, P0):** два физических ПК через Steam/Porthole — многократные `fog.cover`/`fog.reveal`, смена сцен (в том числе при перетаскивании), сетевая задержка, разрыв канала (~60 с) и восстановление/повторный вход; сверка сцены, изображений и тумана без reload, отсутствие утечки скрытых токенов и повтора старых оптимистичных движений. Действующий код поддержки Porthole сохранён; не закрывать по локальному Chromium ([процедура L682–L683](https://github.com/LunierVeil/Laterna-VTT/blob/191deac553efe8d23a6a40fe0e71275d5f3ec557/docs/CHECKLIST.md#L682-L683), [L814](https://github.com/LunierVeil/Laterna-VTT/blob/191deac553efe8d23a6a40fe0e71275d5f3ec557/docs/CHECKLIST.md#L814)).
- **B13 (OPEN, ручная сетевая проверка):** два физических ПК (обычная сеть и Steam/Porthole) — не менее 5 циклов `cover`/`reveal` с паузами и быстро подряд; восстановление портретов листа и собственных картинок PC/mob/NPC после повторного открытия тумана без переключения сцены и reload; переподключение под закрытым туманом, неизменность собственного токена и полная секретность GM-слоя (контроль Console/Network) ([процедура L728](https://github.com/LunierVeil/Laterna-VTT/blob/191deac553efe8d23a6a40fe0e71275d5f3ec557/docs/CHECKLIST.md#L728)).
- **LAN / Cloudflare Tunnel (OPEN):** открытие скопированной общей ссылки-приглашения с двух независимых устройств, регистрация, повторный вход, пауза приглашения (блокирует новые аккаунты, но не вход существующих), отзыв и ротация ссылки без удаления уже вступивших игроков ([процедура L815](https://github.com/LunierVeil/Laterna-VTT/blob/191deac553efe8d23a6a40fe0e71275d5f3ec557/docs/CHECKLIST.md#L815)).
- **Несколько реальных игроков (OPEN):** одновременный drag разных токенов, быстрые последовательные движения, высокая сетевая задержка и отключение источника — после отказа команды или смены сцены не остаётся зависших ghosts и возврата устаревших позиций; также ручная проверка группового выделения (`Shift`+прямоугольник/клик, `Delete`/`Backspace`, `Esc`) со своими/общими/чужими токенами и обрывом сети посреди удаления при сохранении `Shift`+клик по двери у ГМ ([процедура L777](https://github.com/LunierVeil/Laterna-VTT/blob/191deac553efe8d23a6a40fe0e71275d5f3ec557/docs/CHECKLIST.md#L777), [L799](https://github.com/LunierVeil/Laterna-VTT/blob/191deac553efe8d23a6a40fe0e71275d5f3ec557/docs/CHECKLIST.md#L799), [L818](https://github.com/LunierVeil/Laterna-VTT/blob/191deac553efe8d23a6a40fe0e71275d5f3ec557/docs/CHECKLIST.md#L818)).
- **Физические Android / iPhone (OPEN):** touch-drag, системная отмена жеста, сворачивание приложения, поворот экрана (портретная/альбомная ориентация), взаимодействие с заполненным листом, снаряжением, сценами, панелями и пингами на 360–430 px; у второго клиента ghost исчезает, секретные токены и изображения не утекают ([процедура L684](https://github.com/LunierVeil/Laterna-VTT/blob/191deac553efe8d23a6a40fe0e71275d5f3ec557/docs/CHECKLIST.md#L684), [L800](https://github.com/LunierVeil/Laterna-VTT/blob/191deac553efe8d23a6a40fe0e71275d5f3ec557/docs/CHECKLIST.md#L800), [L817](https://github.com/LunierVeil/Laterna-VTT/blob/191deac553efe8d23a6a40fe0e71275d5f3ec557/docs/CHECKLIST.md#L817)).
- **Публичные и секретные броски, reconnect и `reduced motion` (OPEN):** ГМ и игрок на двух устройствах — совпадение значений кубиков и итога с чатом (броски из листа и `/r`, преимущество/помеха, движение токена во время анимации); секретный бросок ГМ без раскрытия формулы/значений и без анимации у игрока, сохранение секретности после reconnect без повторного проигрывания истории; отключение анимации с сохранением выбора после reload, системный `reduced motion` и серия быстрых бросков ([процедура L740–L743](https://github.com/LunierVeil/Laterna-VTT/blob/191deac553efe8d23a6a40fe0e71275d5f3ec557/docs/CHECKLIST.md#L740-L743)).
- **B14 (OPEN, P2):** ручная проверка прокрутки длинных PC/NPC/mob листов средней кнопкой мыши на исходной ОС/браузере в просмотре и правке (движение за край, колёсико, доступ к концу, закрытие/повторное открытие) ([процедура L816](https://github.com/LunierVeil/Laterna-VTT/blob/191deac553efe8d23a6a40fe0e71275d5f3ec557/docs/CHECKLIST.md#L816)).
- **Миграция PostgreSQL (условно, только если используется PostgreSQL вместо SQLite):** ручная проверка добавочных миграций схемы и сохранности данных на копии существующей PostgreSQL-базы (автопрогон CI использует SQLite). Проверка является условной эксплуатационной проверкой, а не безусловным release gate ([процедура L745](https://github.com/LunierVeil/Laterna-VTT/blob/191deac553efe8d23a6a40fe0e71275d5f3ec557/docs/CHECKLIST.md#L745), [L810](https://github.com/LunierVeil/Laterna-VTT/blob/191deac553efe8d23a6a40fe0e71275d5f3ec557/docs/CHECKLIST.md#L810)).
- **Issue #16 (OPEN):** ограничение памяти shader cache ([GitHub Issue #16](https://github.com/LunierVeil/Laterna-VTT/issues/16)).
- **Профиль замера производительности (baseline):** сценарий `30 токенов / 200 стен / 15 источников света` для проверки крайних случаев LOS, дверей, окон, FoW и освещения (профиль замера, не обещанный SLA).
