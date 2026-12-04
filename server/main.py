"""StreamMind Server — запускается на вашем компьютере, приложение подключается к нему по Wi-Fi."""
from __future__ import annotations

import hashlib
import os
import shutil
import threading
import traceback
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

import pipeline

DATA_DIR = Path(os.environ.get("STREAMMIND_DATA", "data")).resolve()
DATA_DIR.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="StreamMind Server")
executor = ThreadPoolExecutor(max_workers=1)  # один анализ за раз
jobs: dict[str, dict] = {}


class JobRequest(BaseModel):
    url: str
    count: int = Field(10, ge=1, le=50)
    min_sec: int = Field(30, ge=10, le=170)
    max_sec: int = Field(60, ge=15, le=180)
    subtitles: bool = True


def _problem() -> str | None:
    if not shutil.which("ffmpeg"):
        return "На компьютере не найден ffmpeg (установите и добавьте в PATH)."
    try:
        import yt_dlp  # noqa: F401
        import faster_whisper  # noqa: F401
        import cv2  # noqa: F401
    except ImportError as e:
        return f"Не установлена зависимость сервера: {e.name}. Выполните pip install -r requirements.txt"
    return None


@app.get("/health")
def health():
    problem = _problem()
    return {"ok": problem is None, "problem": problem}


def _run_job(job_id: str, req: JobRequest) -> None:
    job = jobs[job_id]

    def report(stage: str, progress: float) -> None:
        if job["cancel"]:
            raise pipeline.Cancelled()
        job["stage"], job["progress"] = stage, round(progress, 3)

    job["status"] = "running"
    try:
        report("Запуск", 0.01)
        job["clips"] = pipeline.process(DATA_DIR / job_id, req.url, req.count, req.min_sec,
                                        req.max_sec, req.subtitles, report)
        job["status"], job["progress"] = "done", 1.0
    except pipeline.Cancelled:
        job["status"] = "cancelled"
    except pipeline.UserError as e:
        job["status"], job["error"] = "error", str(e)
    except Exception as e:  # noqa: BLE001
        traceback.print_exc()
        job["status"], job["error"] = "error", f"Внутренняя ошибка сервера: {e}"


@app.post("/jobs")
def create_job(req: JobRequest):
    if req.max_sec < req.min_sec:
        raise HTTPException(400, "Максимальная длительность меньше минимальной.")
    try:
        pipeline.parse_url(req.url)
    except pipeline.UserError as e:
        raise HTTPException(400, str(e))
    job_id = uuid.uuid4().hex[:12]
    jobs[job_id] = {"id": job_id, "status": "queued", "stage": "В очереди", "progress": 0.0,
                    "error": None, "clips": [], "cancel": False}
    executor.submit(_run_job, job_id, req)
    return {"id": job_id}


def _job(job_id: str) -> dict:
    if job_id not in jobs:
        raise HTTPException(404, "Задача не найдена (сервер мог быть перезапущен).")
    return jobs[job_id]


@app.get("/jobs/{job_id}")
def get_job(job_id: str):
    j = _job(job_id)
    return {k: j[k] for k in ("id", "status", "stage", "progress", "error", "clips")}


@app.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: str):
    _job(job_id)["cancel"] = True
    return {"ok": True}


def _clip_file(job_id: str, n: int, kind: str) -> Path:
    _job(job_id)
    name = f"clip_{n:02d}.mp4" if kind == "video" else f"thumb_{n:02d}.jpg"
    path = DATA_DIR / job_id / "clips" / name
    if not path.is_file():
        raise HTTPException(404, "Файл клипа не найден.")
    return path


@app.get("/jobs/{job_id}/clips/{n}/video")
def clip_video(job_id: str, n: int):
    return FileResponse(_clip_file(job_id, n, "video"), media_type="video/mp4")


@app.get("/jobs/{job_id}/clips/{n}/thumb")
def clip_thumb(job_id: str, n: int):
    return FileResponse(_clip_file(job_id, n, "thumb"), media_type="image/jpeg")


@app.get("/jobs/{job_id}/zip")
def clips_zip(job_id: str, ids: str = Query(..., description="номера клипов через запятую")):
    try:
        numbers = sorted({int(x) for x in ids.split(",") if x.strip()})
    except ValueError:
        raise HTTPException(400, "Неверный список клипов.")
    if not numbers:
        raise HTTPException(400, "Не выбрано ни одного клипа.")
    files = [(n, _clip_file(job_id, n, "video")) for n in numbers]
    tag = hashlib.md5(",".join(map(str, numbers)).encode()).hexdigest()[:8]
    zip_path = DATA_DIR / job_id / f"clips_{tag}.zip"
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_STORED) as z:  # MP4 уже сжат
        for n, p in files:
            z.write(p, f"streammind_clip_{n:02d}.mp4")
    return FileResponse(zip_path, media_type="application/zip")
