# Установка на Linux-сервер

Инструкция для запуска `RamblerPurchasesDigest` на Linux так, чтобы сбор почты выполнялся 1 раз в сутки в `23:00` по Москве, а отчет перезаписывался в `output/RECIEPTSTORE.md`.

## 1. Установить системные зависимости

Для Ubuntu/Debian:

```bash
sudo apt update
sudo apt install -y python3 python3-venv python3-pip tzdata
```

Проверка таймзоны:

```bash
timedatectl list-timezones | rg Europe/Moscow
```

## 2. Развернуть проект

Пример директории:

```bash
cd /opt
sudo mkdir -p rambler-digest
sudo chown -R "$USER:$USER" rambler-digest
cd rambler-digest
```

Скопируйте сюда файлы проекта (`main.py`, `requirements.txt`, `.env.example` и т.д.).

Создайте виртуальное окружение и установите пакеты:

```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

## 3. Настроить `.env`

Создайте файл `.env` рядом с `main.py`:

```env
RAMBLER_EMAIL=your_mail@rambler.ru
RAMBLER_PASSWORD='your_password'
RAMBLER_IMAP_HOST=imap.rambler.ru
RAMBLER_IMAP_PORT=993
RAMBLER_FOLDER=Покупки

APP_TIMEZONE=Europe/Moscow
SCHEDULE_HOUR=23
SCHEDULE_MINUTE=0

OUTPUT_DIR=output
```

Примечания:

- Если в пароле есть символ `$`, указывайте пароль в одинарных кавычках.
- Если включена 2FA, используйте специальный пароль приложения для почтового клиента.

## 4. Проверить запуск вручную

```bash
cd /opt/rambler-digest
source venv/bin/activate
python main.py --once
```

После успешного запуска должен появиться файл:

- `output/RECIEPTSTORE.md`

## 5. Настроить автозапуск через systemd

Создайте unit-файл:

```bash
sudo nano /etc/systemd/system/rambler-digest.service
```

Содержимое:

```ini
[Unit]
Description=Rambler Purchases Digest
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=YOUR_LINUX_USER
WorkingDirectory=/opt/rambler-digest
ExecStart=/opt/rambler-digest/venv/bin/python /opt/rambler-digest/main.py
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```

Замените `YOUR_LINUX_USER` на вашего пользователя Linux.

Применение:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now rambler-digest.service
sudo systemctl status rambler-digest.service
```

Просмотр логов:

```bash
journalctl -u rambler-digest.service -f
```

## 6. Как работает расписание

- Сервис держит процесс запущенным постоянно.
- Планировщик в `main.py` запускает задачу ежедневно в `23:00` по `Europe/Moscow`.
- Отчет всегда перезаписывается в один файл: `output/RECIEPTSTORE.md`.

## 7. После правок в `.env` на сервере

Переменные из `.env` читаются при **старте** процесса. Чтобы применить новые логин, пароль, `SCHEDULE_HOUR` и т.д., перезапустите unit:

```bash
sudo systemctl restart rambler-digest.service
sudo systemctl status rambler-digest.service
```

Убедиться, что сервис поднялся без ошибок, можно в логах:

```bash
journalctl -u rambler-digest.service -n 50 --no-pager
```

`daemon-reload` нужен только если вы **меняли** файл `rambler-digest.service` (unit systemd), а не сам `.env`.
