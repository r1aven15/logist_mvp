# Autopark Control — память для агента

Сначала прочитай `RESTORE_CONTEXT.md` — там кто пользователь, что за проект, где что лежит и как восстановить.

Коротко:
- Пользователь: Владимир Анисимов, Красноярск. Бизнес по оптимизации бизнесов, основное приложение — «Автопарк Контроль». Работает в транспортной компании, тестирует приложение на реальных рейсах; опыт в разных сферах. Бухгалтер тоже тестирует.
- Требования: ссылки стабильные; демо отдельно; в демо нет реальных данных; рабочая база не затрагивается.
- Не удалять бэкапы без прямой команды.
- Не публиковать `secrets/`, `.secrets/`, `data/`, `crm/.env`, `outreach/.env`.
- Рабочее приложение: `index.html`, `app.html` (Firebase). Демо: `demo*.html` — офлайн-сборка без Firebase SDK.
- ВКонтакте: `crm/vk_content_plan.md` (23 поста), `crm/vk_channel_queue.json`, `crm/vk_channel_publish.py`, `crm/vk_second_stream.py`, `crm/build_vk_queue.py`, `crm/vk_market_cards.md`, `crm/VK_CHANNEL.md`. Сообщество `club243705360` (ID 243705360); обложка и описание обновлены; 44 поста (2/день) с 28.11 по 19.12.2026; товарные посты с картинками 28.11–01.12. Токен — только в `.secrets/vk.env`/GitHub Secrets.
- Машины: ОСАГО, СТС и КАСКО в карточке; данные в `car.sts`/`car.kasko`, чипы документов и просмотр; тест Playwright на демо.
- Топливо: `fuelSensorMode` (`liters`/`percent`), `fuelManual` (ручной ввод вместо ГЛОНАСС); 750-я — бак 70 л, норма 15,6, режим `liters`; ГЛОНАСС отдаёт литры, приложение показывает литры без поправки; `GLONASS_FUEL_TANKS=505725:70`.
- Рейсы v47: бензин делится на `fuelRosneft` / `fuelPpr` / `fuelOwn`; `expense` = Роснефть + ППР, `fuelOwn` компенсируется водителю через `driverAmount`; `pprCard` хранит выбранную карту. Старые рейсы с одним `expense` читаются как Роснефть. PPR-карты и последние операции показываются в форме рейса по водителю.
- ППР: `sync_ppr.py` + `.github/workflows/ppr-sync.yml` каждые 30 минут пишут операции в `main_data.fuelLog` (`provider: ppr`, `source: card`) и состояние в `gazelle_app/ppr_state`; карты — в `drivers.pprCards`. В записях `glonassLiters` и `tripId` пока пустые; привязку к рейсу делает водитель в форме рейса.
- ГЛОНАСС workflow в `main`; секреты GitHub Actions добавлены 27.11.2026 (`GLONASS_LOGIN`, `GLONASS_PASSWORD`, `FIREBASE_CREDENTIALS`, VK); run `46001862659` успешен, автосинк каждые 5 минут.
- ГЛОНАСС: `sync_glonass.py` + `.github/workflows/glonass-sync.yml` каждые 5 минут; 6 ID; инструкция `crm/GLONASS_SYNC.md`; Render/UptimeRobot `/sync` для синка больше не нужны. Живой API проверен 26.11.2026: `getlastdata` принимает `vehiclesIds` (`vehicleIds` → 400), датчик `Топливо` отдаёт литры; для 750 пишется `fuelPercent`. Пароль ГЛОНАСС мог попасть в историю `инструкция.txt` — сменить.
- Еженедельный лёгкий пакет восстановления: `daily_restore_email.py`, воскресенье 23:30 по Красноярску на `vsend15@mail.ru`; полный ZIP — по команде `--full`. Заполнение контекста: `python3 crm/context_usage.py`.
- Незакрытое: бухгалтер просил проверить расчёт маршрута в последнем обновлении; ссылки `outreach-kit.zip` и старые `backup/...` в `download.html`; скиллы из другого чата.

- 27.11.2026: GitHub Actions secrets configured; GLONASS sync success (`46001862659`); auto sync every 5 min. VK secrets also set.

- 27.11.2026: 750-я — данные ГЛОНАСС без поправки; последний синк 34.05 л / 48.76%. Режим карточки — литры, сохраняется. Главное — регулярное обновление; при необходимости калибровать датчик на стороне ГЛОНАСС.

- 01.12.2026: **канонические якоря пробега**. Документ `gazelle_app/odometer_anchors` хранит `{base, telemetryOdometer, setAt, source}` по `car.id`; приложение применяет его поверх `cars[].odometerSync`. Ручная правка (`source: manual`) приоритетнее. Если `main_data.cars[].odometer` снова стал 325/555/1 — работает старый Render/старый клиент, его надо остановить; отображение защищено якорями.
- 01.12.2026: **модель пробега**. `cars[].odometer` — ручная база спидометра, `glonass_vehicles[].odometer` — накопленная телеметрия, `cars[].odometerSync` — якорь `{base, telemetryOdometer, setAt}`. `sync_glonass.py` обновляет в `main_data` только `fuelLevel`; никогда не писать телеметрию в `cars[].odometer`. Для старых данных: `crm/repair_odometer.py`. Версия v46.

- 03.12.2026: **переход на v2-коллекции (v55)**. Рабочие ссылки `app.html`, `index.html`, `start.html` теперь редиректят на `v2/` → `app-v2.html`. Данные читаются из `gazelle_app/main_v2` и подколлекций; legacy `gazelle_app/main_data` сохранён только для чтения (rev 2143). Старое приложение — `app-legacy.html`, не ссылается ниоткуда. Правила Firestore: запись в `main_data` и `main_data/drivers` запрещена, запись в `main_v2/**` и `main_data/backups/**` разрешена авторизованным. Откат: вернуть ruleset `firestore.rules.before-freeze` и открыть `app-legacy.html` (файл сохранён). Локальные бэкапы: `/workspace/backups/autopark-2026-12-03/` (main_data, drivers, backups, полный v2-экспорт, rules до/после). Не коммитить `secrets/`, `.secrets/`, `data/`, `backup/`.

- 05.12.2026: **v58 — ведомость как в Excel бухгалтера**. Вкладка «Ведомость» получила вид `Excel` (блоки водителей: фирма, маршрут, выручка, машина, пробег; дни сб–пт; итоги, топливо, штрафы, удержания, за свои, доплаты, З/П, примечание) и компактную «Сводку». Зарплата: `(выручка − топливо − карты) × ставка/100 − штрафы − удержания + топливо за свои + доплаты`; карты учитываются по водителю/машине. В рейс добавлено поле «Пробег, км» для строки «Пробег». Демо-скриншот `demo-assets/accounting-wide.png` 2200×1400, версия v58.
