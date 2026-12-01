# 🌙 Где бесплатно захостить бота Dazika (2026)

Бот работает через **long polling** — ему не нужен домен и webhook, достаточно,
чтобы процесс крутился 24/7. Но у него есть SQLite-база `bot_data.sqlite3`,
поэтому важна **постоянная файловая система**. Ниже — честное сравнение.

| Хостинг | Бесплатно | Плюсы | Минусы |
|---|---|---|---|
| **Bothost.ru** (Starter) | Да, навсегда: 1 бот, 1 vCPU, 256 MB, 0.5 GB SSD | Русский, специально под ботов, деплой из GitHub или загрузкой файлов, логи | На free-тарифе данные стираются при перезапуске (база обнулится) |
| **Render.com** (Free Web Service) | Да: 750 ч/мес, 512 MB | Простой деплой из GitHub, есть `render.yaml` | Засыпает через 15 мин без запросов, диск временный, может перезапускаться |
| **Oracle Cloud Always Free** | Да, навсегда (нужна карта для верификации) | Полноценная VM 24/7, постоянный диск, SQLite живёт вечно | Сложнее настроить, карта обязательна |
| **Koyeb** | Только пробный кредит | Быстрый деплой | Постоянного free-тарифа больше нет |
| **PythonAnywhere** | Free без фоновых задач | — | Polling-бот там нормально не живёт |

## 🥇 Что выбрать

- **Проще всего и по-русски** → Bothost, тариф **Starter (0 ₽)**.
- **Если нужен зарубежный хостинг** → Render Free + «пинговалка» (UptimeRobot),
  чтобы сервис не засыпал.
- **Хочешь, чтобы база и кейсы реально сохранялись** → Oracle Cloud Always Free
  (или Bothost Basic за 99 ₽/мес — там есть постоянный диск).

---

## Вариант 1. Bothost (рекомендую)

1. Зарегистрируйся на https://bothost.ru/register
2. Создай проект → тип **Telegram-бот**.
3. Загрузи файлы проекта:
   - `bot_tiktok_video.py`
   - `requirements.txt`
   - `Dockerfile` (Bothost сам соберёт контейнер)
4. В переменных окружения укажи:
   - `TELEGRAM_BOT_TOKEN` — токен из @BotFather
   - `OWNER_USERNAME=Yamolte`
   - `CHANNEL_ID=-1003877535418`
   - `CHANNEL_URL=https://t.me/worlika`
5. Запусти деплой. Логи — в панели.

> ⚠️ На бесплатном тарифе база стирается при каждом перезапуске.
> Если важны кейсы/рефералы — переходи на Basic (99 ₽) с постоянным диском.

---

## Вариант 2. Render (free)

1. Запушь проект в GitHub.
2. https://dashboard.render.com → **New → Web Service** → подключи репозиторий.
3. Render увидит `render.yaml`, либо укажи вручную:
   - Build: `pip install -r requirements.txt`
   - Start: `python bot_tiktok_video.py`
   - Plan: **Free**
4. В **Environment** добавь `TELEGRAM_BOT_TOKEN` (и остальные переменные из `.env.example`).
5. После деплоя открой `https://<имя>.onrender.com/health` — должно быть `Dazika bot is running ✅`.

Бот уже умеет поднимать мини веб-сервер, если задана переменная `PORT`
(Render задаёт её сам), поэтому health-check работает из коробки.

**Чтобы бот не засыпал:** создай бесплатный монитор на https://uptimerobot.com,
URL = `https://<имя>.onrender.com/health`, интервал 5–10 минут. Тогда 750 часов
в месяц хватает ровно на один сервис 24/7.

> ⚠️ Перезапуск/редеплой = потеря SQLite. Для сохранения данных подключи
> Render Postgres (бесплатно, но живёт 30 дней) или используй Oracle.

---

## Вариант 3. Oracle Cloud Always Free (максимально надёжно)

1. Регистрация на https://cloud.oracle.com/free (нужна карта, списаний нет).
2. Создай **VM.Standard.A1.Flex** (Ampere, Always Free) с Ubuntu 22.04.
3. Подключись по SSH и выполни:

```bash
sudo apt update && sudo apt install -y python3.13 python3.13-venv git
git clone <твой-репозиторий> dazika && cd dazika
python3.13 -m venv venv && source venv/bin/activate
pip install -r requirements.txt
export TELEGRAM_BOT_TOKEN="токен"
python bot_tiktok_video.py
```

4. Чтобы работало 24/7, сделай systemd-сервис:

```ini
# /etc/systemd/system/dazika.service
[Unit]
Description=Dazika Telegram Bot
After=network.target

[Service]
WorkingDirectory=/home/ubuntu/dazika
Environment=TELEGRAM_BOT_TOKEN=токен
ExecStart=/home/ubuntu/dazika/venv/bin/python bot_tiktok_video.py
Restart=always

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl enable --now dazika
sudo systemctl status dazika
```

Здесь база `bot_data.sqlite3` лежит на диске и никуда не пропадает —
это лучший бесплатный вариант «поставил и забыл».

---

## Локальный запуск (Windows)

```bat
start.bat
```

или вручную:

```powershell
py -3.13 -m pip install -r requirements.txt
$env:TELEGRAM_BOT_TOKEN="твой токен"
py -3.13 bot_tiktok_video.py
```

## ⚠️ Безопасность

Токен сейчас лежит прямо в коде — если файл куда-то утечёт, бота угонят.
На хостинге **всегда** передавай его через переменную `TELEGRAM_BOT_TOKEN`
(бот читает её первым). Если токен уже светился — перевыпусти его в @BotFather.
