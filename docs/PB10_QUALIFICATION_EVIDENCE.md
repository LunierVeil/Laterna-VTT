# PB-10 — доказательства платформенной квалификации

Дата: 01.12.2026. Это результаты испытаний для независимого production review,
а не независимый архитектурный APPROVED. PR #106 остаётся Draft, Issue #51 OPEN.

## Исходники и границы доказательств

Первый production-срез зафиксирован в `4967432ae461aa5f28726cc74fea2d0ae1979c0e`.
`60205dd8a2d90eeae47ab278cf3e91606c59579c` меняет только документацию и Windows smoke adapters.
После этого в S5 закрыт воспроизведённый T08: повреждённый active_scene_id
не может раскрыть чужое имя/UUID или стать target select; каталог не выдаёт
foreign folder/reset-user UUID. Изменены только
read/parent checks в campaign_context, campaign_http и campaign_view в main.
Source S5 перечислен ниже; новый exact-HEAD CI указывается в PR.
Полный [source manifest](qualification/PB10_SOURCE_MANIFESTS.json) содержит
68 application files для каждого из пяти срезов, hashes контроллеров и harness.

| Срез | Использование | Canonical hash карты path→file SHA-256 |
| --- | --- | --- |
| S1 | Промежуточный synthetic ZIP, основная Portable матрица | `021e29078c8f1988e5e46df4e3bc27221e78dc6ae6e30a99082c0e39a1bdff7b` |
| S2 | Storage fix public restore, основная Profile матрица | `e23405129557ecf6e5fdb5f2298fc38f75856ba5d90a016e006fce58d5c9ff98` |
| S3 | Git source60205dd, финальная Linux матрица | `74d3ab9780ae9312137cb9b8e889ea68b96dfeee090a9afa400c50c77f5e1824` |
| S4 | Настоящий Windows CI ZIP60205dd, целевые Portable повторы | `41c8408c7418a72b080f7926a8d1e1132c2373234518ef5f6b116daaf03f6ef9` |
| S5 | Финальные T08 parent guards | `6ada129acecada4bb5f712e97283cfcb1521497b1b78fbae48a8e046b87f59a5` |

S2→S3 отличается только `auth.py` и `auth_http.py` (scoped inactive invite/reset).
Проверенные storage/commit/migration/recovery пути идентичны по SHA-256.
S3→S5 меняет только три файла с read/parent checks. Все остальные application files
идентичны; AST main отличается только campaign_view, lifespan/seed/handshake
не меняются. Schema, SQLite/VFS/journal, commit, locks и filesystem publication
не изменены. По критериям 7.2 спецификации повтор VM power-loss не требуется;
полный backend и профильный Chromium повторены для нового guard;
результат нового exact-HEAD CI указывается в PR.
S1→S3 дополнительно меняет guards Character owner, список персонажей,
сообщение CLI при неоднозначном выборе и public restore directory barriers.
Именно public restore повторён на final storage fix во всех FS и обоих Windows
режимах. S1 не используется как доказательство нового поведения public restore.

S4 проверен по ZIP checksum, SOURCE_COMMIT и всем 68 application sources.
У 66 текстовых файлов checkout Windows CRLF; после нормализации CRLF→LF
содержательных отличий от S3 нет. Raw hashes S4 сохранены отдельно.
Python 3.12.10 / SQLite 3.49.1: `python312.dll`, `python312.zip`, `sqlite3.dll`
побайтово совпадают с ранее квалифицированным runtime PB-08.

- ZIP: `Laterna-VTT-60205dd8a2d9-windows.zip`.
- ZIP SHA-256: `5f5e07b8b90b6af28585549c00e1611b3f62e6fa51bc11439ac1c331cf66a07f`.
- [Windows candidate46605979712](https://github.com/LunierVeil/Laterna-VTT/actions/runs/46605979712),
  attempt1, workflow_dispatch, source `60205dd8a2d90eeae47ab278cf3e91606c59579c`:
  Full CI required, extracted-package/full smoke и native standard-user
  qualification Profile/Portable — success; `publish=false`, publish skipped.
- [Fast CI push60205dd](https://github.com/LunierVeil/Laterna-VTT/actions/runs/46605916738),
  attempt1: backend/frontend success. Это историческое доказательство этого SHA;
  актуальные проверки последнего HEAD указываются в описании PR.

## Метод

Windows Server2025 Evaluation под KVM, фиксированный NTFS (P:, Fixed/Healthy),
обычный `pb08cvm`, отдельные Profile/Portable VM и DataHome. Ubuntu24.04/KVM:
ext4, Btrfs и XFS. Диски гипервизора `cache=none`; исходники Alpha/0001,
ключ и media только синтетические. Реальные пользовательские данные не открывались.

Reboot выполняется гостевой ОС с проверкой нового boot ID. Hard power-off:
QMP stop/quit гипервизора, новый запуск VM и новый boot ID; backend SIGKILL,
штатный lifespan exit и guest shutdown не выдаются за power-loss qualification.

Checkpoint confirmed-write исполняется непосредственно после успешного
production `campaign_lifecycle.commit(SessionLocal)` при живом lifespan/admission,
без readback или задержки перед отключением. Одна транзакция подтверждает запись,
Session.generation и InstanceState.generation. После старта проверяются record,
хеши, singleton/gen, integrity/FK, UUID/сцены/листы/медиа/ключ, исходники,
startup HOLD старого/пустого DataHome и отсутствие fallback/seed.

Public restore дополнительно проверяет отозванные сессии при сохранённых hashes
и selected campaign/gen; backup и исходник остаются неизменными. Recovery/rebind
проверяются как точные копии, без публичного restore-policy изменения сессий.

Harness: [PB10](../scripts/pb10-qualification.py),
[PB08 helpers](../scripts/pb08c-qualification.py),
[автоматизация матрицы](../scripts/pb10-vm-matrix.py).
VM/disks, controllers и необезличенные локальные диагностические логи сохранены
в `.pytest_cache/pb08c-platform` / `.pytest_cache/pb10-qualification` для владельца;
они не публикуются. Ни credentials, ни VM images, ни DB/key/media не включены
в этот обезличенный отчёт. Ниже только результаты и boot IDs.

## Результат и сохранённые отказы

| Проверка | Результат |
| --- | --- |
| Основная Windows матрица | Profile22 + Portable22 — PASS |
| Linux final source S3 | ext412 + Btrfs12 + XFS12 — PASS |
| Portable настоящий CI ZIP S4 | after-restore reboot/hard-off и confirmed-write reboot + три независимых hard-off — 6 PASS |
| Итого перечислено ниже | 86 успешных сценариев; разные source срезы явно обозначены |
| Public restore Red→Green | Первоначальный hard-off после restore терял опубликованный каталог на всех трёх Linux FS. После существующих file/directory barriers PB-08 финальные reboot/hard-off PASS, данные/сессии проверены |
| Runtime parent T08 Red→Green | Чужой active_scene_id ранее раскрывал имя сцены/принимался select. Восемь legacy/experimental сценариев active-scene/folder/reset-user воспроизведены; S5 закрывает выдачу чужих данных без изменения DB/pointer/sessions |
| Windows package smoke Red→Green | Run46604336511: старый тестовый POST без Origin/precondition →403. Test-only adapter исправлен; повтор46605979712 полностью success |
| Profile подготовка и controller | Первичная полная распаковка timeout до испытаний; восстановление VM, setup без перезаписи mapped Python. Отдельный прерванный controller SIGTERM143 не засчитан; полная последующая матрица22 PASS |

Не повторяется историческая полная матрица114 PB-08: перечислены конкретные
PB-10 transition/restore/commit пути. Между source срезами сопоставлены затронутые
инварианты. Доказательства synthetic VM не являются проверкой физического
отключения питания хоста или неподдерживаемых сетевых/cloud-sync файловых систем.

## Profile, S2

| Действие | Checkpoint | Повтор | Boot до | Boot после | Итог |
| --- | --- | --- | --- | --- | --- |
| reboot | before-source-fence | 0 | `639317485375000000` | `639317489215000000` | PASS |
| reboot | after-source-fence | 1 | `639317489215000000` | `639317489815000000` | PASS |
| reboot | staging | 2 | `639317489815000000` | `639317490415000000` | PASS |
| reboot | before-target-publish | 3 | `639317490415000000` | `639317491015000000` | PASS |
| reboot | after-target-publish | 4 | `639317491015000000` | `639317491625000000` | PASS |
| reboot | activation | 5 | `639317491625000000` | `639317492255000000` | PASS |
| reboot | after-activation | 6 | `639317492255000000` | `639317492995000000` | PASS |
| reboot | confirmed-write | 7 | `639317492995000000` | `639317493735000000` | PASS |
| reboot | recovery | 8 | `639317493735000000` | `639317494455000000` | PASS |
| reboot | after-restore | 9 | `639317494455000000` | `639317495185000000` | PASS |
| hard-power-off | before-source-fence | 10 | `639317495185000000` | `639317495845000000` | PASS |
| hard-power-off | after-source-fence | 11 | `639317495845000000` | `639317496415000000` | PASS |
| hard-power-off | staging | 12 | `639317496415000000` | `639317496985000000` | PASS |
| hard-power-off | before-target-publish | 13 | `639317496985000000` | `639317497565000000` | PASS |
| hard-power-off | after-target-publish | 14 | `639317497565000000` | `639317498135000000` | PASS |
| hard-power-off | activation | 15 | `639317498135000000` | `639317498745000000` | PASS |
| hard-power-off | after-activation | 16 | `639317498745000000` | `639317499495000000` | PASS |
| hard-power-off | confirmed-write | 17 | `639317499495000000` | `639317500165000000` | PASS |
| hard-power-off | recovery | 18 | `639317500165000000` | `639317500855000000` | PASS |
| hard-power-off | after-restore | 19 | `639317500855000000` | `639317501555000000` | PASS |
| hard-power-off | confirmed-write | 20 | `639317501555000000` | `639317502255000000` | PASS |
| hard-power-off | confirmed-write | 21 | `639317502255000000` | `639317502935000000` | PASS |

## Portable, S1 (промежуточный срез)

| Действие | Checkpoint | Повтор | Boot до | Boot после | Итог |
| --- | --- | --- | --- | --- | --- |
| reboot | before-source-fence | 0 | `639317478225000000` | `639317480595000000` | PASS |
| reboot | after-source-fence | 1 | `639317480595000000` | `639317481245000000` | PASS |
| reboot | staging | 2 | `639317481245000000` | `639317481885000000` | PASS |
| reboot | before-target-publish | 3 | `639317481885000000` | `639317482455000000` | PASS |
| reboot | after-target-publish | 4 | `639317482455000000` | `639317483035000000` | PASS |
| reboot | activation | 5 | `639317483035000000` | `639317483645000000` | PASS |
| reboot | after-activation | 6 | `639317483645000000` | `639317484355000000` | PASS |
| reboot | confirmed-write | 7 | `639317484355000000` | `639317485045000000` | PASS |
| reboot | recovery | 8 | `639317485045000000` | `639317486015000000` | PASS |
| reboot | after-restore | 9 | `639317486015000000` | `639317487085000000` | PASS |
| hard-power-off | before-source-fence | 10 | `639317487085000000` | `639317487925000000` | PASS |
| hard-power-off | after-source-fence | 11 | `639317487925000000` | `639317488505000000` | PASS |
| hard-power-off | staging | 12 | `639317488505000000` | `639317489095000000` | PASS |
| hard-power-off | before-target-publish | 13 | `639317489095000000` | `639317489685000000` | PASS |
| hard-power-off | after-target-publish | 14 | `639317489685000000` | `639317490285000000` | PASS |
| hard-power-off | activation | 15 | `639317490285000000` | `639317490915000000` | PASS |
| hard-power-off | after-activation | 16 | `639317490915000000` | `639317491655000000` | PASS |
| hard-power-off | confirmed-write | 17 | `639317491655000000` | `639317492365000000` | PASS |
| hard-power-off | recovery | 18 | `639317492365000000` | `639317493075000000` | PASS |
| hard-power-off | after-restore | 19 | `639317493075000000` | `639317493795000000` | PASS |
| hard-power-off | confirmed-write | 20 | `639317493795000000` | `639317494495000000` | PASS |
| hard-power-off | confirmed-write | 21 | `639317494495000000` | `639317495195000000` | PASS |

## ext4, S3

| Действие | Checkpoint | Повтор | Boot до | Boot после | Итог |
| --- | --- | --- | --- | --- | --- |
| reboot | staging | — | `d233b38c-cf23-4f7f-bee2-f0948dd15343` | `bc6ea976-2bf6-4938-8ae7-be1f62293b16` | PASS |
| reboot | after-target-publish | — | `bc6ea976-2bf6-4938-8ae7-be1f62293b16` | `342e5704-37f4-4cff-8f3d-281510a25a56` | PASS |
| reboot | activation | — | `342e5704-37f4-4cff-8f3d-281510a25a56` | `14227894-7451-4cc6-a7ca-7cd72aadd703` | PASS |
| reboot | confirmed-write | — | `14227894-7451-4cc6-a7ca-7cd72aadd703` | `9ec910c1-8fd7-46c1-9a5e-ef862f6c236c` | PASS |
| reboot | recovery | — | `9ec910c1-8fd7-46c1-9a5e-ef862f6c236c` | `57318330-728f-4944-bc7e-9cc3539f4e7d` | PASS |
| reboot | after-restore | — | `57318330-728f-4944-bc7e-9cc3539f4e7d` | `63337186-eaef-429e-92e0-86d64dfffce5` | PASS |
| hard-power-off | staging | — | `63337186-eaef-429e-92e0-86d64dfffce5` | `c84e2380-03e5-4c86-bc49-a776730135eb` | PASS |
| hard-power-off | after-target-publish | — | `c84e2380-03e5-4c86-bc49-a776730135eb` | `912820bc-b584-4fd8-ac96-0c9049b7ea7d` | PASS |
| hard-power-off | activation | — | `912820bc-b584-4fd8-ac96-0c9049b7ea7d` | `c0bbceb3-087a-46d3-9e75-e89f1a02b88d` | PASS |
| hard-power-off | confirmed-write | — | `c0bbceb3-087a-46d3-9e75-e89f1a02b88d` | `1ded9fcd-21f2-4c00-bbf8-9c9a77bf0a0e` | PASS |
| hard-power-off | recovery | — | `1ded9fcd-21f2-4c00-bbf8-9c9a77bf0a0e` | `d7478ca7-4ed0-4b81-9dca-36b74cec3849` | PASS |
| hard-power-off | after-restore | — | `d7478ca7-4ed0-4b81-9dca-36b74cec3849` | `4388b4b2-349b-407b-bccd-fcc61b34254c` | PASS |

## Btrfs, S3

| Действие | Checkpoint | Повтор | Boot до | Boot после | Итог |
| --- | --- | --- | --- | --- | --- |
| reboot | staging | — | `676d3dbd-084c-49db-a61d-e2af0e4f4383` | `66e097f2-8fe5-4942-9131-e77697f5fc62` | PASS |
| reboot | after-target-publish | — | `66e097f2-8fe5-4942-9131-e77697f5fc62` | `27b7814e-8dd8-4d4d-9b6c-665863e1e33b` | PASS |
| reboot | activation | — | `27b7814e-8dd8-4d4d-9b6c-665863e1e33b` | `7d89e8b7-5a5e-4d04-9036-8e5f5bb0bd94` | PASS |
| reboot | confirmed-write | — | `7d89e8b7-5a5e-4d04-9036-8e5f5bb0bd94` | `62ddaffb-4993-4820-9266-0f00e26863d1` | PASS |
| reboot | recovery | — | `62ddaffb-4993-4820-9266-0f00e26863d1` | `c722fcfa-2b14-4d23-916a-0ea990b17675` | PASS |
| reboot | after-restore | — | `c722fcfa-2b14-4d23-916a-0ea990b17675` | `38566163-be8a-431d-918f-c73a5a84e556` | PASS |
| hard-power-off | staging | — | `38566163-be8a-431d-918f-c73a5a84e556` | `faffd18e-108f-4eb0-a14b-23843aa29335` | PASS |
| hard-power-off | after-target-publish | — | `faffd18e-108f-4eb0-a14b-23843aa29335` | `9563684c-948b-45cb-ba81-7204a481764c` | PASS |
| hard-power-off | activation | — | `9563684c-948b-45cb-ba81-7204a481764c` | `87f2aca3-cb51-4ce8-acdf-39b77535fdec` | PASS |
| hard-power-off | confirmed-write | — | `87f2aca3-cb51-4ce8-acdf-39b77535fdec` | `c3d64aab-3a42-45ac-a1a6-48a6f8871d02` | PASS |
| hard-power-off | recovery | — | `c3d64aab-3a42-45ac-a1a6-48a6f8871d02` | `d827f952-66da-4a94-88b4-ba6e600c548a` | PASS |
| hard-power-off | after-restore | — | `d827f952-66da-4a94-88b4-ba6e600c548a` | `fdaf7bcd-7753-4c54-9d85-c7d68820f669` | PASS |

## XFS, S3

| Действие | Checkpoint | Повтор | Boot до | Boot после | Итог |
| --- | --- | --- | --- | --- | --- |
| reboot | staging | — | `7bb74d2b-9d8f-4061-9a6c-be2a3fc93b13` | `f260eb63-5933-474e-9abb-0f62b8961a59` | PASS |
| reboot | after-target-publish | — | `f260eb63-5933-474e-9abb-0f62b8961a59` | `dc7a33bc-be1f-48e1-bdcc-58f9ef4c24c4` | PASS |
| reboot | activation | — | `dc7a33bc-be1f-48e1-bdcc-58f9ef4c24c4` | `12d80b2a-964b-4176-9ce8-489e44edfafe` | PASS |
| reboot | confirmed-write | — | `12d80b2a-964b-4176-9ce8-489e44edfafe` | `58187998-bab5-4b86-9c1d-56c35a296a7a` | PASS |
| reboot | recovery | — | `58187998-bab5-4b86-9c1d-56c35a296a7a` | `c166ea84-031c-4cb3-b092-34480b022bfe` | PASS |
| reboot | after-restore | — | `c166ea84-031c-4cb3-b092-34480b022bfe` | `40d73493-bece-4dbf-b0f8-bc570613763a` | PASS |
| hard-power-off | staging | — | `40d73493-bece-4dbf-b0f8-bc570613763a` | `d38a37b9-3668-42c9-b287-eab4617f8be9` | PASS |
| hard-power-off | after-target-publish | — | `d38a37b9-3668-42c9-b287-eab4617f8be9` | `8a6d2808-eaac-4183-9a67-5704b4a00eee` | PASS |
| hard-power-off | activation | — | `8a6d2808-eaac-4183-9a67-5704b4a00eee` | `67f1cc67-1d15-47c9-90b9-ca25ad9469ce` | PASS |
| hard-power-off | confirmed-write | — | `67f1cc67-1d15-47c9-90b9-ca25ad9469ce` | `1a28f90a-b40d-415e-bcd9-a3d1bbbc16ee` | PASS |
| hard-power-off | recovery | — | `1a28f90a-b40d-415e-bcd9-a3d1bbbc16ee` | `705e6447-5240-451a-b08a-2f35f6348272` | PASS |
| hard-power-off | after-restore | — | `705e6447-5240-451a-b08a-2f35f6348272` | `c0d07905-9a6e-401f-b394-b8ef7a7f08dc` | PASS |

## Portable CI ZIP, S4

| Действие | Checkpoint | Повтор | Boot до | Boot после | Итог |
| --- | --- | --- | --- | --- | --- |
| reboot | after-restore | 0 | `639317502725000000` | `639317503285000000` | PASS |
| reboot | confirmed-write | 1 | `639317503285000000` | `639317503955000000` | PASS |
| hard-power-off | after-restore | 2 | `639317503955000000` | `639317504685000000` | PASS |
| hard-power-off | confirmed-write | 3 | `639317504685000000` | `639317505565000000` | PASS |
| hard-power-off | confirmed-write | 4 | `639317505565000000` | `639317506285000000` | PASS |
| hard-power-off | confirmed-write | 5 | `639317506285000000` | `639317506965000000` | PASS |
