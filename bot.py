#!/usr/bin/env python3
"""Ранковий звіт і "сторож" дому в Telegram. Лише стандартна бібліотека Python."""
import json, os, shutil, socket, subprocess, threading, time, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer

TOKEN = os.environ.get("BOT_TOKEN", "").strip()
CHAT_ID = os.environ.get("CHAT_ID", "").strip()
PHONE_IP = os.environ.get("PHONE_IP", "").strip()
REPORT_HOUR = int(os.environ.get("REPORT_HOUR", "10"))
AWAY_AFTER = int(os.environ.get("AWAY_MINUTES", "15")) * 60
DATA_FILE = os.environ.get("DATA_FILE", os.path.expanduser("~/morningbot.json"))

lock = threading.Lock()
state = {"reminders": [], "last_report": "", "home": None}


def load():
    try:
        with open(DATA_FILE, encoding="utf-8") as f:
            state.update(json.load(f))
    except (OSError, ValueError):
        pass


def save():
    with lock:
        with open(DATA_FILE + ".tmp", "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False)
        os.replace(DATA_FILE + ".tmp", DATA_FILE)


def warsaw_now(utc=None):
    """Час у Варшаві з урахуванням літнього часу (правило ЄС)."""
    utc = utc or datetime.now(timezone.utc)

    def last_sunday(month):
        d = datetime(utc.year, month, 31, 1, tzinfo=timezone.utc)
        return d - timedelta(days=(d.weekday() + 1) % 7)

    summer = last_sunday(3) <= utc < last_sunday(10)
    return utc + timedelta(hours=2 if summer else 1)


def get_json(url, data=None, timeout=20):
    body = urllib.parse.urlencode(data).encode() if data else None
    with urllib.request.urlopen(url, body, timeout=timeout) as r:
        return json.load(r)


def telegram(method, _wait=20, **data):
    return get_json(f"https://api.telegram.org/bot{TOKEN}/{method}", data, _wait)


def send(text, chat=None, keyboard=None):
    try:
        extra = {"reply_markup": json.dumps(keyboard)} if keyboard else {}
        telegram("sendMessage", chat_id=chat or CHAT_ID, text=text, **extra)
        return True
    except Exception as e:
        # без URL у журналі: у ньому є токен
        print("send failed:", type(e).__name__, flush=True)
        return False


SKY = {0: "ясно", 1: "переважно ясно", 2: "мінлива хмарність", 3: "хмарно",
       45: "туман", 48: "туман з памороззю", 51: "мряка", 53: "мряка", 55: "мряка",
       61: "невеликий дощ", 63: "дощ", 65: "сильний дощ", 66: "крижаний дощ",
       67: "крижаний дощ", 71: "невеликий сніг", 73: "сніг", 75: "сильний сніг",
       77: "сніжна крупа", 80: "злива", 81: "злива", 82: "сильна злива",
       85: "снігопад", 86: "сильний снігопад", 95: "гроза", 96: "гроза з градом",
       99: "гроза з градом"}


def weather():
    d = get_json("https://api.open-meteo.com/v1/forecast?latitude=52.23&longitude=21.01"
                 "&daily=weather_code,temperature_2m_max,temperature_2m_min,"
                 "precipitation_probability_max&timezone=Europe%2FWarsaw&forecast_days=1")["daily"]
    return (f"🌤 Варшава: {SKY.get(d['weather_code'][0], 'без опису')}, "
            f"{round(d['temperature_2m_min'][0])}…{round(d['temperature_2m_max'][0])} °C, "
            f"ймовірність опадів {d['precipitation_probability_max'][0]}%")


def rates():
    out = []
    for code in ("usd", "eur"):
        r = get_json(f"https://api.nbp.pl/api/exchangerates/rates/a/{code}/?format=json")["rates"][0]
        out.append(f"{code.upper()} {r['mid']:.4f} zł")
    return "💱 НБП: " + ", ".join(out)


def server_status():
    lines = []
    try:
        with open("/proc/meminfo") as f:
            mem = {l.split(":")[0]: int(l.split()[1]) for l in f}
        lines.append(f"пам'ять: вільно {mem['MemAvailable'] / 1048576:.1f} з {mem['MemTotal'] / 1048576:.1f} ГБ")
    except (OSError, KeyError, ValueError):
        pass
    try:
        d = shutil.disk_usage(os.path.expanduser("~"))
        lines.append(f"диск: вільно {d.free / 1e9:.0f} ГБ")
    except OSError:
        pass
    try:
        socket.create_connection(("127.0.0.1", 22000), timeout=3).close()
        lines.append("Syncthing: порт відповідає")
    except OSError:
        lines.append("⚠️ Syncthing: порт не відповідає")
    return "🖥 Сервер: " + "; ".join(lines)


def tasks():
    """Список справ. Старі нагадування (просто рядки) переводить у новий формат."""
    items = state["reminders"]
    for i, t in enumerate(items):
        if isinstance(t, str):
            items[i] = {"id": int(time.time() * 1000) + i, "text": t, "done": False}
    return items


def add_tasks(text):
    added = 0
    for line in text.splitlines():
        line = line.strip()
        if line:
            tasks().append({"id": time.time_ns() // 1000, "text": line[:200], "done": False})
            added += 1
    save()
    return added


def checklist():
    """Повертає текст і кнопки списку."""
    items = tasks()
    if not items:
        return "📝 Список порожній. Напиши, що додати.", {"inline_keyboard": []}
    done = sum(t["done"] for t in items)
    rows = [[{"text": f"{'✅' if t['done'] else '⬜️'} {t['text']}",
              "callback_data": f"t:{t['id']}"}] for t in items]
    if done:
        rows.append([{"text": "🧹 Прибрати виконані", "callback_data": "clear"}])
    return f"📝 Мій список: виконано {done} з {len(items)}", {"inline_keyboard": rows}


def send_checklist():
    text, keyboard = checklist()
    return send(text, keyboard=keyboard)


def clear_done():
    state["reminders"] = [t for t in tasks() if not t["done"]]
    save()


def report():
    parts = [f"Доброго ранку! {warsaw_now():%d.%m.%Y}"]
    for name, part in (("Погода", weather), ("Курс", rates),
                       ("Сервер", server_status)):
        try:
            parts.append(part())
        except Exception as e:
            parts.append(f"{name}: не вдалося отримати ({type(e).__name__})")
    return "\n\n".join(parts)


def phone_answers():
    try:
        return subprocess.run(["ping", "-c", "3", "-W", "2", PHONE_IP],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              timeout=20).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def watch():
    last_seen = started = time.time()
    while True:
        try:
            now = time.time()
            if phone_answers():
                last_seen = now
                if state["home"] is not True:
                    if state["home"] is False:
                        send(f"🏠 Ти вдома ({warsaw_now():%H:%M})")
                    state["home"] = True
                    save()
            elif state["home"] is not False and now - max(last_seen, started) >= AWAY_AFTER:
                if state["home"] is True:
                    send(f"🚶 iPhone зник з домашнього Wi-Fi ({warsaw_now():%H:%M})")
                state["home"] = False
                save()
        except Exception as e:
            print("watch:", type(e).__name__, flush=True)
        time.sleep(60)


def schedule():
    while True:
        try:
            now = warsaw_now()
            today = f"{now:%Y-%m-%d}"
            # якщо сервер був вимкнений о 10:00, надішле пізніше, але до 13:00
            if REPORT_HOUR <= now.hour < REPORT_HOUR + 3 and state["last_report"] != today:
                if send(report()):
                    state["last_report"] = today
                    clear_done()  # вчорашні виконані зникають
                    if tasks():
                        send_checklist()
        except Exception as e:
            print("schedule:", type(e).__name__, flush=True)
        time.sleep(30)


HELP = ("Просто напиши справу, і я додам її в список "
        "(кожен рядок окремо).\n\n"
        "/list — список із кнопками\n/report — звіт зараз\n/home — чи бачу iPhone\n"
        "/del номер — видалити (рахуй зверху)")


def handle(text):
    text = text.strip()
    if not text:
        return
    if not text.startswith("/"):
        add_tasks(text)
        send_checklist()
        return
    cmd, *rest = text.split(maxsplit=1)
    arg = rest[0] if rest else ""
    if cmd == "/report":
        send(report())
        if tasks():
            send_checklist()
    elif cmd == "/home":
        if not PHONE_IP:
            send("PHONE_IP не задано")
        else:
            send("iPhone відповідає 🏠" if phone_answers() else "iPhone зараз не відповідає (може спати)")
    elif cmd == "/add" and add_tasks(arg):
        send_checklist()
    elif cmd == "/list":
        send_checklist()
    elif cmd == "/del" and arg.isdigit() and 1 <= int(arg) <= len(tasks()):
        tasks().pop(int(arg) - 1)
        save()
        send_checklist()
    else:
        send(HELP)


def press(query):
    """Натискання кнопки у списку."""
    msg = query.get("message") or {}
    if str(msg.get("chat", {}).get("id", "")) != CHAT_ID:
        return
    data = query.get("data", "")
    if data == "clear":
        clear_done()
    elif data.startswith("t:"):
        for t in tasks():
            if str(t["id"]) == data[2:]:
                t["done"] = not t["done"]
        save()
    text, keyboard = checklist()
    for method, params in (
            ("answerCallbackQuery", {"callback_query_id": query["id"]}),
            ("editMessageText", {"chat_id": CHAT_ID, "message_id": msg["message_id"],
                                 "text": text, "reply_markup": json.dumps(keyboard)})):
        try:
            telegram(method, **params)
        except Exception as e:
            print(method, "failed:", type(e).__name__, flush=True)


def listen():
    offset = 0
    while True:
        try:
            # довге очікування: кнопки реагують одразу
            for u in telegram("getUpdates", _wait=70, offset=offset, timeout=50)["result"]:
                offset = u["update_id"] + 1
                if "callback_query" in u:
                    if CHAT_ID:
                        press(u["callback_query"])
                    continue
                msg = u.get("message") or {}
                chat = str(msg.get("chat", {}).get("id", ""))
                if not chat:
                    continue
                if not CHAT_ID:
                    send(f"Твій CHAT_ID: {chat}", chat)
                elif chat == CHAT_ID:  # чужим не відповідаємо
                    handle(msg.get("text", ""))
        except Exception as e:
            print("listen:", type(e).__name__, flush=True)
            time.sleep(10)


class Alive(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *args):
        pass


def main():
    if not TOKEN:
        raise SystemExit("Не задано BOT_TOKEN")
    load()
    threading.Thread(target=listen, daemon=True).start()
    if CHAT_ID:
        threading.Thread(target=schedule, daemon=True).start()
        if PHONE_IP:
            threading.Thread(target=watch, daemon=True).start()
    HTTPServer(("127.0.0.1", int(os.environ.get("PORT", "8765"))), Alive).serve_forever()


if __name__ == "__main__":
    main()
