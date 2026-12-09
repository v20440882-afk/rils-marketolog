# Агент «Рилс-маркетолог» — бот Telegram Веры (решение Веры 09.12.2026). Отдельно от контент-завода.
#
# Что делает (python3 engine/bot.py vse — так запускает сборка bot.yml каждые 30 минут):
#   priem      — забрать сообщения Веры у бота: видео/фото -> задание рилса (vhod/), текст/голос -> вопрос агенту
#                (zaprosy/), «правка …» -> переделать рилс, аудио с подписью «музыка» -> музыка для рилсов.
#   podgotovka — видео: привести к 1080×1920, найти паузы, распознать речь по словам (ProxyAPI) -> rabota/
#   montazh    — сценарий рутины (scenarii/) -> готовый рилс + обложка -> Вере с подписями для площадок
#   otpravka   — ответы рутины (otvety/) и понедельничные отчёты (otchety/) -> Вере
#
# Думает (хуки, сценарии, ответы, отчёты) рутина Claude «Агент «Рилс-маркетолог»» по RECIPE.md.
# Ничего не публикует: Вера выкладывает рилсы сама.
# Ключи — только из переменных BOT_TOKEN (секрет RILS_BOT_TOKEN) и GOLOS_KEY (секрет RILS_GOLOS_KEY). Не печатать.
# SUHOY=1 — без сети: события из SUHOY_SOBYTIYA (JSON как у getUpdates), видео из SUHOY_VIDEO, слова из SUHOY_SLOVA.
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, ".."))
sys.path.insert(0, HERE)
import montazh as m  # noqa: E402

SUHOY = os.environ.get("SUHOY") == "1"
TOKEN = "" if SUHOY else os.environ.get("BOT_TOKEN", "").strip()
GOLOS_KEY = "" if SUHOY else os.environ.get("GOLOS_KEY", "").strip()
CFG = json.load(open(os.path.join(ROOT, "agent.json"), encoding="utf-8"))
VERA = int(CFG["vera_id"])
GOLOS = CFG["golos"]
MSK7 = timezone(timedelta(hours=7))  # Новокузнецк
MAKS_MB = 19.5

PRIVET = ("Я Рилс-маркетолог 🎬 — ваш рилсмейкер, видеомонтажёр и контент-мейкер.\n\n"
          "🎯 Рилсмейкер — идеи, тренды, хуки, сценарии, раскадровки. Спросите текстом или голосом: "
          "«дай хуки про ипотеку», «сценарий про маткапитал», «что сейчас залетает у риелторов».\n\n"
          "✂️ Видеомонтажёр — пришлите видео обычным способом (скрепка → Галерея, не файлом), до 3 минут: "
          "вырежу паузы и оговорки, склею дубли, поставлю субтитры и хук, сделаю обложку. "
          "Обзор квартиры — фото и видео объекта одним заходом. Ролик без лица — фото и текст. "
          "Поправить — кнопка «✏️ Поправить», потом сообщение со слова «правка». Музыка — аудиофайл с подписью «музыка».\n\n"
          "📱 Контент-мейкер — план съёмок (что и как снять на показе, на объекте, в офисе), "
          "контент-план рилсов, идеи для сторис, подписи под Instagram, ВК, Telegram и MAX.\n\n"
          "По понедельникам в 10:00 присылаю разбор конкурентов, что залетает, хуки недели и план рилсов на неделю. "
          "Ничего не публикую — выкладываете вы.")


# ---------- файлы ----------

def put(*chasti):
    return os.path.join(ROOT, *chasti)


def chitat_json(p, default=None):
    try:
        return json.load(open(p, encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return default


def pisat_json(p, dannye):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(json.dumps(dannye, ensure_ascii=False, indent=1) + "\n")


def spisok(papka, rasshirenie=".json"):
    p = put(papka)
    return sorted(f for f in os.listdir(p) if f.endswith(rasshirenie)) if os.path.isdir(p) else []


def segodnya():
    return datetime.now(MSK7).strftime("%Y-%m-%d")


# ---------- Telegram ----------

def tg(metod, dannye):
    if SUHOY or not TOKEN:
        if metod == "getUpdates":
            return {"ok": True, "result": json.load(open(os.environ["SUHOY_SOBYTIYA"], encoding="utf-8"))}
        print(f"[без отправки] {metod}: {str(dannye.get('text') or dannye.get('caption') or dannye.get('file_id') or '')[:300]}")
        return {"ok": True, "result": {"message_id": 1, "file_path": "x"}}
    zapros = urllib.request.Request(f"https://api.telegram.org/bot{TOKEN}/{metod}", data=json.dumps(dannye).encode("utf-8"),
                                    headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(zapros, timeout=60) as otvet:
            return json.load(otvet)
    except urllib.error.HTTPError as e:
        try:
            return json.load(e)
        except Exception:  # noqa: BLE001
            return {"ok": False, "description": f"HTTP {e.code}"}
    except Exception as e:  # noqa: BLE001  текст ошибки ключа не содержит
        return {"ok": False, "description": f"нет связи с Telegram ({type(e).__name__})"}


def tg_fayly(metod, polya, fayly):
    if SUHOY or not TOKEN:
        print(f"[без отправки] {metod} + {', '.join(os.path.basename(v) for v in fayly.values())}: {str(polya.get('caption', ''))[:200]}")
        return {"ok": True, "result": {"message_id": 1, "video": {"file_id": "proba"}}}
    granica = uuid.uuid4().hex
    telo = b""
    for k, v in polya.items():
        v = json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else str(v)
        telo += f"--{granica}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode("utf-8")
    for k, p in fayly.items():
        tip = "video/mp4" if p.endswith(".mp4") else "image/jpeg"
        with open(p, "rb") as f:
            telo += (f"--{granica}\r\nContent-Disposition: form-data; name=\"{k}\"; filename=\"{os.path.basename(p)}\"\r\n"
                     f"Content-Type: {tip}\r\n\r\n").encode("utf-8") + f.read() + b"\r\n"
    telo += f"--{granica}--\r\n".encode("utf-8")
    oshibka = "нет связи с Telegram"
    for popytka in (1, 2, 3):
        try:
            with urllib.request.urlopen(urllib.request.Request(
                    f"https://api.telegram.org/bot{TOKEN}/{metod}", data=telo,
                    headers={"Content-Type": f"multipart/form-data; boundary={granica}"}), timeout=300) as otvet:
                return json.load(otvet)
        except urllib.error.HTTPError as e:
            try:
                return json.load(e)
            except Exception:  # noqa: BLE001
                return {"ok": False, "description": f"HTTP {e.code}"}
        except Exception as e:  # noqa: BLE001
            oshibka = f"нет связи с Telegram ({type(e).__name__})"
            time.sleep(10 * popytka)
    return {"ok": False, "description": oshibka}


def vere(tekst, knopki=None, otvet_na=None, html=False):
    """Сообщение Вере. Длинное — частями по абзацам (Telegram: до 4096 знаков)."""
    chasti, cur = [], ""
    for abzac in str(tekst).split("\n\n"):
        if cur and len(cur) + len(abzac) + 2 > 3900:
            chasti.append(cur)
            cur = ""
        cur = f"{cur}\n\n{abzac}" if cur else abzac
    chasti.append(cur)
    rez = None
    for n, ch in enumerate(chasti):
        dannye = {"chat_id": VERA, "text": ch[:4096], "link_preview_options": {"is_disabled": True}}
        if html:
            dannye["parse_mode"] = "HTML"
        if knopki and n == len(chasti) - 1:
            dannye["reply_markup"] = knopki
        if otvet_na and n == 0:
            dannye["reply_parameters"] = {"message_id": int(otvet_na), "allow_sending_without_reply": True}
        rez = tg("sendMessage", dannye)
        if html and not rez.get("ok"):  # разметка не прошла — простым текстом
            dannye.pop("parse_mode")
            dannye["text"] = re.sub(r"</?[a-z]+[^>]*>", "", ch)[:4096]
            rez = tg("sendMessage", dannye)
    return rez


def skachat(file_id, kuda):
    if SUHOY:
        istochnik = os.environ.get("SUHOY_FOTO") if str(file_id).startswith("foto") else os.environ.get("SUHOY_VIDEO")
        if istochnik:
            shutil.copy(istochnik, kuda)
        else:
            open(kuda, "wb").write(b"proba")
        return None
    info = tg("getFile", {"file_id": file_id})
    if not info.get("ok"):
        opis = str(info.get("description", ""))
        return "файл больше 20 МБ — Telegram не отдаёт такие боту" if "too big" in opis else f"Telegram не отдал файл ({opis})"
    oshibka = "файл не скачался"
    for popytka in (1, 2, 3):  # связь с Telegram иногда рвётся — повторить
        try:
            with urllib.request.urlopen(f"https://api.telegram.org/file/bot{TOKEN}/{info['result']['file_path']}",
                                        timeout=300) as otvet, open(kuda, "wb") as f:
                shutil.copyfileobj(otvet, f)
            return None
        except Exception as e:  # noqa: BLE001
            oshibka = f"файл не скачался ({type(e).__name__})"
            time.sleep(5 * popytka)
    return oshibka


def ffmpeg_est():
    if shutil.which("ffmpeg"):
        return True
    subprocess.run(["sudo", "apt-get", "update", "-qq"], capture_output=True, timeout=300)
    subprocess.run(["sudo", "apt-get", "install", "-y", "-qq", "ffmpeg"], capture_output=True, timeout=600)
    return bool(shutil.which("ffmpeg"))


# ---------- распознавание речи (ProxyAPI, Whisper) ----------

def _whisper(put_audio, format_otveta, slova=False):
    granica = uuid.uuid4().hex
    polya = [("model", GOLOS["model"]), ("language", GOLOS.get("yazyk", "ru")), ("response_format", format_otveta)]
    if slova:
        polya += [("timestamp_granularities[]", "word"), ("timestamp_granularities[]", "segment")]
    telo = b""
    for k, v in polya:
        telo += f"--{granica}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode("utf-8")
    with open(put_audio, "rb") as f:
        telo += (f"--{granica}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"rech.mp3\"\r\n"
                 f"Content-Type: audio/mpeg\r\n\r\n").encode("utf-8") + f.read() + f"\r\n--{granica}--\r\n".encode()
    zapros = urllib.request.Request(GOLOS["url"], data=telo, headers={
        "Authorization": f"Bearer {GOLOS_KEY}", "Content-Type": f"multipart/form-data; boundary={granica}"})
    try:
        with urllib.request.urlopen(zapros, timeout=300) as otvet:
            return json.load(otvet), None
    except urllib.error.HTTPError as e:
        prichiny = {401: "ключ не принят", 402: "на балансе ProxyAPI закончились деньги", 413: "запись слишком длинная"}
        return None, f"сервис распознавания: {prichiny.get(e.code, f'HTTP {e.code}')}"
    except Exception as e:  # noqa: BLE001
        return None, f"нет связи с сервисом распознавания ({type(e).__name__})"


def v_mp3(vhod, papka):
    mp3 = os.path.join(papka, "rech.mp3")
    m.ff("-i", vhod, "-vn", "-ac", "1", "-b:a", "64k", mp3)
    return mp3


def golos_v_tekst(file_id):
    """Голосовое -> текст. (текст, None) или (None, причина)."""
    if SUHOY:
        return os.environ.get("SUHOY_GOLOS", "проба голоса"), None
    if not GOLOS_KEY:
        return None, "распознавание не настроено (нет секрета RILS_GOLOS_KEY)"
    if not ffmpeg_est():
        return None, "на сервере нет ffmpeg"
    with tempfile.TemporaryDirectory() as d:
        syroe = os.path.join(d, "golos.oga")
        oshibka = skachat(file_id, syroe)
        if oshibka:
            return None, oshibka
        otvet, oshibka = _whisper(v_mp3(syroe, d), "json")
    if oshibka:
        return None, oshibka
    tekst = (otvet.get("text") or "").strip()
    return (tekst, None) if tekst else (None, "в записи не нашлось речи")


def rech_po_slovam(put_video):
    """Речь ролика -> [{word,start,end}], текст, причина."""
    if SUHOY:
        slova = json.loads(os.environ.get("SUHOY_SLOVA", "[]"))
        return slova, " ".join(s["word"] for s in slova), None
    if not GOLOS_KEY:
        return [], "", "распознавание не настроено (нет секрета RILS_GOLOS_KEY)"
    with tempfile.TemporaryDirectory() as d:
        otvet, oshibka = _whisper(v_mp3(put_video, d), "verbose_json", slova=True)
    if oshibka:
        return [], "", oshibka
    slova = [{"word": str(s.get("word", "")).strip(), "start": round(float(s["start"]), 2), "end": round(float(s["end"]), 2)}
             for s in (otvet.get("words") or []) if str(s.get("word", "")).strip()]
    if not slova:  # слов нет — делим фразы по времени поровну
        for seg in otvet.get("segments") or []:
            sl = str(seg.get("text", "")).split()
            if sl:
                a, b = float(seg["start"]), float(seg["end"])
                shag = (b - a) / len(sl)
                slova += [{"word": w, "start": round(a + i * shag, 2), "end": round(a + (i + 1) * shag, 2)} for i, w in enumerate(sl)]
    tekst = (otvet.get("text") or "").strip()
    return slova, tekst, None if (slova or tekst) else "в записи не нашлось речи"


# ---------- 1. приём сообщений ----------

def novyy_klyuch(papka, bukva):
    d = segodnya()
    return f"{d}-{bukva}{len([f for f in spisok(papka) if f.startswith(f'{d}-{bukva}')]) + 1}"


def knopka(cb):
    _, kod, k = (str(cb.get("data", "")).split(":", 2) + ["", ""])[:3]
    if kod == "pravka":
        os.makedirs(put("state"), exist_ok=True)
        open(put("state", "pravka_dlya.txt"), "w", encoding="utf-8").write(k + "\n")
        tg("answerCallbackQuery", {"callback_query_id": cb["id"], "text": "Напишите, что поправить"})
        vere(f"✏️ Рилс {k}: напишите одним сообщением, что поправить, начните со слова «правка». "
             "Например: «правка: хук короче, убери последнюю фразу». Можно голосовым, тоже со слова «правка».")
    elif kod == "beru":
        cher = chitat_json(put("state", "chernoviki", f"{k}.json"), {})
        cher["vzyala"] = datetime.now(MSK7).isoformat(timespec="minutes")
        pisat_json(put("state", "chernoviki", f"{k}.json"), cher)
        tg("answerCallbackQuery", {"callback_query_id": cb["id"], "text": "Отлично! Отмечено"})
        if cher.get("mid"):
            tg("editMessageReplyMarkup", {"chat_id": VERA, "message_id": int(cher["mid"]),
                                          "reply_markup": {"inline_keyboard": [[{"text": "✅ Взяли в работу", "callback_data": "rl:nichego:x"}]]}})
    else:
        tg("answerCallbackQuery", {"callback_query_id": cb["id"]})


def pravka(tekst):
    p = put("state", "pravka_dlya.txt")
    k = open(p, encoding="utf-8").read().strip() if os.path.exists(p) else ""
    if not k:  # без кнопки — к последнему присланному рилсу
        gotovye = spisok(os.path.join("state", "chernoviki"))
        k = gotovye[-1][:-5] if gotovye else ""
    rabota = chitat_json(put("rabota", f"{k}.json"))
    if not rabota:
        vere("Не понял, какой рилс поправить: нажмите «✏️ Поправить» под нужным рилсом, потом пришлите правку.")
        return
    rabota["pravki"] = (rabota.get("pravki") or []) + [tekst]
    rabota["status"] = "zhdet_scenariy"
    pisat_json(put("rabota", f"{k}.json"), rabota)
    if os.path.exists(p):
        os.unlink(p)
    vere(f"✏️ Принял правку к рилсу {k}. Переделаю и пришлю новый вариант, обычно в течение часа.")


def priem():
    offset_put = put("state", "offset.json")
    offset = chitat_json(offset_put, {}).get("offset", 0)
    got = tg("getUpdates", {"offset": offset, "timeout": 0, "allowed_updates": ["message", "callback_query"]})
    if not got.get("ok"):
        print(f"Рилс-маркетолог: Telegram не отдал сообщения ({got.get('description')})")
        return
    sled, teksty, foto, video, golosa, privet, pravki = offset, [], [], [], [], False, []
    for u in got.get("result", []):
        sled = max(sled, u["update_id"] + 1)
        cb = u.get("callback_query")
        if cb:
            if (cb.get("from") or {}).get("id") == VERA:
                knopka(cb)
            continue
        msg = u.get("message") or {}
        if (msg.get("from") or {}).get("id") != VERA or (msg.get("chat") or {}).get("type") != "private":
            continue  # бот слушается только Веры и только в личке
        tekst = (msg.get("text") or msg.get("caption") or "").strip()
        if tekst.lower() in ("/start", "/help"):
            privet = True
            continue
        if msg.get("audio") and tekst.lower().startswith(CFG["slovo_muzyki"]):
            a = msg["audio"]
            imya = "".join(c if c.isalnum() or c in ".-_ " else "_" for c in (a.get("file_name") or f"trek-{segodnya()}.mp3"))
            os.makedirs(put("muzyka"), exist_ok=True)
            oshibka = skachat(a["file_id"], put("muzyka", imya))
            vere(f"🎵 Трек «{imya}» добавлен в музыку для рилсов." if not oshibka else f"⚠ Трек не сохранился: {oshibka}.")
            continue
        if tekst.lower().startswith(CFG["slovo_pravki"]):
            pravki.append(tekst)
            continue
        dok = msg.get("document") or {}
        vid = msg.get("video") or (dok if str(dok.get("mime_type", "")).startswith("video/") else None)
        if vid:
            video.append({"file_id": vid["file_id"], "razmer": vid.get("file_size"), "sek": vid.get("duration")})
        if msg.get("photo"):
            foto.append(msg["photo"][-1]["file_id"])
        zapis = msg.get("voice") or msg.get("video_note") or (msg.get("audio") if not tekst else None)
        if zapis:
            golosa.append((len(teksty), zapis["file_id"]))
        if tekst:
            teksty.append(tekst)

    if privet:
        vere(PRIVET)
    zametki = []
    for mesto, file_id in reversed(golosa):
        tekst, oshibka = golos_v_tekst(file_id)
        if tekst:
            teksty.insert(mesto, tekst)
        else:
            zametki.append(f"голосовое не распознано: {oshibka}")
    for t in list(teksty):
        if t.lower().startswith(CFG["slovo_pravki"]):
            teksty.remove(t)
            pravki.append(t)
    for t in pravki:
        pravka(t)

    if video or foto:  # задание рилса
        k = novyy_klyuch("vhod", "r")
        zadanie = {"klyuch": k, "tekst": "\n\n".join(teksty), "video": video, "foto": [],
                   "prishlo": datetime.now(MSK7).isoformat(timespec="minutes"), "zametki": zametki}
        for n, file_id in enumerate(foto[:20], 1):
            os.makedirs(put("foto"), exist_ok=True)
            oshibka = skachat(file_id, put("foto", f"{k}-{n}.jpg"))
            if oshibka:
                zadanie["zametki"].append(f"фото №{n}: {oshibka}")
            else:
                zadanie["foto"].append(f"foto/{k}-{n}.jpg")
        pisat_json(put("vhod", f"{k}.json"), zadanie)
        chto = ([f"видео: {len(video)}"] if video else []) + ([f"фото: {len(zadanie['foto'])}"] if zadanie["foto"] else [])
        otvet = f"🎬 Принял рилс {k} ({', '.join(chto)}). Смонтирую и пришлю, обычно в течение часа."
        if any((v.get("razmer") or 0) > 20_000_000 for v in video):
            otvet += "\n⚠ Видео больше 20 МБ — бот такое не скачает. Пришлите обычным видео (скрепка → Галерея), не файлом."
        if zadanie["zametki"]:
            otvet += "\n⚠ " + "; ".join(zadanie["zametki"]) + "."
        vere(otvet)
        print(f"Рилс-маркетолог: принят рилс {k}")
    elif teksty:  # вопрос агенту
        k = novyy_klyuch("zaprosy", "q")
        pisat_json(put("zaprosy", f"{k}.json"), {"klyuch": k, "tekst": "\n\n".join(teksty),
                                                  "prishlo": datetime.now(MSK7).isoformat(timespec="minutes"),
                                                  "golos": bool(golosa)})
        otvet = "✍️ Принял, думаю. Ответ пришлю сюда, обычно в течение часа."
        if golosa:
            otvet += "\n\n🎙 Распознал:\n" + "\n\n".join(teksty)[:1500]
        vere(otvet)
        print(f"Рилс-маркетолог: принят вопрос {k}")
    elif zametki:
        vere("⚠ " + "; ".join(zametki) + ". Пришлите ещё раз или напишите текстом.")
    if sled != offset:
        pisat_json(offset_put, {"offset": sled})


# ---------- 2. подготовка видео ----------

def sobrat_video(rabota, papka):
    norm, dliny = [], []
    for n, v in enumerate(rabota.get("video") or [], 1):
        syroe = os.path.join(papka, f"syroe{n}.mp4")
        oshibka = skachat(v["file_id"], syroe)
        if oshibka:
            return None, [], f"видео №{n}: {oshibka}"
        p = os.path.join(papka, f"norm{n}.mp4")
        m.normalizovat(syroe, p)
        norm.append(p)
        dliny.append(round(m.dlina(p), 2))
    if not norm:
        return None, [], None
    vse = os.path.join(papka, "vse.mp4")
    m.skleit(norm, vse)
    return vse, dliny, None


def podgotovka():
    for f in spisok("vhod"):
        k = f[:-5]
        if os.path.exists(put("rabota", f)):
            continue
        vhod = chitat_json(put("vhod", f))
        rabota = {**vhod, "status": "zhdet_scenariy", "zametki": list(vhod.get("zametki") or [])}
        if vhod.get("video"):
            with tempfile.TemporaryDirectory() as d:
                vse, dliny, oshibka = sobrat_video(rabota, d)
                if oshibka:
                    rabota["status"] = "oshibka_video"
                    rabota["zametki"].append(oshibka)
                    vere(f"⚠ Рилс {k}: {oshibka}. Пришлите видео обычным способом (скрепка → Галерея), не файлом, до 3 минут.")
                else:
                    for v, dl in zip(rabota["video"], dliny):
                        v["dlina"] = dl
                    kuski = m.tishina(vse)
                    bez = os.path.join(d, "bez_pauz.mp4")
                    m.vyrezat(vse, kuski, bez)
                    slova, tekst, oshibka = rech_po_slovam(bez)
                    rabota.update(kuski=kuski, dlina=round(m.dlina(vse), 1), dlina_bez_pauz=round(m.dlina(bez), 1),
                                  slova=slova, rech=tekst)
                    if oshibka:
                        rabota["zametki"].append(f"речь: {oshibka}")
        pisat_json(put("rabota", f), rabota)
        print(f"Рилс-маркетолог: {k} — {rabota['status']}")


# ---------- 3. монтаж ----------

def versiya(scen):
    return hashlib.sha1(json.dumps(scen, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:10]


def otrezki_slov(slova, otrezki):
    itog, sdvig = [], 0.0
    for a, b in otrezki:
        for s in slova:
            if s["start"] >= a - 0.05 and s["end"] <= b + 0.05:
                itog.append({**s, "start": round(s["start"] - a + sdvig, 2), "end": round(min(s["end"], b) - a + sdvig, 2)})
        sdvig += b - a
    return itog


def smontirovat(rabota, scen, papka):
    tip = scen.get("tip", "govoryashaya")
    podpis_vnizu = CFG.get("podpis_vnizu")
    muz = put("muzyka", os.path.basename(scen["muzyka"])) if scen.get("muzyka") else None
    muz = muz if muz and os.path.exists(muz) else None
    reel, obl = os.path.join(papka, "reel.mp4"), os.path.join(papka, "oblozhka.jpg")
    if tip == "govoryashaya":
        vse, _, oshibka = sobrat_video(rabota, papka)
        if oshibka or not vse:
            raise RuntimeError(oshibka or "нет видео")
        bez = os.path.join(papka, "bez_pauz.mp4")
        m.vyrezat(vse, rabota.get("kuski") or [(0, m.dlina(vse))], bez)
        slova, istochnik = rabota.get("slova") or [], bez
        if scen.get("otrezki"):
            istochnik = os.path.join(papka, "otrezki.mp4")
            m.vyrezat(bez, [tuple(o) for o in scen["otrezki"]], istochnik)
            slova = otrezki_slov(slova, scen["otrezki"])
        ass = os.path.join(papka, "sub.ass")
        m.subtitry(slova if scen.get("subtitry", True) else [], ass, huk=scen.get("huk"), podpis_vnizu=podpis_vnizu,
                   vsego=m.dlina(istochnik), ispravleniya=scen.get("ispravleniya"))
        m.prozhech(istochnik, ass, reel, muzyka=muz)
        m.oblozhka(istochnik, scen.get("oblozhka") or scen.get("huk") or "", obl)
    else:
        video = []
        for n, v in enumerate(rabota.get("video") or [], 1):
            syroe = os.path.join(papka, f"syroe{n}.mp4")
            oshibka = skachat(v["file_id"], syroe)
            if oshibka:
                raise RuntimeError(f"видео №{n}: {oshibka}")
            video.append(syroe)
        foto = [put(f) for f in rabota.get("foto") or [] if os.path.exists(put(f))]
        elementy = []
        for s in scen.get("slaidy") or []:
            e = {"sek": float(s.get("sek", 3)), "tekst": s.get("tekst", "")}
            if "foto" in s:
                n = int(s["foto"])
                if not 1 <= n <= len(foto):
                    raise RuntimeError(f"в сценарии фото №{n}, а прислано {len(foto)}")
                e["foto"] = foto[n - 1]
            else:
                n = int(s.get("video", 1))
                if not 1 <= n <= len(video):
                    raise RuntimeError(f"в сценарии видео №{n}, а прислано {len(video)}")
                e.update(video=video[n - 1], s=float(s.get("s", 0)))
            elementy.append(e)
        if not elementy:
            raise RuntimeError("в сценарии нет слайдов")
        m.slaidy(elementy, reel, huk=scen.get("huk"), muzyka=muz, podpis_vnizu=podpis_vnizu,
                 ostavit_zvuk=bool(scen.get("golos_iz_video")), papka=papka)
        pervyy = elementy[0].get("foto")
        if pervyy:
            kadr = os.path.join(papka, "kadr.mp4")
            m.ff("-loop", "1", "-i", pervyy, "-t", "1", "-vf",
                 f"scale={m.W}:{m.H}:force_original_aspect_ratio=increase,crop={m.W}:{m.H}", "-pix_fmt", "yuv420p", kadr)
            m.oblozhka(kadr, scen.get("oblozhka") or scen.get("huk") or "", obl, kadr_sek=0.1)
        else:
            m.oblozhka(reel, scen.get("oblozhka") or "", obl, kadr_sek=3.5)
    if os.path.getsize(reel) / 1e6 > MAKS_MB:  # Telegram-боту — до 50 МБ, но держим запас для пересылки
        szhat = os.path.join(papka, "reel_men.mp4")
        bitreyt = int((MAKS_MB * 8e6 * 0.92) / m.dlina(reel) / 1000) - 128
        m.ff("-i", reel, "-c:v", "libx264", "-preset", "veryfast", "-b:v", f"{bitreyt}k", "-maxrate", f"{bitreyt}k",
             "-bufsize", f"{bitreyt * 2}k", "-c:a", "copy", "-movflags", "+faststart", szhat)
        os.replace(szhat, reel)
    return reel, obl


def montazh():
    for f in spisok("scenarii"):
        k = f[:-5]
        scen, rabota = chitat_json(put("scenarii", f)), chitat_json(put("rabota", f))
        if not scen or not rabota:
            continue
        cher = chitat_json(put("state", "chernoviki", f), {})
        ver = versiya(scen)
        if ver in (cher.get("versiya"), cher.get("oshibka_versii")):
            continue
        papka = tempfile.mkdtemp()
        try:
            reel, obl = smontirovat(rabota, scen, papka)
        except Exception as e:  # noqa: BLE001
            prichina = str(e)[:300]
            cher.update(oshibka_versii=ver, prichina=prichina)
            pisat_json(put("state", "chernoviki", f), cher)
            rabota.update(status="zhdet_scenariy", pravki=(rabota.get("pravki") or []) + [f"монтаж не прошёл: {prichina}"])
            pisat_json(put("rabota", f), rabota)
            vere(f"⚠ Рилс {k} не собрался: {prichina}. Поправлю сценарий и пришлю снова.")
            print(f"Рилс-маркетолог: {k} — монтаж не прошёл: {prichina}")
            continue
        znachok = os.path.join(papka, "znachok.jpg")
        m.ff("-i", obl, "-vf", "scale=-2:320", "-q:v", "5", znachok)
        dl = m.dlina(reel)
        caption = f"🎬 Рилс {k} · {dl:.0f} сек\nХук: {scen.get('huk', '—')}"
        knopki = {"inline_keyboard": [[{"text": "✅ Беру", "callback_data": f"rl:beru:{k}"},
                                       {"text": "✏️ Поправить", "callback_data": f"rl:pravka:{k}"}]]}
        rez = tg_fayly("sendVideo", {"chat_id": VERA, "caption": caption, "supports_streaming": "true", "width": m.W,
                                     "height": m.H, "duration": int(dl), "reply_markup": knopki},
                       {"video": reel, "thumbnail": znachok})
        if not rez.get("ok"):
            vere(f"⚠ Рилс {k} собран, но Telegram его не принял ({rez.get('description')}). Попробую в следующий раз.")
            shutil.rmtree(papka, ignore_errors=True)
            continue
        mid = rez["result"].get("message_id")
        tg_fayly("sendPhoto", {"chat_id": VERA, "caption": "Обложка (можно выбрать при публикации)",
                               "reply_parameters": {"message_id": mid, "allow_sending_without_reply": True}}, {"photo": obl})
        podpisi = scen.get("podpisi") or {}
        for kod, imya in (("instagram", "📸 Instagram"), ("vk", "🔵 ВК Клипы"), ("telegram", "✈️ Telegram и MAX")):
            if podpisi.get(kod):
                vere(f"{imya} — подпись:\n\n{podpisi[kod]}", otvet_na=mid)
        if scen.get("proverit"):
            vere("Что проверить перед публикацией:\n• " + "\n• ".join(scen["proverit"]), otvet_na=mid)
        os.makedirs(put("oblozhki"), exist_ok=True)
        shutil.copy(obl, put("oblozhki", f"{k}.jpg"))
        pisat_json(put("state", "chernoviki", f), {"klyuch": k, "versiya": ver, "mid": mid, "dlina": round(dl, 1),
                                                    "huk": scen.get("huk"), "otpravlen": datetime.now(MSK7).isoformat(timespec="minutes")})
        rabota["status"] = "otpravlen"
        pisat_json(put("rabota", f), rabota)
        shutil.rmtree(papka, ignore_errors=True)
        print(f"Рилс-маркетолог: {k} — отправлен Вере ({dl:.0f} сек)")


# ---------- 4. ответы и отчёты ----------

def otpravka():
    otpr_put = put("state", "otpravleno.txt")
    otpravleno = set(open(otpr_put, encoding="utf-8").read().split()) if os.path.exists(otpr_put) else set()
    novoe = []
    for papka, zagolovok in (("otvety", ""), ("otchety", "📊 Рилсы: разбор недели\n\n")):
        for f in spisok(papka, ".md"):
            klyuch = f"{papka}/{f}"
            if klyuch in otpravleno:
                continue
            tekst = open(put(papka, f), encoding="utf-8").read().strip()
            if tekst:
                vere(zagolovok + tekst, html=True)
            novoe.append(klyuch)
            print(f"Рилс-маркетолог: отправлено {klyuch}")
    if novoe:
        with open(otpr_put, "a", encoding="utf-8") as f:
            f.write("\n".join(novoe) + "\n")


def nuzhen_ffmpeg():
    if any(not os.path.exists(put("rabota", f)) for f in spisok("vhod")):
        return True
    for f in spisok("scenarii"):
        cher = chitat_json(put("state", "chernoviki", f), {})
        if versiya(chitat_json(put("scenarii", f), {})) not in (cher.get("versiya"), cher.get("oshibka_versii")):
            return True
    return False


def main():
    if not TOKEN and not SUHOY:
        print("Рилс-маркетолог: нет секрета RILS_BOT_TOKEN — бот выключен")
        return 0
    os.makedirs(put("state", "chernoviki"), exist_ok=True)
    priem()
    if nuzhen_ffmpeg():
        if not ffmpeg_est():
            vere("⚠ Рилсы: на сервере не установился ffmpeg (монтаж). Повторю в следующий раз.")
            return 1
        podgotovka()
        montazh()
    otpravka()
    return 0


if __name__ == "__main__":
    sys.exit(main())
