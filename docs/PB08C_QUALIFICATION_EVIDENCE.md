# Журнал квалификации PB-08C

Проверяемый коммит — `ce2b2dd5a595f63d6268a539ed569737d7279e3f`.
Исходники runtime совпадают с принятым архитектурным HEAD
`525f2db65b14660455682ca96e3598c4f887e094`. Матрица выполнена 28 ноября
2026 года на Ubuntu 24.04.5 LTS в QEMU 11.1.3 с KVM. Диск гостя и тестовые
диски подключены через virtio с `cache=none`. ext4 использовал корневой диск,
Btrfs и XFS использовали отдельные локальные виртуальные диски. Условия и
команды сценария приведены в [протоколе приёмки](PB08C_OFFLINE_ACTIVATION.md#воспроизводимая-приёмка).

| Файловая система | Штатная перезагрузка | Жёсткое выключение ВМ |
| --- | ---: | ---: |
| ext4 | 11/11 | 11/11 |
| Btrfs | 11/11 | 11/11 |
| XFS | 11/11 | 11/11 |

Штатная перезагрузка выполнялась командой `systemctl reboot` внутри гостя.
Для жёсткого выключения хост использовал QMP `stop` и затем `quit`, после
чего загрузил тот же диск заново. Гостевой shutdown в этой серии не
вызывался. Это отключение ВМ при работающем хосте. Результаты отдельной серии
с завершением процесса backend в таблицу не входят.

Сигнал `confirmed-write` появляется сразу после `await session.commit()`,
пока сессия и lifespan работают. Отдельная проверка попыткой получить
исключительный lease до выключения подтвердила, что backend продолжает
удерживать общий lease. После каждой остановки проверялись смена boot ID,
явный PASS harness и инварианты для соответствующей точки. В активной цели
проверялись подтверждённая запись, UUID, сцены, листы, хеши медиа и ключа ГМ.
Сценарии также проверяли отказ запуска Alpha и пустого DataHome.

Первый XFS-диск был создан с включёнными по умолчанию возможностями
`exchange` и `parent`, которые ядро гостя не смогло смонтировать. Матрица
XFS прошла на заново размеченном синтетическом диске с
`mkfs.xfs -i exchange=0 -n parent=0`.

[Fast CI](https://github.com/LunierVeil/Laterna-VTT/actions/runs/46089360300)
и [Windows candidate с publish=false](https://github.com/LunierVeil/Laterna-VTT/actions/runs/46089535576)
на том же SHA. Hosted Windows подтверждает Profile и Portable под обычной
учётной записью. Результаты NTFS из управляемого гостя приведены ниже. Профильные регрессии
PB-05–08 и SQLite на Python 3.12 дали 164 успешных теста и два пропуска
из-за gate файловой системы хоста.

## Строки журнала Linux

Колонки — ФС, способ остановки, контрольная точка, boot ID до, boot ID после,
результат. Журнал содержит только синтетические сценарии.

```text
ext4	reboot	before-source-fence	47e11a5e-739a-420e-afae-322bab5adb24	e4e7c3d7-289c-4b10-9485-8faf5c02f274	PASS
ext4	reboot	after-source-fence	e4e7c3d7-289c-4b10-9485-8faf5c02f274	3683c9cb-e927-4265-a38d-1a31cdbdc031	PASS
ext4	reboot	staging	3683c9cb-e927-4265-a38d-1a31cdbdc031	061ce1cd-d975-4d35-b582-96fa819a1819	PASS
ext4	reboot	before-target-publish	061ce1cd-d975-4d35-b582-96fa819a1819	ab5aa38c-d2e7-48ff-9101-e50c2d4ab525	PASS
ext4	reboot	after-target-publish	ab5aa38c-d2e7-48ff-9101-e50c2d4ab525	030a5c7d-1d00-438b-95f4-54b9c5502e3a	PASS
ext4	reboot	activation	030a5c7d-1d00-438b-95f4-54b9c5502e3a	d4f9bc97-22a9-4d1f-bb73-2b46aabfe3fc	PASS
ext4	reboot	after-activation	d4f9bc97-22a9-4d1f-bb73-2b46aabfe3fc	d4be933d-7402-4345-bdda-c4f22ac20f94	PASS
ext4	reboot	confirmed-write	d4be933d-7402-4345-bdda-c4f22ac20f94	0b1f0cd3-e20f-41bc-b11f-30004255f0de	PASS
ext4	reboot	sqlite-rollback	0b1f0cd3-e20f-41bc-b11f-30004255f0de	21ada39b-3809-4d3f-9c1c-8ef251a2f69b	PASS
ext4	reboot	sqlite-wal	21ada39b-3809-4d3f-9c1c-8ef251a2f69b	e96a08a4-8a38-4588-88a5-41004bab1bfc	PASS
ext4	reboot	recovery	e96a08a4-8a38-4588-88a5-41004bab1bfc	484f6e2b-b5ed-4b80-870e-b3deff5cc420	PASS
ext4	hard-power-off	before-source-fence	484f6e2b-b5ed-4b80-870e-b3deff5cc420	a1b88b8c-9f6d-4752-8ff0-eeda55c8fbbe	PASS
ext4	hard-power-off	after-source-fence	a1b88b8c-9f6d-4752-8ff0-eeda55c8fbbe	016b8fad-9a7d-4456-b39c-9145f30cea00	PASS
ext4	hard-power-off	staging	016b8fad-9a7d-4456-b39c-9145f30cea00	012e5688-d64b-4e5e-85af-d899929bbe56	PASS
ext4	hard-power-off	before-target-publish	012e5688-d64b-4e5e-85af-d899929bbe56	9b107d34-8626-4d5b-904b-9dec33cad115	PASS
ext4	hard-power-off	after-target-publish	9b107d34-8626-4d5b-904b-9dec33cad115	4dbdb8a7-ed0b-4ee0-9345-d0bfe0c56296	PASS
ext4	hard-power-off	activation	4dbdb8a7-ed0b-4ee0-9345-d0bfe0c56296	00382b1a-8eab-4207-95f3-22b2b2f4bf04	PASS
ext4	hard-power-off	after-activation	00382b1a-8eab-4207-95f3-22b2b2f4bf04	4540ae96-014f-452a-89eb-b00696b44104	PASS
ext4	hard-power-off	confirmed-write	4540ae96-014f-452a-89eb-b00696b44104	80ac4b08-6fa1-4028-88e1-065501af6cc6	PASS
ext4	hard-power-off	sqlite-rollback	80ac4b08-6fa1-4028-88e1-065501af6cc6	80223a08-5002-4f78-ab56-4c0b8de3f26f	PASS
ext4	hard-power-off	sqlite-wal	80223a08-5002-4f78-ab56-4c0b8de3f26f	bcd37bdc-0b98-4a49-a150-f817ef4d0d04	PASS
ext4	hard-power-off	recovery	bcd37bdc-0b98-4a49-a150-f817ef4d0d04	cf623b2c-d358-48c6-8870-84e2cd33ab69	PASS
btrfs	reboot	before-source-fence	eb50b9ad-d56d-40b8-ae15-b72cbb80b1aa	09e63d63-9c82-4392-ac2b-3b9d41bf27f7	PASS
btrfs	reboot	after-source-fence	09e63d63-9c82-4392-ac2b-3b9d41bf27f7	709c4c0e-00cc-43e1-badd-aabaff692c55	PASS
btrfs	reboot	staging	709c4c0e-00cc-43e1-badd-aabaff692c55	4ebc2b48-60b6-429b-a5f0-8d7025576200	PASS
btrfs	reboot	before-target-publish	4ebc2b48-60b6-429b-a5f0-8d7025576200	03d54393-87e8-4ac1-bb4a-19459be1c94e	PASS
btrfs	reboot	after-target-publish	03d54393-87e8-4ac1-bb4a-19459be1c94e	ee780760-0bd3-40ad-a3de-6537e972c357	PASS
btrfs	reboot	activation	ee780760-0bd3-40ad-a3de-6537e972c357	f1db0ea0-f423-4103-b42f-921f9f5d83a6	PASS
btrfs	reboot	after-activation	f1db0ea0-f423-4103-b42f-921f9f5d83a6	21ed6e80-fdc2-4768-a0b8-ca01fdec6c02	PASS
btrfs	reboot	confirmed-write	21ed6e80-fdc2-4768-a0b8-ca01fdec6c02	ef615063-4a0a-4f6e-b519-dcd025679ee9	PASS
btrfs	reboot	sqlite-rollback	ef615063-4a0a-4f6e-b519-dcd025679ee9	f5ad6bb4-6a37-4385-a75a-ff55fb747e3a	PASS
btrfs	reboot	sqlite-wal	f5ad6bb4-6a37-4385-a75a-ff55fb747e3a	8c889a81-839c-4aeb-b4fa-6b47fc738745	PASS
btrfs	reboot	recovery	8c889a81-839c-4aeb-b4fa-6b47fc738745	495af7f1-7209-4643-9a28-868c1b13d521	PASS
btrfs	hard-power-off	before-source-fence	495af7f1-7209-4643-9a28-868c1b13d521	a876ca84-8d08-41c6-9147-84a609be9eaa	PASS
btrfs	hard-power-off	after-source-fence	a876ca84-8d08-41c6-9147-84a609be9eaa	deb7f33e-4dc1-43bd-bc9e-7788ff6f9eb5	PASS
btrfs	hard-power-off	staging	deb7f33e-4dc1-43bd-bc9e-7788ff6f9eb5	fdaf7456-b67d-4856-b071-ede3be299170	PASS
btrfs	hard-power-off	before-target-publish	fdaf7456-b67d-4856-b071-ede3be299170	de76ae75-153c-40c9-aaac-b9ebb5441689	PASS
btrfs	hard-power-off	after-target-publish	de76ae75-153c-40c9-aaac-b9ebb5441689	2047c56d-7b40-4e0f-a146-e1b213f4d06e	PASS
btrfs	hard-power-off	activation	2047c56d-7b40-4e0f-a146-e1b213f4d06e	0b841516-9200-4ad1-b9a3-5199a1d3b404	PASS
btrfs	hard-power-off	after-activation	0b841516-9200-4ad1-b9a3-5199a1d3b404	d7d8e582-5cb6-4a13-8a5f-f75427cab755	PASS
btrfs	hard-power-off	confirmed-write	d7d8e582-5cb6-4a13-8a5f-f75427cab755	58a3fa3a-a3ff-4df6-8f05-586de6e55bc4	PASS
btrfs	hard-power-off	sqlite-rollback	58a3fa3a-a3ff-4df6-8f05-586de6e55bc4	3211b422-92a6-4d1f-88c3-618c801529b8	PASS
btrfs	hard-power-off	sqlite-wal	3211b422-92a6-4d1f-88c3-618c801529b8	e84ec68d-f778-4934-9f2d-fde24c14134c	PASS
btrfs	hard-power-off	recovery	e84ec68d-f778-4934-9f2d-fde24c14134c	e2a76bd4-3edb-42e6-81b9-75af771a113d	PASS
xfs	reboot	before-source-fence	fcf337aa-7b57-43c7-8c4f-727d335db7ce	c04087cb-d50c-4b68-9648-c17181057aa8	PASS
xfs	reboot	after-source-fence	c04087cb-d50c-4b68-9648-c17181057aa8	7b64b85f-2519-473c-a0a1-b05fca307da4	PASS
xfs	reboot	staging	7b64b85f-2519-473c-a0a1-b05fca307da4	0b79289a-4034-4ace-901c-912a857b2ca8	PASS
xfs	reboot	before-target-publish	0b79289a-4034-4ace-901c-912a857b2ca8	bfc181eb-25f5-47c1-a2c0-2bd80a64c72e	PASS
xfs	reboot	after-target-publish	bfc181eb-25f5-47c1-a2c0-2bd80a64c72e	aeab9958-f17e-4373-ab4c-c3a848f70cfa	PASS
xfs	reboot	activation	aeab9958-f17e-4373-ab4c-c3a848f70cfa	1e89ab87-28c0-46ac-b05e-ba3f3061f72c	PASS
xfs	reboot	after-activation	1e89ab87-28c0-46ac-b05e-ba3f3061f72c	394d6a2b-e6ec-4278-aa76-c832214077a8	PASS
xfs	reboot	confirmed-write	394d6a2b-e6ec-4278-aa76-c832214077a8	f3dfe81f-794d-46b6-8756-db4b004ef8bd	PASS
xfs	reboot	sqlite-rollback	f3dfe81f-794d-46b6-8756-db4b004ef8bd	a984082a-cdea-48cd-969f-3ea8086c78b9	PASS
xfs	reboot	sqlite-wal	a984082a-cdea-48cd-969f-3ea8086c78b9	157fb5b2-9445-497d-8891-484e7697bb24	PASS
xfs	reboot	recovery	157fb5b2-9445-497d-8891-484e7697bb24	00eace36-5552-4f9f-919b-f165decba7c4	PASS
xfs	hard-power-off	before-source-fence	00eace36-5552-4f9f-919b-f165decba7c4	3f329d0b-ac5d-4108-ae00-24c1ef477685	PASS
xfs	hard-power-off	after-source-fence	3f329d0b-ac5d-4108-ae00-24c1ef477685	509e4abc-892a-43ae-96ee-c66ea6e1c8ad	PASS
xfs	hard-power-off	staging	509e4abc-892a-43ae-96ee-c66ea6e1c8ad	b8e802fc-d2f8-4f32-86bd-2d643c318ad2	PASS
xfs	hard-power-off	before-target-publish	b8e802fc-d2f8-4f32-86bd-2d643c318ad2	930193db-4c61-40fa-8013-df6b685c9ec2	PASS
xfs	hard-power-off	after-target-publish	930193db-4c61-40fa-8013-df6b685c9ec2	535c4713-5ba8-4f17-90ae-c70143a2a671	PASS
xfs	hard-power-off	activation	535c4713-5ba8-4f17-90ae-c70143a2a671	961fb8d3-5d8f-400b-b572-d54042f23b7e	PASS
xfs	hard-power-off	after-activation	961fb8d3-5d8f-400b-b572-d54042f23b7e	934e8d7b-cb96-4d26-87a4-f78af0df7595	PASS
xfs	hard-power-off	confirmed-write	934e8d7b-cb96-4d26-87a4-f78af0df7595	c1a1c6eb-f426-40e4-9507-5e0812522a6d	PASS
xfs	hard-power-off	sqlite-rollback	c1a1c6eb-f426-40e4-9507-5e0812522a6d	fdc062ee-80ee-40fd-8134-0cda14cd9bd8	PASS
xfs	hard-power-off	sqlite-wal	fdc062ee-80ee-40fd-8134-0cda14cd9bd8	5889a728-f306-432b-8ccc-e03d1e6ab0dc	PASS
xfs	hard-power-off	recovery	5889a728-f306-432b-8ccc-e03d1e6ab0dc	a08beb04-6f5a-41f2-89ef-a18fb3416a9e	PASS
```

## Windows NTFS

Официальный локальный Windows Server 2025 Evaluation, build 26100.1742,
QEMU 11.1.3 с KVM. DataHome каждого сценария лежал на отдельном фиксированном
диске NTFS, подключённом как SATA с `cache=none`. Кандидат и harness имеют
SHA `ce2b2dd5a595f63d6268a539ed569737d7279e3f`.
[ZIP и SHA-256](https://github.com/LunierVeil/Laterna-VTT/actions/runs/46089535576/artifacts/15240807677).

Harness запускался локально через Task Scheduler под обычной учётной
записью с разрешением пакетного входа и `--require-standard-user`. Отдельный
административный SSH-канал запускал задачу, собирал вывод, считывал
`LastBootUpTime` и вызывал гостевой `shutdown /r /t 0` для штатной
перезагрузки. В серии hard power-off хост остановил гостевые CPU командой
QMP `stop`, завершил QEMU командой `quit` и снова подключил тот же диск.
Гостевой shutdown в этой серии не вызывался.

После серии аварийных выключений гостевой загрузчик открыл экран
восстановления Windows. На двух тестовых гостях выбран обычный запуск и для
повтора задана политика BCD `IgnoreAllFailures`. Она позволяет Windows
продолжить загрузку после повторных отключений питания. Эта настройка
применялась только к загрузчику тестовых ВМ. Первый прогон Portable на
точке `staging` прерван из-за зависшей загрузки гостя. После сброса
гостевой ВМ сценарий повторён на новом fixture. В журнал входит только
свежий повтор с отдельным жёстким выключением.
[Политики загрузки Windows](https://learn.microsoft.com/en-us/windows-hardware/drivers/devtest/bcdedit--set#boot-settings).

### Блокер сохранности подтверждённой записи

На контрольной точке `confirmed-write` штатный `SessionLocal.commit()`
завершился успешно при `PRAGMA synchronous=3`. После hard power-off на
Profile и Portable появлялся `lanterna.db-journal`. Штатный запуск
отказывал до записи. Явный SQLite recovery завершался, но ожидаемая
подтверждённая запись отсутствовала. Чтение SQLite после recovery
показало начальное значение «Песочница» в обоих режимах. Отдельная проверка
подтвердила целостность SQLite и остальное содержимое стола, включая
UUID, сцены, листы, медиа и ключ ГМ, а также запрет старого или пустого
DataHome.

В ZIP встроены Python 3.12.10 и SQLite 3.49.1 (source ID
`873d4e274b4988d260ba8354a9718324a1c26187a4ab4c1cc0227c03d0f10e70`).
Наблюдение согласуется с реализацией SQLite на Windows. Её
`winDelete()` игнорирует аргумент `syncDir`.
[Исходник Windows VFS SQLite 3.49.1](https://github.com/sqlite/sqlite/blob/version-3.49.1/src/os_win.c#L5350-L5354).

Для воспроизведения использовать `--pause confirmed-write` и
`--require-standard-user` на подготовленном NTFS-госте. После сигнала
выключить гостя со стороны гипервизора и выполнить `--resume` с той же
точкой. При отказе на SQLite sidecar тот же fixture можно проверить
существующей веткой явного восстановления, передав `--pause sqlite-rollback
--resume <PB08C_VM_FIXTURE>`. Она запускает `recover` и проверяет наличие
подтверждённой строки. В этих испытаниях ручное удаление sidecars не
выполнялось. В этой исторической итерации Windows production gate оставался закрытым.

### Матрица Windows

| Режим | Штатная перезагрузка | Жёсткое выключение ВМ |
| --- | ---: | ---: |
| Profile | 11/11 | 10/11 |
| Portable | 11/11 | 10/11 |

Колонки — ФС, режим, способ остановки, контрольная точка, ticks предыдущей и
новой загрузки, результат. `OTHER_DATA_PASS` означает, что после явного
восстановления прошло сравнение остального содержимого и проверка запрета
запуска Alpha или пустого DataHome.

```text
NTFS	Profile	reboot	before-source-fence	639315149085000000	639315149835000000	PASS
NTFS	Profile	reboot	after-source-fence	639315149835000000	639315150325000000	PASS
NTFS	Profile	reboot	staging	639315150325000000	639315150815000000	PASS
NTFS	Profile	reboot	before-target-publish	639315150815000000	639315151275000000	PASS
NTFS	Profile	reboot	after-target-publish	639315151275000000	639315151775000000	PASS
NTFS	Profile	reboot	activation	639315151775000000	639315152315000000	PASS
NTFS	Profile	reboot	after-activation	639315152315000000	639315152885000000	PASS
NTFS	Profile	reboot	confirmed-write	639315152885000000	639315153535000000	PASS
NTFS	Profile	reboot	sqlite-rollback	639315153535000000	639315154185000000	PASS
NTFS	Profile	reboot	sqlite-wal	639315154185000000	639315154835000000	PASS
NTFS	Profile	reboot	recovery	639315154835000000	639315155525000000	PASS
NTFS	Profile	hard-power-off	before-source-fence	639315155525000000	639315156165000000	PASS
NTFS	Profile	hard-power-off	after-source-fence	639315159505000000	639315160895000000	PASS
NTFS	Profile	hard-power-off	staging	639315160895000000	639315161355000000	PASS
NTFS	Profile	hard-power-off	before-target-publish	639315161355000000	639315161785000000	PASS
NTFS	Profile	hard-power-off	after-target-publish	639315161785000000	639315162215000000	PASS
NTFS	Profile	hard-power-off	activation	639315162215000000	639315162705000000	PASS
NTFS	Profile	hard-power-off	after-activation	639315162705000000	639315163225000000	PASS
NTFS	Profile	hard-power-off	confirmed-write	639315163225000000	639315163815000000	FAIL_AFTER_RECOVERY	OTHER_DATA_PASS
NTFS	Profile	hard-power-off	sqlite-rollback	639315163815000000	639315164635000000	PASS
NTFS	Profile	hard-power-off	sqlite-wal	639315164635000000	639315165275000000	PASS
NTFS	Profile	hard-power-off	recovery	639315165275000000	639315165925000000	PASS
NTFS	Portable	reboot	before-source-fence	639315149085000000	639315149845000000	PASS
NTFS	Portable	reboot	after-source-fence	639315149845000000	639315150295000000	PASS
NTFS	Portable	reboot	staging	639315150295000000	639315150755000000	PASS
NTFS	Portable	reboot	before-target-publish	639315150755000000	639315151265000000	PASS
NTFS	Portable	reboot	after-target-publish	639315151265000000	639315151765000000	PASS
NTFS	Portable	reboot	activation	639315151765000000	639315152315000000	PASS
NTFS	Portable	reboot	after-activation	639315152315000000	639315152875000000	PASS
NTFS	Portable	reboot	confirmed-write	639315152875000000	639315153525000000	PASS
NTFS	Portable	reboot	sqlite-rollback	639315153525000000	639315154145000000	PASS
NTFS	Portable	reboot	sqlite-wal	639315154145000000	639315154825000000	PASS
NTFS	Portable	reboot	recovery	639315154825000000	639315155485000000	PASS
NTFS	Portable	hard-power-off	before-source-fence	639315155485000000	639315156145000000	PASS
NTFS	Portable	hard-power-off	after-source-fence	639315159495000000	639315160895000000	PASS
NTFS	Portable	hard-power-off	staging	639315163325000000	639315163905000000	PASS
NTFS	Portable	hard-power-off	before-target-publish	639315163905000000	639315164345000000	PASS
NTFS	Portable	hard-power-off	after-target-publish	639315164345000000	639315164805000000	PASS
NTFS	Portable	hard-power-off	activation	639315164805000000	639315165325000000	PASS
NTFS	Portable	hard-power-off	after-activation	639315165325000000	639315165865000000	PASS
NTFS	Portable	hard-power-off	confirmed-write	639315165865000000	639315166475000000	FAIL_AFTER_RECOVERY	OTHER_DATA_PASS
NTFS	Portable	hard-power-off	sqlite-rollback	639315166475000000	639315167255000000	PASS
NTFS	Portable	hard-power-off	sqlite-wal	639315167255000000	639315167865000000	PASS
NTFS	Portable	hard-power-off	recovery	639315167865000000	639315168485000000	PASS
```

Независимые повторы `confirmed-write` на отдельных ВМ до изменения
политики загрузчика.

```text
NTFS	Profile	hard-power-off	confirmed-write	639315148675000000	639315149085000000	FAIL_AFTER_RECOVERY	OTHER_DATA_PASS
NTFS	Portable	hard-power-off	confirmed-write	639315148675000000	639315149085000000	FAIL_AFTER_RECOVERY	OTHER_DATA_PASS
```

## Минимальный стенд SQLite и кандидат PERSIST

На той же ВМ NTFS/KVM с Python 3.12.10 и SQLite 3.49.1 выполнен
`scripts/sqlite-power-qualification.py` без импорта Laterna.
Таблица содержала baseline, затем UPDATE и commit. Сигнал на хост выдавался
сразу после commit, соединение оставалось открытым. QMP stop/quit
выполнялись без задержки ожидания записи. После включения SQLite сама
открывала файл и выполняла необходимый recovery.

| Режим | Подтверждённая запись после hard power-off |
| --- | --- |
| DELETE + EXTRA | 0/3, восстановлено baseline |
| PERSIST + EXTRA | 3/3 |
| WAL + FULL | 3/3 |

PERSIST выбран как кандидат с сохранением rollback-формата. Сравнение
использовало новые fixture для каждого выключения. Исправление Windows
runtime и совместимость холодного журнала с preflight требуют отдельной
матрицы Laterna на новом SHA. Предыдущие таблицы относятся к указанным
в них SHA и остаются историческим доказательством исходного отказа.

```text
DELETE EXTRA 1 639315187045000000 639315188115000000 1 PB08C_WINDOWS_STANDARD_USER
{"actual": "baseline", "expected": "confirmed", "sqlite": "3.49.1"}
DELETE EXTRA 2 639315188115000000 639315188275000000 1 PB08C_WINDOWS_STANDARD_USER
{"actual": "baseline", "expected": "confirmed", "sqlite": "3.49.1"}
DELETE EXTRA 3 639315188275000000 639315188445000000 1 PB08C_WINDOWS_STANDARD_USER
{"actual": "baseline", "expected": "confirmed", "sqlite": "3.49.1"}
PERSIST EXTRA 1 639315188445000000 639315188605000000 0 PB08C_WINDOWS_STANDARD_USER
{"actual": "confirmed", "expected": "confirmed", "sqlite": "3.49.1"}
PERSIST EXTRA 2 639315188605000000 639315188775000000 0 PB08C_WINDOWS_STANDARD_USER
{"actual": "confirmed", "expected": "confirmed", "sqlite": "3.49.1"}
PERSIST EXTRA 3 639315188775000000 639315188935000000 0 PB08C_WINDOWS_STANDARD_USER
{"actual": "confirmed", "expected": "confirmed", "sqlite": "3.49.1"}
WAL FULL 1 639315188935000000 639315189105000000 0 PB08C_WINDOWS_STANDARD_USER
{"actual": "confirmed", "expected": "confirmed", "sqlite": "3.49.1"}
WAL FULL 2 639315189105000000 639315189265000000 0 PB08C_WINDOWS_STANDARD_USER
{"actual": "confirmed", "expected": "confirmed", "sqlite": "3.49.1"}
WAL FULL 3 639315189265000000 639315189435000000 0 PB08C_WINDOWS_STANDARD_USER
{"actual": "confirmed", "expected": "confirmed", "sqlite": "3.49.1"}
```

## Квалификация кандидата PERSIST

Пакет и harness — `91e5c50c86f2b399f74358a0ff337276ccdacc77`.
Python 3.12.10, SQLite 3.49.1, те же фиксированные SATA NTFS/KVM-гости
Profile и Portable, обычная учётная запись, BCD IgnoreAllFailures.
SHA-256 ZIP
`9e4df05dd47f83ed2cae539dd76220796a1cc812632d969f4fa3ca1067b32478`
сверен с манифестом и после передачи на каждый гость.

| Режим | Reboot | Hard power-off | Дополнительные hard power-off confirmed-write |
| --- | ---: | ---: | ---: |
| Profile | 11/11 | 11/11 | 2/2 |
| Portable | 11/11 | 11/11 | 2/2 |

Сигнал выдавался сразу после успешного SessionLocal.commit() в работающем
lifespan. QMP stop/quit выполнялись после сигнала без добавленной задержки.
На каждом профиле сохранность commit подтверждена четырежды — один reboot
и три независимых hard power-off на новых fixture. Остальные точки
проверяли явный recovery rollback/WAL, незавершённую транзакцию,
UUID, сцены, листы, медиа, ключ ГМ и запрет запуска Alpha или пустого стола.
Перед матрицей SCP сверял SHA-256 обоих входных файлов в госте.

[Full CI кандидата](https://github.com/LunierVeil/Laterna-VTT/actions/runs/46166717124)
прошёл с publish=false, включая CI required, семь групп Chromium, полный
Windows smoke и Profile/Portable под обычным пользователем.

Linux ext4/Btrfs/XFS повторены на
`ce10c0102d6f4b801d01d341e602c678946f67c0`.
Production-код совпадает с указанным Windows-кандидатом.
На каждой ФС прошли 11 reboot и 11 hard power-off.
Полный локальный backend с четырьмя worker — 1123 passed, 2 skipped.

### Совместимость и найденные регрессии

PERSIST сохраняет существующий rollback-формат базы. Backup API создаёт
самостоятельный snapshot в DELETE. Миграции начальной ревизии продолжают
использовать DELETE на принадлежащей операции закрытой SQLite.
Recovery сохраняет комплект, проверяет replay на копии и штатно завершает
обслуживание в DELETE перед повторным допуском.
Preflight под прежними storage locks принимает холодный rollback journal
с проверкой identity, единственной жёсткой ссылкой и пустым либо полностью
нулевым 28-байтным заголовком. Другие заголовки, WAL и SHM требуют HOLD.

На минимальном стенде одновременные writer PERSIST и DELETE дали I/O error.
Два writer PERSIST прошли совместную запись. Прямой writer дымового теста
использует PERSIST/EXTRA на Windows и явно закрывает соединение.
Обычные соединения backend настраиваются единым connect hook.

Первый Full CI кандидата обнаружил утечку ключа из теста runtime lease.
Изолированный Red подтвердил создание общего ключа worker без SQLite.
Тест теперь подменяет путь ключа и восстанавливает globals roles, а также
проверяет отсутствие изменения общего ключа. Критерий блокировки сохранён.
[Исходный отказ CI](https://github.com/LunierVeil/Laterna-VTT/actions/runs/46164370370).
Повтор только неуспешных jobs был отклонён строгим gate из-за разных попыток.
Успешный итоговый Full CI собран одним полным запуском.

### Журнал Windows PERSIST

```text
NTFS	Profile	reboot	before-source-fence	639315189435000000	639315370795000000	PASS
NTFS	Profile	reboot	after-source-fence	639315370795000000	639315371305000000	PASS
NTFS	Profile	reboot	staging	639315371305000000	639315371835000000	PASS
NTFS	Profile	reboot	before-target-publish	639315371835000000	639315372365000000	PASS
NTFS	Profile	reboot	after-target-publish	639315372365000000	639315372885000000	PASS
NTFS	Profile	reboot	activation	639315372885000000	639315373615000000	PASS
NTFS	Profile	reboot	after-activation	639315373615000000	639315374245000000	PASS
NTFS	Profile	reboot	confirmed-write	639315374245000000	639315374955000000	PASS
NTFS	Profile	reboot	sqlite-rollback	639315374955000000	639315375655000000	PASS
NTFS	Profile	reboot	sqlite-wal	639315375655000000	639315376375000000	PASS
NTFS	Profile	reboot	recovery	639315376375000000	639315377125000000	PASS
NTFS	Profile	hard-power-off	before-source-fence	639315377125000000	639315377805000000	PASS
NTFS	Profile	hard-power-off	after-source-fence	639315377805000000	639315378305000000	PASS
NTFS	Profile	hard-power-off	staging	639315378305000000	639315378805000000	PASS
NTFS	Profile	hard-power-off	before-target-publish	639315378805000000	639315379305000000	PASS
NTFS	Profile	hard-power-off	after-target-publish	639315379305000000	639315379795000000	PASS
NTFS	Profile	hard-power-off	activation	639315379795000000	639315380355000000	PASS
NTFS	Profile	hard-power-off	after-activation	639315380355000000	639315380925000000	PASS
NTFS	Profile	hard-power-off	confirmed-write	639315380925000000	639315381605000000	PASS
NTFS	Profile	hard-power-off	sqlite-rollback	639315381605000000	639315382275000000	PASS
NTFS	Profile	hard-power-off	sqlite-wal	639315382275000000	639315382975000000	PASS
NTFS	Profile	hard-power-off	recovery	639315382975000000	639315383665000000	PASS
NTFS	Profile	hard-power-off	confirmed-write	639315383665000000	639315384395000000	PASS
NTFS	Profile	hard-power-off	confirmed-write	639315384395000000	639315385135000000	PASS
NTFS	Portable	reboot	before-source-fence	639315185185000000	639315370785000000	PASS
NTFS	Portable	reboot	after-source-fence	639315370785000000	639315371295000000	PASS
NTFS	Portable	reboot	staging	639315371295000000	639315371825000000	PASS
NTFS	Portable	reboot	before-target-publish	639315371825000000	639315372355000000	PASS
NTFS	Portable	reboot	after-target-publish	639315372355000000	639315372865000000	PASS
NTFS	Portable	reboot	activation	639315372865000000	639315373475000000	PASS
NTFS	Portable	reboot	after-activation	639315373475000000	639315374095000000	PASS
NTFS	Portable	reboot	confirmed-write	639315374095000000	639315374795000000	PASS
NTFS	Portable	reboot	sqlite-rollback	639315374795000000	639315375505000000	PASS
NTFS	Portable	reboot	sqlite-wal	639315375505000000	639315376215000000	PASS
NTFS	Portable	reboot	recovery	639315376215000000	639315376965000000	PASS
NTFS	Portable	hard-power-off	before-source-fence	639315376965000000	639315377665000000	PASS
NTFS	Portable	hard-power-off	after-source-fence	639315377665000000	639315378165000000	PASS
NTFS	Portable	hard-power-off	staging	639315378165000000	639315378655000000	PASS
NTFS	Portable	hard-power-off	before-target-publish	639315378655000000	639315379165000000	PASS
NTFS	Portable	hard-power-off	after-target-publish	639315379165000000	639315379645000000	PASS
NTFS	Portable	hard-power-off	activation	639315379645000000	639315380265000000	PASS
NTFS	Portable	hard-power-off	after-activation	639315380265000000	639315380965000000	PASS
NTFS	Portable	hard-power-off	confirmed-write	639315380965000000	639315381705000000	PASS
NTFS	Portable	hard-power-off	sqlite-rollback	639315381705000000	639315382375000000	PASS
NTFS	Portable	hard-power-off	sqlite-wal	639315382375000000	639315383065000000	PASS
NTFS	Portable	hard-power-off	recovery	639315383065000000	639315383755000000	PASS
NTFS	Portable	hard-power-off	confirmed-write	639315383755000000	639315384485000000	PASS
NTFS	Portable	hard-power-off	confirmed-write	639315384485000000	639315385275000000	PASS
```

### Журнал Linux кандидата

```text
xfs	reboot	before-source-fence	27e67ceb-e7e9-4654-ace3-7cf18a09dd51	8f44e10d-c9cc-47b0-9eeb-cadeaf2310e7	PASS
ext4	reboot	before-source-fence	e6137845-bb93-4963-bf73-24a360b7cb5f	4e074ab5-952d-4d13-a4f3-5db8ef32d55e	PASS
btrfs	reboot	before-source-fence	7707c901-ff76-433a-8e8d-44ea06aad536	2b25ba06-3534-4b0b-be42-b363a3b3b2b5	PASS
xfs	reboot	after-source-fence	8f44e10d-c9cc-47b0-9eeb-cadeaf2310e7	4d8e4bff-30e8-4ee4-9e59-fd810c7f81a8	PASS
ext4	reboot	after-source-fence	4e074ab5-952d-4d13-a4f3-5db8ef32d55e	c46d0954-adab-4695-9961-5205f85c2b59	PASS
btrfs	reboot	after-source-fence	2b25ba06-3534-4b0b-be42-b363a3b3b2b5	77c0f3b4-5a97-449a-b606-a9a82f8a4ce7	PASS
xfs	reboot	staging	4d8e4bff-30e8-4ee4-9e59-fd810c7f81a8	04a72465-c917-4bae-bbfd-c53163631fff	PASS
ext4	reboot	staging	c46d0954-adab-4695-9961-5205f85c2b59	0f447cf4-8f13-45d9-967c-c9c81e3318b1	PASS
btrfs	reboot	staging	77c0f3b4-5a97-449a-b606-a9a82f8a4ce7	feda0962-4836-408d-b10d-daca6ff66243	PASS
xfs	reboot	before-target-publish	04a72465-c917-4bae-bbfd-c53163631fff	603c37a4-51aa-4686-ac2e-4e999fafba63	PASS
ext4	reboot	before-target-publish	0f447cf4-8f13-45d9-967c-c9c81e3318b1	bb5bec91-c160-46b2-ae8c-aea721cf291f	PASS
btrfs	reboot	before-target-publish	feda0962-4836-408d-b10d-daca6ff66243	eed226e6-e524-42a0-8645-6eccc08d44bd	PASS
xfs	reboot	after-target-publish	603c37a4-51aa-4686-ac2e-4e999fafba63	dd7562a1-6e99-43d6-b20e-eb066b68fbfd	PASS
ext4	reboot	after-target-publish	bb5bec91-c160-46b2-ae8c-aea721cf291f	1a6775e8-23ee-41f9-a85d-b6168c085045	PASS
btrfs	reboot	after-target-publish	eed226e6-e524-42a0-8645-6eccc08d44bd	3ee16bcf-7db6-48e4-8cfe-8f07f0c94eb2	PASS
xfs	reboot	activation	dd7562a1-6e99-43d6-b20e-eb066b68fbfd	555327d8-d2a7-4f8c-848a-34fe43a22899	PASS
ext4	reboot	activation	1a6775e8-23ee-41f9-a85d-b6168c085045	e8a5d336-4c1a-42f8-9e04-b05ea20d0fe6	PASS
btrfs	reboot	activation	3ee16bcf-7db6-48e4-8cfe-8f07f0c94eb2	06f842c7-e873-4939-865d-62d7878001e9	PASS
xfs	reboot	after-activation	555327d8-d2a7-4f8c-848a-34fe43a22899	74127ae1-9135-4a77-872b-c08543b2ed3c	PASS
ext4	reboot	after-activation	e8a5d336-4c1a-42f8-9e04-b05ea20d0fe6	d5069831-8202-4f86-a3e6-75870e312fa0	PASS
btrfs	reboot	after-activation	06f842c7-e873-4939-865d-62d7878001e9	bea7de4d-3757-44c7-9277-8303dad1e487	PASS
xfs	reboot	confirmed-write	74127ae1-9135-4a77-872b-c08543b2ed3c	8b01c923-69ca-4a00-a259-897ddc82ba73	PASS
ext4	reboot	confirmed-write	d5069831-8202-4f86-a3e6-75870e312fa0	17926324-5422-4aa0-9f57-e3dc16f2032b	PASS
btrfs	reboot	confirmed-write	bea7de4d-3757-44c7-9277-8303dad1e487	380fc196-c089-43d3-9099-4dc282b1aedc	PASS
xfs	reboot	sqlite-rollback	8b01c923-69ca-4a00-a259-897ddc82ba73	7f63084e-ee13-424d-a70f-fb453dbe3b50	PASS
ext4	reboot	sqlite-rollback	17926324-5422-4aa0-9f57-e3dc16f2032b	57606bb7-b77d-480d-84fb-f9a8701abcaf	PASS
btrfs	reboot	sqlite-rollback	380fc196-c089-43d3-9099-4dc282b1aedc	22a2a5e0-f182-4dc6-94a5-9cb9b1369f2c	PASS
xfs	reboot	sqlite-wal	7f63084e-ee13-424d-a70f-fb453dbe3b50	460337fb-268d-4fdd-814e-46a38b23a26b	PASS
ext4	reboot	sqlite-wal	57606bb7-b77d-480d-84fb-f9a8701abcaf	a1f574b5-f6f9-45ea-b09e-02cfbbd1c97d	PASS
btrfs	reboot	sqlite-wal	22a2a5e0-f182-4dc6-94a5-9cb9b1369f2c	30fe5164-0a05-44ed-b6c6-7e6707844fc9	PASS
xfs	reboot	recovery	460337fb-268d-4fdd-814e-46a38b23a26b	22429e28-0001-42dc-93b2-b89fea3a05ee	PASS
ext4	reboot	recovery	a1f574b5-f6f9-45ea-b09e-02cfbbd1c97d	98ecd805-3ece-4d39-8302-0eb911d131f4	PASS
btrfs	reboot	recovery	30fe5164-0a05-44ed-b6c6-7e6707844fc9	40d961b2-7f3f-446d-bfee-20cb7b545371	PASS
xfs	hard-power-off	before-source-fence	22429e28-0001-42dc-93b2-b89fea3a05ee	8362d366-0253-464c-a255-30ec16aaeb02	PASS
ext4	hard-power-off	before-source-fence	98ecd805-3ece-4d39-8302-0eb911d131f4	df0ce5d0-9703-4588-bd38-8389a675c614	PASS
btrfs	hard-power-off	before-source-fence	40d961b2-7f3f-446d-bfee-20cb7b545371	f9a027c2-073f-4bff-bfb8-2728230ba7f8	PASS
xfs	hard-power-off	after-source-fence	8362d366-0253-464c-a255-30ec16aaeb02	4bed4254-ea20-46ea-920b-bb8e63c92a7f	PASS
ext4	hard-power-off	after-source-fence	df0ce5d0-9703-4588-bd38-8389a675c614	aebf2eec-a432-4ba3-a32c-5432f52b5291	PASS
btrfs	hard-power-off	after-source-fence	f9a027c2-073f-4bff-bfb8-2728230ba7f8	11f1519d-46d1-4df7-8f7f-abf20941e1c3	PASS
xfs	hard-power-off	staging	4bed4254-ea20-46ea-920b-bb8e63c92a7f	0108df1b-cb44-467e-a5ec-3da8ff6d8364	PASS
ext4	hard-power-off	staging	aebf2eec-a432-4ba3-a32c-5432f52b5291	d899d014-8981-4351-9c20-4fc4bc5ce11b	PASS
btrfs	hard-power-off	staging	11f1519d-46d1-4df7-8f7f-abf20941e1c3	241a675b-dbde-41d6-b100-caa3120251ec	PASS
ext4	hard-power-off	before-target-publish	d899d014-8981-4351-9c20-4fc4bc5ce11b	5faef979-5eec-47d4-8b17-58b5429128be	PASS
xfs	hard-power-off	before-target-publish	0108df1b-cb44-467e-a5ec-3da8ff6d8364	77263a63-0df2-48d0-a53a-17c001decfa6	PASS
btrfs	hard-power-off	before-target-publish	241a675b-dbde-41d6-b100-caa3120251ec	832d016c-29f4-4ee0-8325-c5504b21b449	PASS
ext4	hard-power-off	after-target-publish	5faef979-5eec-47d4-8b17-58b5429128be	397a9221-af35-4d87-943c-cb95c040dc67	PASS
xfs	hard-power-off	after-target-publish	77263a63-0df2-48d0-a53a-17c001decfa6	33106c19-91dd-4f46-a591-5c2e74a29b9b	PASS
btrfs	hard-power-off	after-target-publish	832d016c-29f4-4ee0-8325-c5504b21b449	fb845996-1330-46a1-8fec-4f742a39b4f4	PASS
ext4	hard-power-off	activation	397a9221-af35-4d87-943c-cb95c040dc67	0f08c059-4cb6-42a6-b964-5514a849f957	PASS
xfs	hard-power-off	activation	33106c19-91dd-4f46-a591-5c2e74a29b9b	fb33d8fc-37e3-4a9e-be7b-604bcb7a1152	PASS
btrfs	hard-power-off	activation	fb845996-1330-46a1-8fec-4f742a39b4f4	ee4ed687-6be2-4a95-934e-7a83c5aae4c9	PASS
ext4	hard-power-off	after-activation	0f08c059-4cb6-42a6-b964-5514a849f957	86459fa3-7d22-4d63-927c-38c01907b8aa	PASS
btrfs	hard-power-off	after-activation	ee4ed687-6be2-4a95-934e-7a83c5aae4c9	05f30d3d-bb03-4c8b-9a9d-067e97ac6a86	PASS
xfs	hard-power-off	after-activation	fb33d8fc-37e3-4a9e-be7b-604bcb7a1152	3b9ba052-a0f6-4f56-9c2f-9aaf9c95137e	PASS
btrfs	hard-power-off	confirmed-write	05f30d3d-bb03-4c8b-9a9d-067e97ac6a86	5e748f43-b4b1-492d-b1c4-34832f26cef8	PASS
ext4	hard-power-off	confirmed-write	86459fa3-7d22-4d63-927c-38c01907b8aa	c6462e45-ba64-44ca-a3f5-75c1d337ee6e	PASS
xfs	hard-power-off	confirmed-write	3b9ba052-a0f6-4f56-9c2f-9aaf9c95137e	b861cdd0-3b87-4795-ad96-29ee3367b738	PASS
ext4	hard-power-off	sqlite-rollback	c6462e45-ba64-44ca-a3f5-75c1d337ee6e	51d95599-6244-4ee4-a852-beb86a7bb355	PASS
xfs	hard-power-off	sqlite-rollback	b861cdd0-3b87-4795-ad96-29ee3367b738	5983af5d-ba0e-48cf-8a18-99bd3a0c6559	PASS
btrfs	hard-power-off	sqlite-rollback	5e748f43-b4b1-492d-b1c4-34832f26cef8	44a3a5eb-47e1-4854-b108-94d66ff38e77	PASS
xfs	hard-power-off	sqlite-wal	5983af5d-ba0e-48cf-8a18-99bd3a0c6559	5410c703-b641-4f11-9a57-7857dd65a8a5	PASS
ext4	hard-power-off	sqlite-wal	51d95599-6244-4ee4-a852-beb86a7bb355	7cc48048-8838-4956-abc9-26efa33a721c	PASS
btrfs	hard-power-off	sqlite-wal	44a3a5eb-47e1-4854-b108-94d66ff38e77	8594ec69-a13e-48af-992b-964d9e4cf211	PASS
xfs	hard-power-off	recovery	5410c703-b641-4f11-9a57-7857dd65a8a5	9c5e6444-83df-4b46-9251-c9ee7d7c3ebd	PASS
btrfs	hard-power-off	recovery	8594ec69-a13e-48af-992b-964d9e4cf211	daca7e24-6873-47cd-833b-37c6f02e9fb1	PASS
ext4	hard-power-off	recovery	7cc48048-8838-4956-abc9-26efa33a721c	b234add1-bec4-4003-ad44-d3ee12a174dc	PASS
```


## Снятие статического Windows gate

Реализация PERSIST + EXTRA и платформенная квалификация HEAD
`949aabc25f5494f90b9e452c78ec8f48e1499c41` получили APPROVED.
[Независимое review](https://github.com/LunierVeil/Laterna-VTT/pull/100#pullrequestreview-6100217679).
По разрешению владельца статический gate включён отдельным коммитом.
Квалификационный harness проверяет открытый gate исходного ZIP.
Отрицательная проверка закрытого gate сохранена в отдельном дочернем
процессе Windows smoke. Следующий этап — проверка gate-only diff нового HEAD.
