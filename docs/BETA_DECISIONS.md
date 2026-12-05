# Технические решения и границы Laterna VTT

Этот публичный документ описывает действующие ограничения и совместимость.
Планы функций — в [публичной roadmap](PUBLIC_ROADMAP.md), текущие возможности —
в [README](../README.md). Исторические формулировки не являются новым разрешением
на изменение runtime, схемы или пользовательских данных.

## Восемь продуктовых решений — APPROVED

Идентификаторы сохранены для ссылок из технических контрактов.

| ID | Публичный контракт |
| --- | --- |
| LTR-DEC-001 | Несколько сохраняемых кампаний, одна активная партия, owner session отдельно от gameplay. Реализованный контракт: [PB-10](PB10_CAMPAIGN_CONTEXT.md). |
| LTR-DEC-002 | Модульный монолит FastAPI, сохранение REST/WS и транзакционных границ. [Backend boundaries](PB09A_BACKEND_MODULARITY.md). |
| LTR-DEC-003 | Сервер проверяет доступ к защищённым объектам/GM data и получателей событий. Renderer/URL не даёт прав. Полный per-object AccessPolicy для всех материалов этим не заявляется. |
| LTR-DEC-004 | SQLite/DataHome, backup/restore, Alembic и сохранение Alpha source при upgrade. [Lifecycle](PB08_ALEMBIC.md). |
| LTR-DEC-005 | LAN/Porthole; существующие tunnel modes экспериментальны. Автотесты не подтверждают любую ОС/сеть. |
| LTR-DEC-006 | SRD provenance, pinned source/hash и отдельные права переводов/изображений. [Каталог](PB20A_SRD_BESTIARY.md). Неподтверждённые права не считаются разрешением. |
| LTR-DEC-007 C | Foundation развивается по публичной roadmap. Реализация отдельных компонентов не означает выпуск всей Beta. |
| LTR-DEC-008 | Встроенный rules engine — D&D 5e 2014/SRD 5.1, wire keys dnd5e/mob сохраняются. |

## Шесть технических уточнений — APPROVED

- G1: один SQLite на DataHome; доверенный campaign binding, а не клиентский ID.
- G2: защита выполняется сервером при чтении, изменении и рассылке. Приватные
  медиа/preview/search требуют соответствующей policy; полный будущий perimeter не заявляется готовым.
- G3: согласованный instance backup/restore, automatic/manual/pre-upgrade gates.
- G4: provenance, лицензии и независимая проверка спорных SRD источников обязательны.
- G5: [UVTT parser](PB17A_UVTT_PARSER.md) проверяет inputs/budgets; полноценная UI-публикация отдельна.
- G6: материалы кампании требуют единой модели прав; будущий editor/storage контракт не подменяет AS-IS.

## Архитектурные инварианты и порядок

Несовместимая persisted/schema правка требует безопасной миграции и проверенного
backup/restore до работы с данными. Нельзя обходить gates ручным ALTER TABLE,
удалением SQLite, ключей или сочетанием старых readers с новой схемой.

Сохраняются seq/cmd_id/base_seq, reconnect, session/campaign/generation/scene/CSRF
проверки. Один Zustand store, state/public и ограниченный app/session bridge;
координаты рендера/drag-preview вне store. Сервер определяет recipients, PixiJS рисует.

Instance backup содержит все кампании, media и необходимые ключи; его нельзя
передавать игроку как экспорт кампании. Alpha upgrade копирует и проверяет данные,
не уничтожает исходник. Platform guarantees ограничены [qualification evidence](PB10_QUALIFICATION_EVIDENCE.md).

## Не объявлять готовым

Beta 0.5 не выпущена. Experimental LOS не равен полной сохраняемой разведке;
UVTT parser и SRD adapter не равны завершённому UI. Полный AccessPolicy и материалы
не считаются реализованными лишь из-за существования геометрии или типов.

## PB-04: уточнение Owner W3

Действующая семантика стен/дверей и projection определяется [W3](PB04_W3.md).
Изменение имён/раскладки документов не меняет этот контракт.
