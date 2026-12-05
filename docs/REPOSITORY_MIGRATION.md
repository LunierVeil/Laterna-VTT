# Происхождение исходников и работа со снимками

Laterna VTT сохраняет происхождение из
[Alpha Legacy](https://github.com/LunierVeil/Laterna-VTT-Alpha-Legacy).
Авторство и условия описаны в [AUTHORS](../AUTHORS.md), [COPYRIGHT](../COPYRIGHT.md),
[LICENSE](../LICENSE), [CLA](../CLA.md) и [TRADEMARKS](../TRADEMARKS.md).
Новая раскладка документации не меняет авторство, лицензии или существующую историю Git.

Для безопасного source snapshot доступны [prepare-repository.py](../scripts/prepare-repository.py)
и [manifest-snapshot.py](../scripts/manifest-snapshot.py). Они проверяют пути и известные
credential patterns, не выполняют git init/push/reset/clean. Перед использованием
прочтите ограничения: private/local config, binaries и symlinks требуют проверки;
успешный known-pattern scan не доказывает отсутствие произвольных секретов.

Игровые DB/uploads/GM keys и персональные данные не являются исходниками и не должны
попадать в public snapshot. Пользовательские данные переносятся только по
[действующим backup/upgrade инструкциям](DEVELOPMENT.md#обновление-и-сохранность-данных).
Снимок исходников не заменяет instance backup или экспорт кампании.
