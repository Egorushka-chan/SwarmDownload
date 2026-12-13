# Приёмка комнаты, диапазонов и WebRTC

## Выпуск v1 в Compose

Поднять отдельный локальный Compose из чистого клона по [README](../../README.md#запуск-в-docker-compose). Использовать тестовый ключ и локальный HTTPS-сертификат. Запустить на Windows с установленными Python, `playwright`, `psutil` и Edge. Скрипт открывает три новых профиля и использует системный диалог сохранения, поэтому нужен интерактивный рабочий стол. Тестовые профили допускают сертификат стенда. Для проверки разных томов передать существующий каталог другого диска через `--profiles-dir`. Системные параметры доверия не меняются.

```powershell
python experiments/room/run_release_windows.py --compose-dir <путь-к-чистому-клону> `
  --project swarmdownload --browser "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe" `
  --evidence experiments/room/.local/release-v1.json
```

Для прогона нужен свежий контейнер `web`. Свидетельство содержит диагностические ID, хеши, границы диапазонов и счётчики совпадений. Временные архивы, профили, полный вывод контейнеров и контрольные строки остаются локальными.

## Этап 3. Два браузера

Скрипт `run_windows.py` запускает собранное веб-приложение на localhost. Он открывает два независимых настольных профиля, создаёт комнату через интерфейс, открывает приглашение, проверяет список участников и выбирает выходные файлы в системных диалогах. Источник выдаёт один и тот же детерминированный файл объёмом 12 582 912 байт по двум отдельным ссылкам. В свидетельства попадают только роль браузера, статус и границы диапазона, типы выбранных ICE-кандидатов и хеши.

## Воспроизведение

Собрать сервер и клиент, установить в окружение Python пакеты `playwright` и `psutil`. Скрипт использует уже установленные настольные браузеры. Для системных диалогов нужен активный сеанс Windows.

```powershell
dotnet build SwarmDownload.slnx
npm --prefix src/client ci
npm --prefix src/client run build
python -m pip install playwright psutil
```

Запустить отдельные PostgreSQL и Coturn. Для локального прогона с политикой `relay` оба браузера подключаются к Coturn через опубликованный TCP-порт, а пакеты между двумя выделенными relay-адресами проходят внутри контейнера. Выполнить из корня проекта.

```powershell
$stageDir = 'experiments/room/.local'
New-Item -ItemType Directory -Force $stageDir | Out-Null
$stageKeys = @{
  postgres = [Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(24))
  turn = [Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(24))
  owner = [Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(24))
}
$stageKeys | ConvertTo-Json | Set-Content "$stageDir/settings.json"
docker run -d --rm --name swarm-stage3-pg -p 127.0.0.1:55432:5432 `
  -e POSTGRES_DB=swarmdownload -e POSTGRES_USER=swarmdownload `
  -e "POSTGRES_PASSWORD=$($stageKeys.postgres)" postgres:17-alpine
docker run -d --rm --name swarm-stage3-turn --entrypoint turnserver `
  -p 127.0.0.1:53478:3478/tcp coturn/coturn:4.19.1 --no-tls --no-cli `
  --no-multicast-peers --use-auth-secret "--static-auth-secret=$($stageKeys.turn)" `
  --realm=swarm-stage3 --listening-port=3478 --min-port=42100 --max-port=42109 --relay-threads=1

$stageBrowserArgs = @(
  '--settings', "$stageDir/settings.json",
  '--browser-a', 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',
  '--browser-b', 'C:/Program Files/Google/Chrome/Application/chrome.exe'
)
python experiments/room/run_windows.py direct @stageBrowserArgs --evidence "$stageDir/direct.json"
python experiments/room/run_windows.py relay @stageBrowserArgs --evidence "$stageDir/relay.json"
```

Скрипт независимо читает сохранённые файлы для сравнения SHA-256 и сверяет журнал HTTP-источника с фактическим диапазоном из записи DataChannel на стороне B. Для повторного прогона выбрать новые пути к файлам свидетельств. Остановить оба тестовых контейнера после завершения.

## Этап 4. Диапазоны, поздний вход и передача остатка

[Интерактивный прототип](ranges-prototype.html) показывает переходы сценария. Для проверки реализации `run_ranges_windows.py` использует собранный клиент, локальный PostgreSQL и три независимых профиля настольных браузеров. Запускать в активном сеансе Windows с доступом к системным диалогам. Для прямого обмена Coturn не требуется. Параметр `--settings` читает пароль PostgreSQL из локального JSON, созданного выше. Если локальный тестовый PostgreSQL использует `trust`, параметр можно опустить.

```powershell
$stage4Browsers = @(
  '--browser-a', 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',
  '--browser-b', 'C:/Program Files/Google/Chrome/Application/chrome.exe',
  '--browser-c', 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'
)
python experiments/room/run_ranges_windows.py @stage4Browsers --settings "$stageDir/settings.json" `
  --mib 288 --limits 1.8 2.4 2.1 --evidence "$stageDir/ranges-comparison-288.json"
python experiments/room/run_ranges_windows.py @stage4Browsers --settings "$stageDir/settings.json" `
  --mode handoff-comparison --evidence "$stageDir/ranges-handoff-comparison.json"
python experiments/room/run_ranges_windows.py @stage4Browsers --settings "$stageDir/settings.json" `
  --mode disconnect --mib 128 --limits 3 3.5 3.25 --evidence "$stageDir/ranges-disconnect.json"
python experiments/room/run_ranges_windows.py @stage4Browsers --settings "$stageDir/settings.json" `
  --mode wrong-reference --mib 12 --evidence "$stageDir/ranges-wrong-reference.json"
```

Одиночный и групповой прогоны используют один детерминированный ZIP. B и C открывают приглашение после начала первого диапазона A. Источник задаёт лимит на роль браузера и считает байты успешно записанных ответов. Браузеры независимо фиксируют фактические ответы HTTP 206 и Content-Range. Время заканчивается при появлении статуса «Файл сохранён» у последнего клиента после экспорта и проверки файла приложением. Отдельная сверка SHA-256 файлов на диске выполняется после этого замера. В свидетельствах повторные байты считаются как сумма выданных байтов минус объём объединения выданных диапазонов. Контрольные диапазоны учитываются отдельно. При передаче остатка в повтор могут попасть байты, которые источник успел записать в сокет до отмены чтения.

В `handoff-comparison` используется ZIP на 96 МиБ. Источник ограничивает многоблочные рабочие ответы A до 1 МиБ/с после проверки источника. Лимиты B и C — 12 МиБ/с. Контрольный прогон отключает передачу остатка через `RangePlanning__EnableHandoffs=false`. В `disconnect` скрипт закрывает B после начала собственного диапазона C, пока у B ещё идёт рабочий HTTP-запрос.

## Быстрый профиль повторных прогонов

Для регулярных проверок ускорение считают на файле 2 ГиБ с удвоенными лимитами 6,4 / 8 / 7,2 МиБ/с: одиночный прогон укладывается примерно в 5,5 минут, совместный — в 2,5 минуты, при том же соотношении ≥ 2,3×. Файл, размер блока и проверки целостности не меняются. Приёмочные прогоны с исходными лимитами 3,2 / 4 / 3,6 МиБ/с остаются эталоном для записи результатов.

```powershell
$fastBrowsers = @(
  '--browser-a', 'C:/Users/egorb/AppData/Local/Programs/Opera Neon/141.0.6089.60/opera.exe',
  '--browser-b', 'C:/Users/egorb/AppData/Local/Programs/Opera Neon/141.0.6089.60/opera.exe',
  '--browser-c', 'C:/Users/egorb/AppData/Local/Programs/Opera Neon/141.0.6089.60/opera.exe'
)
python experiments/room/run_ranges_windows.py @fastBrowsers --settings "$stageDir/settings.json" `
  --mib 2048 --limits 6.4 8 7.2 --measure-resources --evidence "$stageDir/2gib-fast.json"
```
Для [сравнения версий клиента](../../docs/WEBRTC_PERFORMANCE.md) параметр `--webroot` выбирает каталог готовой сборки с `index.html`. По умолчанию используется `src/client/dist`. Параметр `--e1` добавляет к результатам каждого участника замеры `window.__e1` и к прогону `peerTailSeconds`. Счётчики читаются после сохранения всех копий, поскольку первый закончивший браузер продолжает раздачу. Для `wrong-reference` экспорта готовой копии нет.
