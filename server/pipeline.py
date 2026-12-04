"""StreamMind: запись Twitch -> вертикальные клипы 9:16 (вебка сверху, игра снизу, субтитры).

Шаги: yt-dlp (аудио) -> громкостные всплески -> Whisper (речь, слова с таймкодами)
-> оценка текста (+ необязательно локальная LLM через Ollama) -> yt-dlp (только нужные
фрагменты видео) -> поиск вебки (OpenCV) -> ffmpeg (сборка клипа).
"""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import sys
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

import numpy as np

YTDLP = [sys.executable, "-m", "yt_dlp"]
WHISPER_MODEL = os.environ.get("STREAMMIND_WHISPER", "small")
OLLAMA_MODEL = os.environ.get("STREAMMIND_OLLAMA_MODEL", "")
OLLAMA_URL = os.environ.get("STREAMMIND_OLLAMA_URL", "http://localhost:11434")
POOL_FACTOR = 3          # сколько кандидатов анализируем на один запрошенный клип
MIN_FINAL_SCORE = 0.15   # ниже этого момент считается неинтересным

OUT_W, OUT_H = 1080, 1920
CAM_H = 720              # высота вебки сверху; игра занимает нижние 1200 px

Report = Callable[[str, float], None]


class UserError(Exception):
    """Ошибка, текст которой безопасно показать пользователю."""


class Cancelled(Exception):
    pass


# ───────────────────────── утилиты ─────────────────────────

def hms(t: float) -> str:
    t = max(0.0, t)
    return f"{int(t // 3600):02d}:{int(t % 3600 // 60):02d}:{t % 60:06.3f}"


def run(args: list[str], cwd: Optional[Path] = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        args, cwd=str(cwd) if cwd else None, capture_output=True,
        text=True, encoding="utf-8", errors="replace",
    )


def parse_url(url: str) -> str:
    m = re.search(r"twitch\.tv/videos/(\d+)", url or "")
    if not m:
        raise UserError("Нужна ссылка на запись Twitch вида https://www.twitch.tv/videos/123456789")
    return f"https://www.twitch.tv/videos/{m.group(1)}"


def explain_ytdlp_error(text: str) -> str:
    low = text.lower()
    if "subscriber" in low or "sub-only" in low or "subs only" in low:
        return ("Эта запись доступна только подписчикам канала. "
                "Приложение не обходит ограничения Twitch.")
    if "does not exist" in low or "not found" in low or "404" in low:
        return "Запись не найдена: возможно, она удалена или ссылка неверна."
    if any(k in low for k in ("private", "forbidden", "403", "401", "unavailable", "not available", "geo")):
        return "Twitch не разрешает доступ к этой записи. Приложение не обходит ограничения."
    if "is_live" in low or "live" in low and "stream" in low:
        return "Это идущая трансляция. Дождитесь, когда появится запись (VOD)."
    last = [ln for ln in text.strip().splitlines() if ln.strip()][-1:] or ["неизвестная ошибка"]
    return f"Не удалось получить запись с Twitch: {last[0][:300]}"


def run_ytdlp(args: list[str], on_percent: Optional[Callable[[float], None]] = None) -> None:
    proc = subprocess.Popen(
        [*YTDLP, "--no-playlist", "--newline", "--no-part", *args],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace",
    )
    tail: list[str] = []
    assert proc.stdout is not None
    for line in proc.stdout:
        tail.append(line)
        tail = tail[-30:]
        m = re.search(r"\[download\]\s+(\d+(?:\.\d+)?)%", line)
        if m and on_percent:
            on_percent(float(m.group(1)))
    if proc.wait() != 0:
        raise UserError(explain_ytdlp_error("".join(tail)))


def fetch_info(url: str) -> dict:
    p = run([*YTDLP, "-J", "--no-playlist", url])
    if p.returncode != 0:
        raise UserError(explain_ytdlp_error(p.stderr))
    info = json.loads(p.stdout)
    if info.get("is_live"):
        raise UserError("Это идущая трансляция. Дождитесь, когда появится запись (VOD).")
    return info


# ───────────────────────── анализ звука ─────────────────────────

def loudness_db(audio: Path, duration: float, report: Report) -> np.ndarray:
    """Громкость по секундам (дБ). Читаем поток частями — память не растёт на длинных записях."""
    proc = subprocess.Popen(
        ["ffmpeg", "-v", "error", "-i", str(audio), "-vn", "-ac", "1", "-ar", "16000", "-f", "s16le", "-"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
    )
    assert proc.stdout is not None
    chunk = 16000 * 2
    out: list[float] = []
    while True:
        buf = proc.stdout.read(chunk)
        if not buf:
            break
        a = np.frombuffer(buf[: len(buf) // 2 * 2], dtype=np.int16).astype(np.float32)
        rms = float(np.sqrt(np.mean(a * a))) if a.size else 0.0
        out.append(20.0 * math.log10(rms + 1.0))
        if len(out) % 300 == 0 and duration > 0:
            report("Анализ звука", 0.20 + 0.10 * min(len(out) / duration, 1.0))
    proc.wait()
    if not out:
        raise UserError("Не удалось прочитать звук записи.")
    return np.array(out, dtype=np.float32)


def burst_energy(db: np.ndarray) -> np.ndarray:
    """Насколько громкость выше «обычной» для этого места стрима (скользящая медиана ~5 мин)."""
    n = len(db)
    block = 30
    starts = np.arange(0, n, block)
    meds = np.array([np.median(db[s:s + block]) for s in starts], dtype=np.float32)
    centers = starts + np.minimum(block, n - starts) / 2.0
    k = 10
    if len(meds) >= k:
        padded = np.pad(meds, (k // 2, k - 1 - k // 2), mode="edge")
        meds = np.convolve(padded, np.ones(k) / k, mode="valid")
    baseline = np.interp(np.arange(n), centers, meds)
    diff = np.clip(db - baseline, 0, None)
    return np.convolve(np.pad(diff, (1, 1), mode="edge"), np.ones(3) / 3, mode="valid")


def pick_peaks(energy: np.ndarray, spacing: float, pool: int) -> list[tuple[float, float]]:
    chosen: list[tuple[float, float]] = []
    for idx in np.argsort(-energy):
        e = float(energy[idx])
        if e < 2.0:
            break
        t = float(idx)
        if all(abs(t - c[0]) >= spacing for c in chosen):
            chosen.append((t, e))
            if len(chosen) >= pool:
                break
    return chosen


# ───────────────────────── речь и оценка текста ─────────────────────────

_model = None


def get_model():
    global _model
    if _model is None:
        from faster_whisper import WhisperModel
        print(f"[whisper] загрузка модели «{WHISPER_MODEL}» (при первом запуске скачивается на компьютер)")
        _model = WhisperModel(WHISPER_MODEL, device="auto", compute_type="auto")
    return _model


def cut_audio(audio: Path, t0: float, t1: float, out: Path) -> None:
    p = run(["ffmpeg", "-v", "error", "-y", "-ss", f"{t0:.3f}", "-t", f"{t1 - t0:.3f}",
             "-i", str(audio), "-vn", "-ac", "1", "-ar", "16000", str(out)])
    if p.returncode != 0:
        raise UserError("ffmpeg не смог вырезать аудио: " + p.stderr[-200:])


def detect_language(audio: Path, peaks: list[tuple[float, float]], duration: float, tmp: Path) -> str:
    """Русский или английский — по нескольким самым громким фрагментам."""
    model = get_model()
    ru = en = 0.0
    for t, _ in peaks[:3]:
        t0 = max(0.0, min(t - 15, duration - 30))
        t1 = min(duration, t0 + 30)
        if t1 - t0 < 5:
            continue
        piece = tmp / "lang.wav"
        cut_audio(audio, t0, t1, piece)
        _, info = model.transcribe(str(piece), language=None, beam_size=1, vad_filter=True)
        probs = dict(info.all_language_probs or [])
        ru += probs.get("ru", 0.0)
        en += probs.get("en", 0.0)
        if not probs and info.language in ("ru", "en"):
            if info.language == "ru":
                ru += 1.0
            else:
                en += 1.0
    return "ru" if ru >= en and (ru > 0 or en == 0) else "en"


def transcribe(audio: Path, t0: float, t1: float, lang: str, tmp: Path):
    piece = tmp / "piece.wav"
    cut_audio(audio, t0, t1, piece)
    segments, _ = get_model().transcribe(
        str(piece), language=lang, word_timestamps=True, vad_filter=True,
        beam_size=1, condition_on_previous_text=False,
    )
    segs: list[tuple[float, float, str]] = []
    words: list[tuple[float, float, str]] = []
    for s in segments:
        segs.append((t0 + s.start, t0 + s.end, s.text.strip()))
        for w in (s.words or []):
            words.append((t0 + w.start, t0 + w.end, w.word.strip()))
    return segs, words


_LAUGH = re.compile(r"(ха){2,}|(хе){2,}|(ах){2,}|(ah){2,}|haha|hehe|(?<!\w)lol(?!\w)|lmao|(?<!\w)кек|(?<!\w)лол(?!\w)")
_PHRASES = [
    "ничего себе", "нифига", "офигеть", "охренеть", "жесть", "вау", "не может быть", "как так",
    "что происходит", "что это было", "ору", "пипец", "капец", "невозможно", "красава", "красиво",
    "ура", "победа", "выиграли", "выиграл", "боже", "божечки", "ужас", "нет нет",
    "no way", "oh my god", "omg", "what the", "wtf", "let's go", "lets go", "insane", "clutch",
    "holy", "unbelievable", "are you kidding", "what was that", "oh no", "crazy", "bruh", "we won",
]
_PHRASE_RE = re.compile(r"(?<!\w)(?:" + "|".join(re.escape(p) for p in _PHRASES) + r")(?!\w)")
_REPEAT = re.compile(r"(?<!\w)(\w{2,})(?:[\s,.!?]+\1(?!\w)){2,}")


def text_score(text: str, n_words: int, dur: float) -> float:
    low = text.lower().replace("-", "").replace("—", "")
    raw = min(len(_LAUGH.findall(low)), 3) * 2.0
    raw += min(len(_PHRASE_RE.findall(low)), 4) * 1.5
    raw += min(text.count("!"), 4) * 0.7
    if _REPEAT.search(low):
        raw += 2.0
    if dur > 0 and n_words / dur < 0.25:
        raw *= 0.5
    return min(raw / 8.0, 1.0)


def llm_rating(text: str) -> Optional[float]:
    """Необязательная оценка 0–10 от локальной модели Ollama (если задана STREAMMIND_OLLAMA_MODEL)."""
    if not OLLAMA_MODEL or len(text.split()) < 4:
        return None
    prompt = (
        "Ты редактор коротких клипов Twitch. Оцени от 0 до 10, насколько этот фрагмент расшифровки "
        "стрима интересен как клип: смешной момент, неожиданное событие, игровой фейл, победа, яркая "
        "реакция, потенциальный мем. Скучная болтовня — низкая оценка. Ответь только числом.\n\n"
        "Расшифровка:\n" + text[:1500]
    )
    body = json.dumps({"model": OLLAMA_MODEL, "prompt": prompt, "stream": False,
                       "options": {"temperature": 0}}).encode()
    req = urllib.request.Request(OLLAMA_URL.rstrip("/") + "/api/generate", data=body,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            answer = json.loads(r.read().decode())["response"]
        m = re.search(r"\d+(?:[.,]\d+)?", answer)
        if m:
            return max(0.0, min(10.0, float(m.group().replace(",", "."))))
    except Exception as e:  # noqa: BLE001
        print(f"[ollama] оценка недоступна: {e}")
    return None


# ───────────────────────── границы клипа ─────────────────────────

def snap_bounds(start: float, end: float, segs, min_sec: float, max_sec: float, duration: float):
    """Сдвигаем границы к началу/концу фраз, чтобы не обрезать реакцию на полуслове."""
    for a, b, _ in segs:
        if a < end < b:
            if b + 0.4 - start <= max_sec:
                end = b + 0.4
            elif a - start >= min_sec:
                end = a
            break
    for a, b, _ in segs:
        if a < start < b:
            if end - (a - 0.3) <= max_sec:
                start = a - 0.3
            elif end - b >= min_sec:
                start = b
            break
    start = max(0.0, start)
    end = min(duration, end)
    if end - start < min_sec:
        end = min(duration, start + min_sec)
        start = max(0.0, end - min_sec)
    if end - start > max_sec:
        end = start + max_sec
    return start, end


# ───────────────────────── кандидаты ─────────────────────────

@dataclass
class Candidate:
    peak: float
    energy: float
    start: float
    end: float
    words: list = field(default_factory=list)
    text: str = ""
    score: float = 0.0


def initial_window(peak: float, min_sec: float, max_sec: float, duration: float):
    length = min(max((min_sec + max_sec) / 2.0, min_sec), max_sec)
    length = min(length, duration)
    start = max(0.0, peak - 0.55 * length)
    end = min(duration, start + length)
    start = max(0.0, end - length)
    return start, end


def select_non_overlapping(cands: list[Candidate], count: int) -> list[Candidate]:
    chosen: list[Candidate] = []
    for c in sorted(cands, key=lambda x: x.score, reverse=True):
        if c.score < MIN_FINAL_SCORE:
            continue
        if all(c.end <= o.start or c.start >= o.end for o in chosen):
            chosen.append(c)
            if len(chosen) >= count:
                break
    return chosen


# ───────────────────────── субтитры (ASS) ─────────────────────────

def _ass_time(t: float) -> str:
    t = max(0.0, t)
    cs = int(round(t * 100))
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def build_ass(words, clip_start: float, clip_end: float, margin_v: int) -> Optional[str]:
    ws = [(a, b, w) for a, b, w in words if a >= clip_start - 0.05 and b <= clip_end + 0.3 and w]
    if not ws:
        return None
    chunks: list[list[tuple[float, float, str]]] = []
    cur: list[tuple[float, float, str]] = []
    for w in ws:
        if cur and (len(cur) >= 4 or sum(len(x[2]) + 1 for x in cur) + len(w[2]) > 26
                    or w[0] - cur[-1][1] > 0.8 or cur[-1][2][-1] in ".?!"):
            chunks.append(cur)
            cur = []
        cur.append(w)
    if cur:
        chunks.append(cur)

    header = (
        "[Script Info]\nScriptType: v4.00+\nPlayResX: %d\nPlayResY: %d\nWrapStyle: 2\n"
        "ScaledBorderAndShadow: yes\n\n[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
        "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        "Style: Default,Arial,68,&H00FFFFFF,&H000000FF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,5,1,2,60,60,%d,1\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    ) % (OUT_W, OUT_H, margin_v)
    lines = [header]
    for i, ch in enumerate(chunks):
        s = ch[0][0] - clip_start
        e = ch[-1][1] - clip_start
        nxt = chunks[i + 1][0][0] - clip_start if i + 1 < len(chunks) else None
        e = max(e, s + 0.4)
        if nxt is not None:
            e = min(e + 0.3, nxt) if nxt > e else e
        else:
            e += 0.3
        text = " ".join(x[2] for x in ch).replace("{", "").replace("}", "").replace("\\", "")
        lines.append(f"Dialogue: 0,{_ass_time(s)},{_ass_time(e)},Default,,0,0,0,,{text}\n")
    return "".join(lines)


# ───────────────────────── вебка ─────────────────────────

def detect_webcam(raw_files: list[Path]) -> Optional[dict]:
    """Ищем лицо стримера в кадрах. Вебку возвращаем только если лицо стабильно в одном месте
    и небольшое (иначе вебки в кадре нет — искусственную не создаём)."""
    import cv2
    cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    if cascade.empty():
        print("[webcam] не найден файл каскада OpenCV — вебка не определяется (переустановите opencv-python-headless)")
        return None
    faces: list[tuple[float, float, float, float]] = []
    total = 0
    frame_w = frame_h = 0
    for path in raw_files:
        cap = cv2.VideoCapture(str(path))
        n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        frame_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        frame_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        if n <= 0 or frame_w <= 0:
            cap.release()
            continue
        for k in range(1, 6):
            cap.set(cv2.CAP_PROP_POS_FRAMES, int(n * k / 6))
            ok, frame = cap.read()
            if not ok:
                continue
            total += 1
            scale = min(1.0, 960.0 / frame_w)
            small = cv2.resize(frame, None, fx=scale, fy=scale) if scale < 1.0 else frame
            gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
            min_face = max(20, int(0.025 * gray.shape[1]))
            found = cascade.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=6, minSize=(min_face, min_face))
            if len(found):
                x, y, w, h = max(found, key=lambda f: f[2] * f[3])
                if 0.03 <= w / gray.shape[1] <= 0.28:
                    faces.append((x / scale, y / scale, w / scale, h / scale))
        cap.release()
    if total == 0 or len(faces) < max(3, int(0.4 * total)):
        return None
    arr = np.array(faces)
    cx = arr[:, 0] + arr[:, 2] / 2
    cy = arr[:, 1] + arr[:, 3] / 2
    mx, my = float(np.median(cx)), float(np.median(cy))
    close = np.hypot(cx - mx, cy - my) < 0.08 * frame_w
    if close.sum() < max(3, int(0.4 * total)):
        return None
    fw = float(np.median(arr[close, 2]))
    fh = float(np.median(arr[close, 3]))
    fcx = float(np.median(cx[close]))
    fcy = float(np.median(cy[close]))

    # рамка 3:2 вокруг лица с запасом (голова, плечи); лицо всегда целиком внутри
    cw = min(frame_w, fw * 3.0)
    ch = cw / 1.5
    if ch > frame_h:
        ch = float(frame_h)
        cw = ch * 1.5
    x0 = min(max(fcx - cw / 2, 0), frame_w - cw)
    y0 = min(max(fcy + 0.04 * ch - ch / 2, 0), frame_h - ch)
    even = lambda v: int(v) // 2 * 2  # noqa: E731
    return {"x": even(x0), "y": even(y0), "w": even(cw), "h": even(ch)}


# ───────────────────────── сборка клипа ─────────────────────────

def render_clip(raw: Path, out: Path, cam: Optional[dict], ass_name: Optional[str], cwd: Path) -> None:
    gh = OUT_H - CAM_H
    if cam:
        parts = [
            "[0:v]split=3[a][b][c]",
            f"[a]crop={cam['w']}:{cam['h']}:{cam['x']}:{cam['y']},scale={OUT_W}:{CAM_H}:flags=lanczos[cam]",
            f"[b]scale={OUT_W}:{gh}:force_original_aspect_ratio=increase,crop={OUT_W}:{gh},boxblur=30:3[bg]",
            f"[c]scale={OUT_W}:-2:flags=lanczos[game]",
            "[bg][game]overlay=(W-w)/2:(H-h)/2[bot]",
            "[cam][bot]vstack=inputs=2[v0]",
        ]
    else:
        parts = [
            "[0:v]split=2[b][c]",
            f"[b]scale={OUT_W}:{OUT_H}:force_original_aspect_ratio=increase,crop={OUT_W}:{OUT_H},boxblur=30:3[bg]",
            f"[c]scale={OUT_W}:-2:flags=lanczos[game]",
            "[bg][game]overlay=(W-w)/2:(H-h)/2[v0]",
        ]
    if ass_name:
        parts.append(f"[v0]ass={ass_name}[v]")
    else:
        parts.append("[v0]null[v]")
    p = run(["ffmpeg", "-y", "-v", "error", "-i", str(raw), "-filter_complex", ";".join(parts),
             "-map", "[v]", "-map", "0:a?", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
             "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(out)],
            cwd=cwd)
    if p.returncode != 0 or not out.exists():
        raise UserError("ffmpeg не смог собрать клип: " + p.stderr[-300:])


def make_thumb(video: Path, thumb: Path) -> None:
    run(["ffmpeg", "-y", "-v", "error", "-ss", "1", "-i", str(video), "-frames:v", "1",
         "-vf", "scale=270:-2", str(thumb)])


# ───────────────────────── главный конвейер ─────────────────────────

def process(job_dir: Path, url: str, count: int, min_sec: int, max_sec: int,
            subtitles: bool, report: Report) -> list[dict]:
    if not shutil.which("ffmpeg"):
        raise UserError("На компьютере с сервером не найден ffmpeg.")
    url = parse_url(url)
    work = job_dir / "work"
    clips_dir = job_dir / "clips"
    work.mkdir(parents=True, exist_ok=True)
    clips_dir.mkdir(parents=True, exist_ok=True)

    report("Получение информации о записи", 0.02)
    info = fetch_info(url)
    duration = float(info.get("duration") or 0)
    if duration < min_sec:
        raise UserError("Запись короче минимальной длительности клипа.")

    report("Загрузка аудио записи", 0.05)
    run_ytdlp(["-f", "Audio_Only/ba/worst", "-o", str(work / "audio.%(ext)s"), url],
              lambda pct: report("Загрузка аудио записи", 0.05 + 0.15 * pct / 100))
    audio_files = [p for p in work.glob("audio.*") if p.suffix not in (".part", ".ytdl")]
    if not audio_files:
        raise UserError("Не удалось загрузить звук записи.")
    audio = audio_files[0]

    db = loudness_db(audio, duration, report)
    duration = min(duration, float(len(db))) if duration else float(len(db))
    energy = burst_energy(db)

    report("Поиск кандидатов", 0.30)
    mid = (min_sec + max_sec) / 2.0
    peaks = pick_peaks(energy, spacing=mid, pool=count * POOL_FACTOR)
    if not peaks:
        return []

    report("Распознавание речи", 0.31)
    lang = detect_language(audio, peaks, duration, work)
    cands: list[Candidate] = []
    for i, (peak, e) in enumerate(peaks):
        report(f"Распознавание речи ({i + 1}/{len(peaks)})", 0.32 + 0.28 * i / len(peaks))
        s, en = initial_window(peak, min_sec, max_sec, duration)
        w0, w1 = max(0.0, s - 6), min(duration, en + 6)
        segs, words = transcribe(audio, w0, w1, lang, work)
        s, en = snap_bounds(s, en, segs, min_sec, max_sec, duration)
        inside = [w for w in words if w[0] >= s - 0.05 and w[1] <= en + 0.3]
        text = " ".join(w[2] for w in inside)
        base = 0.5 * min(e / 12.0, 1.0) + 0.5 * text_score(text, len(inside), en - s)
        rating = llm_rating(text)
        final = base if rating is None else 0.4 * base + 0.6 * rating / 10.0
        cands.append(Candidate(peak, e, s, en, words, text, final))

    chosen = select_non_overlapping(cands, count)
    if not chosen:
        return []

    raws: list[Path | None] = []
    for i, c in enumerate(chosen, 1):
        report(f"Загрузка фрагмента {i}/{len(chosen)}", 0.60 + 0.20 * (i - 1) / len(chosen))
        pattern = work / f"raw_{i:02d}.%(ext)s"
        try:
            run_ytdlp(["-f", "b[height<=1080]/b", "--download-sections",
                       f"*{hms(c.start)}-{hms(c.end)}", "--force-keyframes-at-cuts",
                       "-o", str(pattern), url])
        except UserError as e:
            print(f"[clip {i}] {e}")
            raws.append(None)
            continue
        found = [p for p in work.glob(f"raw_{i:02d}.*") if p.suffix not in (".part", ".ytdl")]
        raws.append(found[0] if found else None)
    good_raws = [r for r in raws if r]
    if not good_raws:
        raise UserError("Не удалось загрузить видео фрагментов. Проверьте, что запись доступна без подписки.")

    report("Поиск вебки", 0.80)
    cam = detect_webcam(good_raws)

    result: list[dict] = []
    todo = [(c, r) for c, r in zip(chosen, raws) if r]
    for n, (c, raw) in enumerate(todo, 1):
        report(f"Сборка клипа {n}/{len(todo)}", 0.82 + 0.18 * (n - 1) / len(todo))
        clip_dir = work / f"clip_{n:02d}"
        clip_dir.mkdir(exist_ok=True)
        ass_name = None
        if subtitles:
            ass = build_ass(c.words, c.start, c.end, margin_v=110 if cam else 420)
            if ass:
                (clip_dir / "subs.ass").write_text(ass, encoding="utf-8")
                ass_name = "subs.ass"
        out = clips_dir / f"clip_{n:02d}.mp4"
        render_clip(raw, out, cam, ass_name, clip_dir)
        make_thumb(out, clips_dir / f"thumb_{n:02d}.jpg")
        result.append({
            "index": n, "start": round(c.start, 1), "duration": round(c.end - c.start, 1),
            "score": round(c.score * 10, 1), "webcam": bool(cam),
        })

    shutil.rmtree(work, ignore_errors=True)
    report("Готово", 1.0)
    return result
