# Bible Study Helper на Raspberry Pi

Сервис MAX размещается в `/opt/bible-study-helper-max`. Для запуска нужны Python 3.11 или новее, uv, пакет `fonts-dejavu-core` и готовый `data/bible.sqlite`. Скопируйте туда `study`, `prompts`, `web`, `pyproject.toml`, `uv.lock` и корпус. Дайте сервису право чтения этих файлов и выполните `uv sync --frozen --no-dev` в каталоге проекта.

Поместите параметры из `.env.example` в `/etc/bible-study-max/worker.env` с владельцем root и правами 0600. Задайте токен существующего MAX-бота, те же параметры ИИ и Groq, что и в Telegram-версии, и путь к корневому сертификату Минцифры. `systemd` подставляет пути к корпусу и SQLite. При переносе рабочего состояния с Mac остановите обработчик на Mac и воспользуйтесь резервной копией SQLite, созданной через API backup или команду `.backup`. Сервис использует `/var/lib/bible-study-max/study.sqlite`.

Скопируйте `deploy/bible-study-max.service` в `/etc/systemd/system`, перечитайте конфигурацию systemd и включите сервис.

```sh
sudo systemctl daemon-reload
sudo systemctl enable --now bible-study-max
sudo journalctl -u bible-study-max -n 30 --no-pager
```

## HTTPS и приём событий

Задайте `MAX_HTTP_PORT=8787`. Сервер слушает `127.0.0.1:8787`, а `GET /ready` проверяет, что он запущен. Для постоянной работы опубликуйте `POST /webhooks/max` через действующий HTTPS-прокси на порту 443. Включите `MAX_WEBHOOK_SECRET`, используя случайную строку от 32 символов из букв, цифр, подчёркиваний и дефисов. Перезапустите сервис. Через [POST /subscriptions](https://dev.max.ru/docs-api/methods/POST/subscriptions/) передайте публичный URL обработчика, тот же секрет и события `bot_started`, `message_created`, `message_callback`.

Если прокси добавляет префикс перед `/webhooks/max`, убедитесь, что внутренний сервер получает путь `/webhooks/max`. Режим long polling доступен при отсутствии переменной `MAX_WEBHOOK_SECRET` и активных подписок у бота. Один токен использует один обработчик обновлений.

## Веб-панель

Опубликуйте веб-панель через HTTPS и укажите её внешний URL в `MAX_MINIAPP_URL`. Если панель размещается под префиксом, например `/study/`, прокси должен отдавать страницу по этому адресу и убирать префикс при проксировании к локальному серверу. Привяжите тот же URL в настройках бота на [платформе MAX для партнёров](https://business.max.ru/self/chat-bots). Откройте панель в MAX, чтобы проверить, что подписанные данные пользователя позволяют загрузить только его изучение.

Проверка после переключения включает `/start`, выбор отрывка, кнопку «Контекст», `/askvoice` и `/export` в личном чате.
