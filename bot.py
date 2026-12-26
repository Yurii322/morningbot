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


def telegram(method, timeout=20, **data):
    return get_json(f"https://api.telegram.org/bot{TOKEN}/{method}", data, timeout)


def send(text, chat=None):
    try:
        telegram("sendMessage", chat_id=chat or CHAT_ID, text=text)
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


def reminders_text():
    if not state["reminders"]:
        return "📝 Нагадувань немає"
    return "📝 Нагадування:\n" + "\n".join(f"{i}. {t}" for i, t in enumerate(state["reminders"], 1))


def report():
    parts = [f"Доброго ранку! {warsaw_now():%d.%m.%Y}"]
    for name, part in (("Погода", weather), ("Курс", rates),
                       ("Сервер", server_status), ("Нагадування", reminders_text)):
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
                    save()
        except Exception as e:
            print("schedule:", type(e).__name__, flush=True)
        time.sleep(30)


HELP = ("/report — звіт зараз\n/home — чи бачу iPhone\n/add текст — додати нагадування\n"
        "/list — список\n/del номер — видалити")


def answer(text):
    cmd, _, arg = text.strip().partition(" ")
    arg = arg.strip()
    if cmd == "/report":
        return report()
    if cmd == "/home":
        if not PHONE_IP:
            return "PHONE_IP не задано"
        return "iPhone відповідає 🏠" if phone_answers() else "iPhone зараз не відповідає (може спати)"
    if cmd == "/add" and arg:
        state["reminders"].append(arg)
        save()
        return "Додав.\n" + reminders_text()
    if cmd == "/del" and arg.isdigit() and 1 <= int(arg) <= len(state["reminders"]):
        state["reminders"].pop(int(arg) - 1)
        save()
        return "Видалив.\n" + reminders_text()
    if cmd == "/list":
        return reminders_text()
    return HELP


def listen():
    offset = 0
    while True:
        try:
            for u in telegram("getUpdates", offset=offset)["result"]:
                offset = u["update_id"] + 1
                msg = u.get("message") or {}
                chat = str(msg.get("chat", {}).get("id", ""))
                if not chat:
                    continue
                if not CHAT_ID:
                    send(f"Твій CHAT_ID: {chat}", chat)
                elif chat == CHAT_ID:  # чужим не відповідаємо
                    send(answer(msg.get("text", "")))
        except Exception as e:
            print("listen:", type(e).__name__, flush=True)
            time.sleep(10)
        time.sleep(3)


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
