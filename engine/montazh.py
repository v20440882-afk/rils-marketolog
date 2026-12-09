# Рилс-маркетолог: монтаж рилсов на ffmpeg. Без сети и без ключей — только файлы.
# Как вызывать — в конце файла (python3 montazh.py --help) и в SKILL.md.
#
#   normalizovat  — любое видео с телефона -> 1080×1920, 30 кадров; горизонтальное вписывается на размытый фон
#   tishina       — где в ролике паузы (их вырезаем, чтобы речь шла плотно)
#   vyrezat       — склеить куски без пауз
#   subtitry      — субтитры по словам (крупно, по 1–3 слова) + хук сверху первые секунды, файл .ass
#   prozhech      — наложить субтитры и сжать под Telegram (до 20 МБ: бот иначе не скачает файл обратно)
#   slaidy        — обзор объекта / ролик без лица: фото с плавным приближением + куски видео + надписи + музыка
#   oblozhka      — кадр + заголовок -> обложка 1080×1920 (JPEG)
#   slova_po_tekstu — субтитры по тексту сценария: слова раскладываются по фразам речи (распознавания речи нет)
#
# Самопроверка: python3 montazh.py proba  (тестовые ролики в /tmp/reels-proba)
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SHRIFTY = os.path.abspath(os.path.join(HERE, "..", "assets"))  # шрифт Inter (OFL) — кириллица
W, H, FPS = 1080, 1920, 30
SINIY = "1F4E8C"   # фирменный синий
ZOLOTO = "F2C14E"  # акцент
# Сжатие: ~2,3 Мбит/с видео + 128 кбит/с звук -> минута ≈ 18 МБ (Telegram отдаёт ботам файлы до 20 МБ)
SZHATIE = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-maxrate", "2300k", "-bufsize", "4600k",
           "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", "-ar", "44100", "-movflags", "+faststart"]
MAKS_SEK = 90


def ff(*args, timeout=900):
    r = subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *args],
                       capture_output=True, text=True, timeout=timeout)
    if r.returncode:
        raise RuntimeError("ffmpeg: " + (r.stderr.strip().splitlines() or ["ошибка"])[-1][:300])


def dlina(put):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", put],
                       capture_output=True, text=True)
    try:
        return float(r.stdout.strip())
    except ValueError:
        return 0.0


def est_zvuk(put):
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=index",
                        "-of", "csv=p=0", put], capture_output=True, text=True)
    return bool(r.stdout.strip())


# ---------- видео с телефона -> вертикаль 1080×1920 ----------

VPISAT = (f"[0:v]split[a][b];"
          f"[a]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},boxblur=30:2,eq=brightness=-0.08[fon];"
          f"[b]scale={W}:{H}:force_original_aspect_ratio=decrease[pered];"
          f"[fon][pered]overlay=(W-w)/2:(H-h)/2,fps={FPS},setsar=1,format=yuv420p[v]")


def normalizovat(vhod, vyhod, do_sek=None):
    """Вертикальное видео заполняет кадр, горизонтальное — по центру на размытом фоне. Звук — стерео 44,1 кГц;
    если звука нет, подкладывается тишина (иначе склейка ломается)."""
    args = ["-i", vhod]
    if not est_zvuk(vhod):
        args += ["-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo"]
    args += ["-filter_complex", VPISAT, "-map", "[v]", "-map", "0:a:0" if est_zvuk(vhod) else "1:a:0",
             "-ar", "44100", "-ac", "2", "-shortest"]
    if do_sek:
        args += ["-t", f"{do_sek:.2f}"]
    ff(*args, "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-c:a", "aac", "-b:a", "192k", vyhod)


def skleit(puti, vyhod):
    """Несколько уже нормализованных роликов подряд в один."""
    if len(puti) == 1:
        shutil.copy(puti[0], vyhod)
        return
    vhody = []
    for p in puti:
        vhody += ["-i", p]
    cep = "".join(f"[{i}:v][{i}:a]" for i in range(len(puti))) + f"concat=n={len(puti)}:v=1:a=1[v][a]"
    ff(*vhody, "-filter_complex", cep, "-map", "[v]", "-map", "[a]",
       "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-c:a", "aac", "-b:a", "192k", vyhod)


# ---------- паузы ----------

def tishina(put, porog_db=-32, min_pauza=0.45, zapas=0.12):
    """Куски с речью [(начало, конец), ...]: паузы длиннее min_pauza вырезаются, по краям речи — запас."""
    r = subprocess.run(["ffmpeg", "-hide_banner", "-i", put, "-af", f"silencedetect=noise={porog_db}dB:d={min_pauza}",
                        "-f", "null", "-"], capture_output=True, text=True)
    vsego = dlina(put)
    nachala = [float(x) for x in re.findall(r"silence_start: (-?[\d.]+)", r.stderr)]
    konci = [float(x) for x in re.findall(r"silence_end: ([\d.]+)", r.stderr)]
    pauzy = list(zip(nachala, konci + [vsego] * (len(nachala) - len(konci))))
    kuski, t = [], 0.0
    for a, b in pauzy:
        a, b = max(0.0, a), min(vsego, b)
        if a - t > 0.15:
            kuski.append((max(0.0, t - zapas), min(vsego, a + zapas)))
        t = b
    if vsego - t > 0.15:
        kuski.append((max(0.0, t - zapas), vsego))
    # склеить перекрывшиеся из-за запаса
    itog = []
    for a, b in kuski:
        if itog and a <= itog[-1][1]:
            itog[-1] = (itog[-1][0], b)
        else:
            itog.append((a, b))
    return [(round(a, 3), round(b, 3)) for a, b in itog] or [(0.0, round(vsego, 3))]


def vyrezat(vhod, kuski, vyhod):
    """Оставить только куски с речью и склеить их (кадр и звук синхронно)."""
    chasti, metki = [], ""
    for i, (a, b) in enumerate(kuski):
        chasti.append(f"[0:v]trim={a}:{b},setpts=PTS-STARTPTS[v{i}];[0:a]atrim={a}:{b},asetpts=PTS-STARTPTS[a{i}]")
        metki += f"[v{i}][a{i}]"
    cep = ";".join(chasti) + f";{metki}concat=n={len(kuski)}:v=1:a=1[v][a]"
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as f:
        f.write(cep)
    try:
        ff("-i", vhod, "-filter_complex_script", f.name, "-map", "[v]", "-map", "[a]",
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-c:a", "aac", "-b:a", "192k", vyhod)
    finally:
        os.unlink(f.name)


# ---------- субтитры ----------

def _ass_vremya(t):
    t = max(0.0, t)
    return f"{int(t // 3600)}:{int(t % 3600 // 60):02d}:{t % 60:05.2f}"


def _ass_tekst(s):
    return s.replace("\\", "").replace("{", "(").replace("}", ")").replace("\n", "\\N")


def _perenos(tekst, shirina=18):
    """Разбить заголовок на строки примерно по shirina знаков."""
    # число и единица не разрываются: «0 ₽», «52 м²», «4,2 млн»
    tekst = re.sub(r"(\d) (₽|м²|м|млн|тыс\.?|тысяч|руб\.?|%)", "\\1\u00a0\\2", tekst)
    slova, stroki, cur = tekst.split(" "), [], ""
    for s in slova:
        if cur and len(cur) + 1 + len(s) > shirina:
            stroki.append(cur)
            cur = s
        else:
            cur = f"{cur} {s}".strip()
    if cur:
        stroki.append(cur)
    return "\\N".join(stroki)


def _bgr(hex6, alfa="00"):
    return f"&H{alfa}{hex6[4:6]}{hex6[2:4]}{hex6[0:2]}"


SHAPKA_ASS = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Sub,Inter ExtraBold,82,&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,0,0,0,0,100,100,0,0,1,6,2,2,70,70,560,204
Style: Huk,Inter ExtraBold,74,&H00FFFFFF,&H00FFFFFF,{_bgr(SINIY)},{_bgr(SINIY)},0,0,0,0,100,100,0,0,3,26,0,8,90,90,300,204
Style: Plashka,Inter ExtraBold,60,&H00FFFFFF,&H00FFFFFF,{_bgr(SINIY, "20")},{_bgr(SINIY, "20")},0,0,0,0,100,100,0,0,3,22,0,2,90,90,400,204
Style: Podpis,Inter Bold,34,&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,0,0,0,0,100,100,0,0,1,3,1,2,60,60,170,204

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


def kuski_slov(slova, maks_slov=3, maks_znakov=16, maks_sek=1.6):
    """Слова [{word,start,end}] -> короткие фразы по 1–3 слова для субтитров."""
    frazy, cur = [], []
    for s in slova:
        w = str(s.get("word", "")).strip()
        if not w:
            continue
        tekst = " ".join(x["word"] for x in cur + [{"word": w}])
        if cur and (len(cur) >= maks_slov or len(tekst) > maks_znakov or s["start"] - cur[0]["start"] > maks_sek):
            frazy.append(cur)
            cur = []
        cur.append({"word": w, "start": float(s["start"]), "end": float(s["end"])})
        if re.search(r"[.!?…]$", w):
            frazy.append(cur)
            cur = []
    if cur:
        frazy.append(cur)
    return frazy


def subtitry(slova, put_ass, huk=None, huk_do=3.2, podpis_vnizu=None, vsego=None, ispravleniya=None):
    """Файл субтитров .ass. Слово, которое звучит сейчас, подсвечивается золотым."""
    ispravleniya = ispravleniya or {}
    stroki = [SHAPKA_ASS]
    if huk:
        stroki.append(f"Dialogue: 1,{_ass_vremya(0)},{_ass_vremya(huk_do)},Huk,,0,0,0,,{_perenos(_ass_tekst(huk.upper()), 20)}\n")
    frazy = kuski_slov(slova)
    for i, fraza in enumerate(frazy):
        nach = fraza[0]["start"]
        konec = frazy[i + 1][0]["start"] if i + 1 < len(frazy) else fraza[-1]["end"] + 0.4
        konec = min(konec, fraza[-1]["end"] + 0.6)
        for j, slovo in enumerate(fraza):  # подсветка текущего слова
            a = slovo["start"] if j else nach
            b = fraza[j + 1]["start"] if j + 1 < len(fraza) else konec
            chasti = []
            for k, s in enumerate(fraza):
                w = ispravleniya.get(s["word"], s["word"])
                w = _ass_tekst(w.upper())
                chasti.append(f"{{\\c{_bgr(ZOLOTO)}}}{w}{{\\c&H00FFFFFF}}" if k == j else w)
            stroki.append(f"Dialogue: 0,{_ass_vremya(a)},{_ass_vremya(b)},Sub,,0,0,0,,{' '.join(chasti)}\n")
    if podpis_vnizu and vsego:
        stroki.append(f"Dialogue: 0,{_ass_vremya(0)},{_ass_vremya(vsego)},Podpis,,0,0,0,,{_ass_tekst(podpis_vnizu)}\n")
    with open(put_ass, "w", encoding="utf-8") as f:
        f.writelines(stroki)


def _put_filtra(p):
    return p.replace("\\", "/").replace(":", "\\:").replace("'", "\\'")


def prozhech(vhod, put_ass, vyhod, muzyka=None, gromkost_muzyki=0.12):
    """Наложить субтитры, ограничить длину, сжать. Музыка (если есть) тихо под голосом."""
    vf = f"ass='{_put_filtra(put_ass)}':fontsdir='{_put_filtra(SHRIFTY)}'"
    t = min(dlina(vhod), MAKS_SEK)
    if muzyka:
        ff("-i", vhod, "-stream_loop", "-1", "-i", muzyka, "-filter_complex",
           f"[0:v]{vf}[v];[1:a]volume={gromkost_muzyki},afade=t=out:st={max(0, t - 1.5):.2f}:d=1.5[m];"
           f"[0:a][m]amix=inputs=2:duration=first:normalize=0[a]",
           "-map", "[v]", "-map", "[a]", "-t", f"{t:.2f}", *SZHATIE, vyhod)
    else:
        ff("-i", vhod, "-vf", vf, "-t", f"{t:.2f}", *SZHATIE, vyhod)


# ---------- обзор объекта и ролик без лица ----------

def _foto_v_klip(foto, sek, vyhod, n):
    """Фото -> клип с медленным приближением (на размытом фоне, если фото не вертикальное)."""
    kadrov = int(sek * FPS)
    k = "in" if n % 2 == 0 else "out"
    zoom = "min(zoom+0.0009,1.12)" if k == "in" else "if(eq(on,0),1.12,max(zoom-0.0009,1.0))"
    cep = (f"[0:v]split[a][b];"
           f"[a]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},boxblur=30:2,eq=brightness=-0.08[fon];"
           f"[b]scale={W}:{H}:force_original_aspect_ratio=decrease[pered];"
           f"[fon][pered]overlay=(W-w)/2:(H-h)/2,scale={W * 2}:{H * 2},"
           f"zoompan=z='{zoom}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={kadrov}:s={W}x{H}:fps={FPS},"
           f"setsar=1,format=yuv420p[v]")
    ff("-loop", "1", "-i", foto, "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo", "-filter_complex", cep,
       "-map", "[v]", "-map", "1:a", "-t", f"{sek:.2f}", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
       "-c:a", "aac", "-b:a", "192k", vyhod)


def slaidy(elementy, vyhod, huk=None, muzyka=None, podpis_vnizu=None, ostavit_zvuk=False, papka=None):
    """elementy: [{"foto": путь} или {"video": путь, "s": начало}, "sek": 3, "tekst": "надпись"}].
    Хук — крупно сверху первые секунды; надписи — плашкой внизу на своём слайде."""
    papka = papka or tempfile.mkdtemp()
    kuski, t, sobytiya = [], 0.0, []
    for n, e in enumerate(elementy):
        sek = float(e.get("sek") or 3)
        put = os.path.join(papka, f"kusok{n}.mp4")
        if e.get("foto"):
            _foto_v_klip(e["foto"], sek, put, n)
        else:
            vremen = os.path.join(papka, f"otrezok{n}.mp4")
            ff("-ss", str(e.get("s", 0)), "-i", e["video"], "-t", f"{sek:.2f}", "-c:v", "libx264", "-preset", "veryfast",
               "-crf", "18", "-c:a", "aac", vremen)
            normalizovat(vremen, put, do_sek=sek)
            if not ostavit_zvuk:  # звук с улицы/квартиры обычно шумит — заменяем тишиной, сверху ляжет музыка
                tiho = os.path.join(papka, f"tiho{n}.mp4")
                ff("-i", put, "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo", "-map", "0:v", "-map", "1:a",
                   "-c:v", "copy", "-c:a", "aac", "-shortest", tiho)
                put = tiho
        sek = dlina(put) or sek
        if e.get("tekst"):
            sobytiya.append((t + 0.25, t + sek - 0.1, e["tekst"]))
        kuski.append(put)
        t += sek
    obshchiy = os.path.join(papka, "vse.mp4")
    skleit(kuski, obshchiy)
    ass = os.path.join(papka, "nadpisi.ass")
    stroki = [SHAPKA_ASS]
    if huk:
        stroki.append(f"Dialogue: 1,{_ass_vremya(0)},{_ass_vremya(min(3.2, t))},Huk,,0,0,0,,{_perenos(_ass_tekst(huk.upper()), 20)}\n")
    for a, b, tekst in sobytiya:
        stroki.append(f"Dialogue: 0,{_ass_vremya(a)},{_ass_vremya(b)},Plashka,,0,0,0,,{_perenos(_ass_tekst(tekst), 24)}\n")
    if podpis_vnizu:
        stroki.append(f"Dialogue: 0,{_ass_vremya(0)},{_ass_vremya(t)},Podpis,,0,0,0,,{_ass_tekst(podpis_vnizu)}\n")
    with open(ass, "w", encoding="utf-8") as f:
        f.writelines(stroki)
    prozhech(obshchiy, ass, vyhod, muzyka=muzyka, gromkost_muzyki=0.35 if not ostavit_zvuk else 0.12)


# ---------- обложка ----------

def oblozhka(video, zagolovok, vyhod, kadr_sek=0.6):
    """Кадр из ролика + заголовок плашкой -> JPEG 1080×1920."""
    papka = tempfile.mkdtemp()
    kadr = os.path.join(papka, "kadr.png")
    ff("-ss", f"{kadr_sek}", "-i", video, "-frames:v", "1", kadr)
    ass = os.path.join(papka, "obl.ass")
    with open(ass, "w", encoding="utf-8") as f:
        f.write(SHAPKA_ASS.replace("300,204", "760,204") +
                f"Dialogue: 0,0:00:00.00,0:00:05.00,Huk,,0,0,0,,{_perenos(_ass_tekst(zagolovok.upper()), 18)}\n")
    ff("-i", kadr, "-vf", f"ass='{_put_filtra(ass)}':fontsdir='{_put_filtra(SHRIFTY)}'", "-q:v", "2", vyhod)


# ---------- проверка на компьютере ----------

def proba():
    d = "/tmp/reels-proba"
    shutil.rmtree(d, ignore_errors=True)
    os.makedirs(d)
    # «говорящая голова»: горизонтальное тестовое видео с тоном и паузами
    ff("-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30:duration=12", "-f", "lavfi", "-i",
       "sine=frequency=300:duration=12", "-filter_complex",
       "[1:a]volume='if(between(t,3,4.5)+between(t,8,9.2),0,1)':eval=frame[a]",
       "-map", "0:v", "-map", "[a]", "-c:v", "libx264", "-c:a", "aac", os.path.join(d, "syroe.mp4"))
    normalizovat(os.path.join(d, "syroe.mp4"), os.path.join(d, "norm.mp4"))
    kuski = tishina(os.path.join(d, "norm.mp4"))
    print("куски с речью:", kuski)
    vyrezat(os.path.join(d, "norm.mp4"), kuski, os.path.join(d, "bez_pauz.mp4"))
    print("длина без пауз:", round(dlina(os.path.join(d, "bez_pauz.mp4")), 2))
    fraza = "Три ошибки при продаже квартиры которые стоят вам денег. Первая ошибка цена с потолка."
    slova = [{"word": w, "start": i * 0.45, "end": i * 0.45 + 0.4} for i, w in enumerate(fraza.split())]
    subtitry(slova, os.path.join(d, "sub.ass"), huk="3 ошибки, из-за которых квартира не продаётся",
             podpis_vnizu="Вера Устьянцева · специалист по недвижимости")
    prozhech(os.path.join(d, "bez_pauz.mp4"), os.path.join(d, "sub.ass"), os.path.join(d, "reel_golova.mp4"))
    oblozhka(os.path.join(d, "reel_golova.mp4"), "3 ошибки при продаже квартиры", os.path.join(d, "oblozhka.jpg"))
    # обзор объекта: два фото + кусок видео
    for n, cvet in enumerate(("0x8899aa", "0xccbb99")):
        ff("-f", "lavfi", "-i", f"color=c={cvet}:s=1600x1200", "-frames:v", "1", os.path.join(d, f"foto{n}.jpg"))
    slaidy([{"foto": os.path.join(d, "foto0.jpg"), "sek": 3, "tekst": "2-комнатная, 52 м², Центральный район"},
            {"video": os.path.join(d, "syroe.mp4"), "s": 1, "sek": 3, "tekst": "Кухня 10 м², окна во двор"},
            {"foto": os.path.join(d, "foto1.jpg"), "sek": 3, "tekst": "Платёж по ипотеке — от 17 тысяч"}],
           os.path.join(d, "reel_obzor.mp4"), huk="Двушка за 17 тысяч в месяц?",
           podpis_vnizu="Вера Устьянцева · @Wera80")
    for f in ("reel_golova.mp4", "reel_obzor.mp4"):
        p = os.path.join(d, f)
        print(f, round(dlina(p), 1), "сек,", round(os.path.getsize(p) / 1e6, 2), "МБ")



# ---------- субтитры по тексту сценария ----------

def frazy_rechi(put, porog_db=-35, pauza=0.2):
    """Куски речи [(a, b)] в готовом (уже без длинных пауз) ролике — по коротким паузам между фразами."""
    return tishina(put, porog_db=porog_db, min_pauza=pauza, zapas=0.0)


def slova_po_tekstu(put, tekst):
    """Текст, который Вера произносит в ролике, -> слова с примерным временем.
    Время речи делится между словами по их длине; паузы между фразами пропускаются."""
    slova = re.sub(r"\s+", " ", tekst).strip().split(" ")
    slova = [w for w in slova if w]
    kuski = frazy_rechi(put)
    rech = sum(b - a for a, b in kuski) or dlina(put)
    ves = [len(w) + 1 for w in slova]
    vsego = float(sum(ves)) or 1.0

    def v_realnoe(t):  # время «чистой речи» -> время в ролике
        for a, b in kuski:
            if t <= b - a:
                return a + t
            t -= b - a
        return kuski[-1][1] if kuski else t

    itog, nakopleno = [], 0.0
    for w, v in zip(slova, ves):
        t0 = nakopleno / vsego * rech
        nakopleno += v
        t1 = nakopleno / vsego * rech
        itog.append({"word": w, "start": round(v_realnoe(t0), 2), "end": round(v_realnoe(t1) - 0.02, 2)})
    return itog


def kadry(video, vyhod, momenty=None):
    """Контрольный лист: несколько кадров ролика в ряд (посмотреть глазами перед отправкой Вере)."""
    d = tempfile.mkdtemp()
    t = dlina(video)
    momenty = momenty or [min(1.0, t / 4), t * 0.3, t * 0.55, max(0, t - 1.5)]
    puti = []
    for n, x in enumerate(momenty):
        k = os.path.join(d, f"k{n}.png")
        ff("-ss", f"{x:.2f}", "-i", video, "-frames:v", "1", "-vf", "scale=300:-1", k)
        puti.append(k)
    vhody = []
    for k in puti:
        vhody += ["-i", k]
    ff(*vhody, "-filter_complex", f"hstack=inputs={len(puti)}", vyhod)


def razbor_otrezkov(tekst):
    """«0-12.5,15-40» -> [(0, 12.5), (15, 40)]"""
    return [tuple(float(x) for x in kusok.split("-")) for kusok in tekst.split(",") if kusok.strip()]


def golova(videos, vyhod, huk=None, tekst=None, otrezki=None, muzyka=None, podpis=None, oblozhka_tekst=None,
           rezat_pauzy=True, porog_db=-32):
    """«Говорю в камеру»: склеить, вырезать паузы, (отрезки), субтитры по тексту, хук, обложка."""
    d = tempfile.mkdtemp()
    norm = []
    for n, v in enumerate(videos):
        put = os.path.join(d, f"norm{n}.mp4")
        normalizovat(v, put)
        norm.append(put)
    vse = os.path.join(d, "vse.mp4")
    skleit(norm, vse)
    istochnik = vse
    if rezat_pauzy:
        kuski = tishina(vse, porog_db=porog_db)
        istochnik = os.path.join(d, "bez_pauz.mp4")
        vyrezat(vse, kuski, istochnik)
        print(f"паузы вырезаны: было {dlina(vse):.1f} сек, стало {dlina(istochnik):.1f} сек")
    if otrezki:
        itog = os.path.join(d, "otrezki.mp4")
        vyrezat(istochnik, otrezki, itog)
        istochnik = itog
    slova = slova_po_tekstu(istochnik, tekst) if tekst else []
    ass = os.path.join(d, "sub.ass")
    subtitry(slova, ass, huk=huk, podpis_vnizu=podpis, vsego=dlina(istochnik))
    prozhech(istochnik, ass, vyhod, muzyka=muzyka)
    obl = os.path.splitext(vyhod)[0] + "-oblozhka.jpg"
    oblozhka(istochnik, oblozhka_tekst or huk or "", obl)
    print(f"готово: {vyhod} ({dlina(vyhod):.1f} сек, {os.path.getsize(vyhod) / 1e6:.1f} МБ), обложка: {obl}")


def main():
    import argparse
    ap = argparse.ArgumentParser(description="Монтаж рилсов 1080×1920")
    sub = ap.add_subparsers(dest="komanda", required=True)
    g = sub.add_parser("golova", help="говорю в камеру: паузы, субтитры, хук, обложка")
    g.add_argument("video", nargs="+")
    g.add_argument("--out", required=True)
    g.add_argument("--huk")
    g.add_argument("--tekst", help="файл с текстом, который звучит в ролике (для субтитров)")
    g.add_argument("--otrezki", help="какие куски оставить после вырезки пауз, сек: 0-12.5,15-40")
    g.add_argument("--muzyka")
    g.add_argument("--podpis", default="Вера Устьянцева · специалист по недвижимости · @Wera80")
    g.add_argument("--oblozhka")
    g.add_argument("--ne-rezat-pauzy", action="store_true")
    g.add_argument("--porog", type=float, default=-32, help="порог тишины, дБ (шумно — -28, тихо — -38)")
    s_ = sub.add_parser("slaidy", help="обзор объекта или ролик без лица по плану JSON")
    s_.add_argument("plan")
    s_.add_argument("--out", required=True)
    pz = sub.add_parser("pauzy", help="показать куски речи (для выбора отрезков)")
    pz.add_argument("video")
    pz.add_argument("--porog", type=float, default=-32)
    ob = sub.add_parser("oblozhka", help="обложка из кадра")
    ob.add_argument("video")
    ob.add_argument("--zagolovok", required=True)
    ob.add_argument("--out", required=True)
    ob.add_argument("--sek", type=float, default=0.6)
    kd = sub.add_parser("kadry", help="контрольный лист кадров")
    kd.add_argument("video")
    kd.add_argument("--out", required=True)
    sub.add_parser("proba", help="самопроверка")
    a = ap.parse_args()
    if not shutil.which("ffmpeg"):
        sys.exit("Нет ffmpeg: монтаж в этой среде невозможен")
    if a.komanda == "golova":
        tekst = open(a.tekst, encoding="utf-8").read() if a.tekst else None
        golova(a.video, a.out, huk=a.huk, tekst=tekst, otrezki=razbor_otrezkov(a.otrezki) if a.otrezki else None,
               muzyka=a.muzyka, podpis=a.podpis or None, oblozhka_tekst=a.oblozhka, rezat_pauzy=not a.ne_rezat_pauzy,
               porog_db=a.porog)
    elif a.komanda == "slaidy":
        plan = json.load(open(a.plan, encoding="utf-8"))
        slaidy(plan["slaidy"], a.out, huk=plan.get("huk"), muzyka=plan.get("muzyka"),
               podpis_vnizu=plan.get("podpis", "Вера Устьянцева · специалист по недвижимости · @Wera80"),
               ostavit_zvuk=bool(plan.get("golos_iz_video")))
        obl = os.path.splitext(a.out)[0] + "-oblozhka.jpg"
        oblozhka(a.out, plan.get("oblozhka") or plan.get("huk") or "", obl, kadr_sek=3.5)
        print(f"готово: {a.out} ({dlina(a.out):.1f} сек, {os.path.getsize(a.out) / 1e6:.1f} МБ), обложка: {obl}")
    elif a.komanda == "pauzy":
        kuski = tishina(a.video, porog_db=a.porog)
        t = 0.0
        for x, y in kuski:
            print(f"речь {x:6.2f}–{y:6.2f} в исходнике  ->  {t:6.2f}–{t + y - x:6.2f} после вырезки пауз")
            t += y - x
        print(f"итого без пауз: {t:.1f} сек из {dlina(a.video):.1f}")
    elif a.komanda == "oblozhka":
        oblozhka(a.video, a.zagolovok, a.out, kadr_sek=a.sek)
    elif a.komanda == "kadry":
        kadry(a.video, a.out)
    else:
        proba()


if __name__ == "__main__":
    main()
