# Технические правила Laterna VTT

FastAPI, React/TypeScript, PixiJS 8 и один Zustand store. Начните с
[руководства разработчика](docs/DEVELOPMENT.md), [архитектуры](docs/ARCHITECTURE.md)
и [правил участия](CONTRIBUTING.md). Для модулей действуют
[web/AGENTS.md](web/AGENTS.md) и [server/AGENTS.md](server/AGENTS.md).

## Контракты и безопасность

- Сервер авторитетен для команд, прав, бросков, видимости и recipients REST/WS/media.
  PixiJS и клиентские IDs не являются границей авторизации. Скрытые объекты,
  GM data и приватные медиа не должны попадать неавторизованным пользователям.
- Сохраняйте seq/cmd_id/base_seq, reconnect, campaign/generation/session/scene
  проверки и persisted compatibility. [Campaign Context](docs/PB10_CAMPAIGN_CONTEXT.md).
- Один плоский Zustand store: UI использует state/public, app/session — ограниченный
  state/bridge. Высокочастотные координаты и drag-preview остаются вне store.
- Нельзя менять пользовательские DB/uploads/ключи без разрешения владельца данных.
  Тесты используют только изолированные временные данные. Не применять reset/clean,
  down -v, удаление DataHome или ключей как диагностику. Upgrade требует проверенного
  backup/restore, сохранения исходника и действующих [gates](docs/PB08_ALEMBIC.md).
- Реализуйте согласованную задачу, переиспользуйте текущие компоненты. Новые
  abstraction/schema/protocol changes должны иметь проверяемое обоснование.
- Встроенная игровая система — D&D 5e 2014; wire keys dnd5e/mob сохраняются.
  Геометрия LOS сама по себе не является authorization API.

## Git workflow

Перед правками сверяйте актуальный master, ветку, PR HEAD и локальный diff.
Не перезаписывайте чужие изменения, не делайте force-push и прямой push в master.
Проверки и review относятся к точному SHA; исторический зелёный CI их не заменяет.

Изменения проходят независимое review и [CI/CD](docs/CI_CD.md). Fast CI не разрешает
merge. Ready PR требует Full CI и CI required для актуального test merge; перед
merge проверяются head/base/test merge и отсутствие конфликтов. Защиту ветки,
assertions, counts, timeouts и release gates не ослаблять. Публикация релиза и
изменение branch protection требуют отдельного разрешения сопровождающего.

Коммиты оформляются по-русски; описание после Conventional Commits prefix — русское.
Не публикуйте secrets, приватные игровые данные и локальные конфигурации.
