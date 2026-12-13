from __future__ import annotations

import logging
import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yt_dlp
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel


logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("video-downloader")

PROJECT_DIR = Path(__file__).resolve().parent.parent
DOWNLOAD_DIR = Path(__file__).resolve().parent / "downloads"
DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
MAX_DOWNLOAD_BYTES = 2 * 1024 * 1024 * 1024
DOWNLOAD_WORKERS = ThreadPoolExecutor(max_workers=2, thread_name_prefix="download")

PLATFORM_DOMAINS = {
    "youtube": ("youtube.com", "youtu.be"),
    "tiktok": ("tiktok.com", "douyin.com"),
    "facebook": ("facebook.com", "fb.watch", "fb.com"),
}
QUALITY_LIMITS = {
    "1080p": 1080,
    "720p": 720,
    "480p": 480,
    "360p": 360,
    "hd": 1080,
    "sd": 480,
}

app = FastAPI(
    title="Video Downloader API",
    description="Backend local pour les liens vidéo publics compatibles avec yt-dlp.",
    version="1.0.0",
)


class VideoRequest(BaseModel):
    url: str
    platform: str | None = None


class DownloadRequest(VideoRequest):
    quality: str
    format: str


class PauseRequest(BaseModel):
    paused: bool


class DownloadCancelled(Exception):
    pass


class DownloadSizeLimitExceeded(Exception):
    pass


@dataclass
class DownloadTask:
    task_id: str
    status: str = "queued"
    progress: int = 0
    error: str | None = None
    file_path: Path | None = None
    cancel_event: threading.Event = field(default_factory=threading.Event)
    condition: threading.Condition = field(default_factory=threading.Condition)
    paused: bool = False


TASKS: dict[str, DownloadTask] = {}
TASKS_LOCK = threading.Lock()


def detect_platform(url: str) -> str | None:
    try:
        hostname = (urlsplit(url).hostname or "").lower().rstrip(".")
    except ValueError:
        return None

    for platform, domains in PLATFORM_DOMAINS.items():
        if any(hostname == domain or hostname.endswith(f".{domain}") for domain in domains):
            return platform
    return None


def validate_request_url(url: str, requested_platform: str | None = None) -> str:
    try:
        parts = urlsplit(url)
        hostname = (parts.hostname or "").lower().rstrip(".")
        port = parts.port
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="URL invalide.") from exc

    detected = detect_platform(url)
    if (
        parts.scheme.lower() != "https"
        or not hostname
        or parts.username is not None
        or parts.password is not None
        or port not in (None, 443)
        or detected is None
    ):
        raise HTTPException(
            status_code=422,
            detail="Utilisez un lien HTTPS public de YouTube, TikTok ou Facebook.",
        )

    if requested_platform and requested_platform != detected:
        raise HTTPException(
            status_code=422,
            detail="La plateforme ne correspond pas au domaine du lien.",
        )

    return detected


def get_task(task_id: str) -> DownloadTask:
    with TASKS_LOCK:
        task = TASKS.get(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="Téléchargement introuvable.")
    return task


def ytdlp_options() -> dict[str, Any]:
    return {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "socket_timeout": 20,
        "retries": 2,
        "fragment_retries": 2,
    }


def format_duration(seconds: Any) -> str | None:
    if not isinstance(seconds, (int, float)) or seconds < 0:
        return None
    total = int(seconds)
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


@app.get("/", include_in_schema=False)
def frontend_index() -> FileResponse:
    return FileResponse(PROJECT_DIR / "index.html", media_type="text/html")


@app.get("/style.css", include_in_schema=False)
def frontend_styles() -> FileResponse:
    return FileResponse(PROJECT_DIR / "style.css", media_type="text/css")


@app.get("/script.js", include_in_schema=False)
def frontend_script() -> FileResponse:
    return FileResponse(PROJECT_DIR / "script.js", media_type="text/javascript")


@app.get("/api/health")
def api_health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/api/video-info")
def video_info(request: VideoRequest) -> dict[str, Any]:
    validate_request_url(request.url, request.platform)
    options = ytdlp_options()
    options["skip_download"] = True

    try:
        with yt_dlp.YoutubeDL(options) as downloader:
            info = downloader.extract_info(request.url, download=False)
    except Exception as exc:
        logger.exception("Could not extract video information")
        raise HTTPException(
            status_code=422,
            detail="Impossible de lire cette vidéo. Vérifiez le lien et sa disponibilité publique.",
        ) from exc

    thumbnail = info.get("thumbnail")
    if not isinstance(thumbnail, str) or not thumbnail.startswith("https://"):
        thumbnail = None

    return {
        "title": info.get("title") or "Vidéo sans titre",
        "author": info.get("uploader") or info.get("channel") or info.get("creator") or "Auteur inconnu",
        "duration": format_duration(info.get("duration")),
        "thumbnail": thumbnail,
    }


def build_download_options(request: DownloadRequest, task: DownloadTask) -> dict[str, Any]:
    quality = request.quality.lower()
    output_format = request.format.lower()

    if output_format not in {"mp4", "mp3", "webm"}:
        raise HTTPException(status_code=422, detail="Format de fichier non pris en charge.")

    is_audio = output_format == "mp3" or quality == "audio"
    if request.platform == "youtube":
        allowed_qualities = {"1080p", "720p", "480p", "360p"}
    elif request.platform == "tiktok":
        allowed_qualities = {"nowatermark-hd", "nowatermark", "watermark", "audio"}
    else:
        allowed_qualities = {"hd", "sd", "audio"}

    if quality not in allowed_qualities:
        raise HTTPException(status_code=422, detail="Qualité non prise en charge pour cette plateforme.")

    options = ytdlp_options()
    options.update(
        {
            "outtmpl": str(DOWNLOAD_DIR / f"{task.task_id}.%(ext)s"),
            "max_filesize": MAX_DOWNLOAD_BYTES,
            "progress_hooks": [create_progress_hook(task)],
        }
    )

    if is_audio:
        options["format"] = "bestaudio/best"
        options["postprocessors"] = [
            {
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": "320",
            }
        ]
    else:
        height = QUALITY_LIMITS.get(quality, 1080)
        if output_format == "webm":
            options["format"] = (
                f"bestvideo[ext=webm][height<={height}]+bestaudio[ext=webm]/"
                f"best[ext=webm][height<={height}]/best"
            )
            options["merge_output_format"] = "webm"
        else:
            options["format"] = (
                f"bestvideo[height<={height}][ext=mp4]+bestaudio[ext=m4a]/"
                f"best[height<={height}][ext=mp4]/best[height<={height}]/best"
            )
            options["merge_output_format"] = "mp4"

    return options


def create_progress_hook(task: DownloadTask):
    def progress_hook(data: dict[str, Any]) -> None:
        with task.condition:
            while task.paused and not task.cancel_event.is_set():
                task.condition.wait(timeout=0.5)

        if task.cancel_event.is_set():
            raise DownloadCancelled()

        if data.get("status") != "downloading":
            return

        downloaded = data.get("downloaded_bytes") or 0
        if downloaded > MAX_DOWNLOAD_BYTES:
            raise DownloadSizeLimitExceeded()

        total = data.get("total_bytes") or data.get("total_bytes_estimate")
        if total:
            progress = min(99, max(0, int(downloaded * 100 / total)))
            with TASKS_LOCK:
                task.progress = progress
                task.status = "downloading"

    return progress_hook


def run_download(request: DownloadRequest, task: DownloadTask) -> None:
    try:
        with TASKS_LOCK:
            task.status = "downloading"

        if task.cancel_event.is_set():
            raise DownloadCancelled()

        options = build_download_options(request, task)
        with yt_dlp.YoutubeDL(options) as downloader:
            downloader.download([request.url])

        files = [
            path
            for path in DOWNLOAD_DIR.glob(f"{task.task_id}.*")
            if path.is_file() and not path.name.endswith((".part", ".ytdl"))
        ]
        if not files:
            raise RuntimeError("Le téléchargement est terminé mais le fichier final est introuvable.")

        file_path = max(files, key=lambda path: path.stat().st_mtime)
        with TASKS_LOCK:
            task.file_path = file_path
            task.progress = 100
            task.status = "completed"
    except DownloadCancelled:
        with TASKS_LOCK:
            task.status = "cancelled"
    except DownloadSizeLimitExceeded:
        with TASKS_LOCK:
            task.status = "error"
            task.error = "La limite de taille de 2 Go a été dépassée."
    except Exception:
        logger.exception("Download task %s failed", task.task_id)
        with TASKS_LOCK:
            task.status = "error"
            task.error = "Téléchargement impossible. Vérifiez le lien, le format et la disponibilité de FFmpeg."
    finally:
        if task.status in {"cancelled", "error"}:
            for partial_file in DOWNLOAD_DIR.glob(f"{task.task_id}.*"):
                if partial_file.name.endswith((".part", ".ytdl")):
                    partial_file.unlink(missing_ok=True)


@app.post("/api/download", status_code=202)
def start_download(request: DownloadRequest) -> dict[str, str]:
    platform = validate_request_url(request.url, request.platform)
    request.platform = platform

    placeholder_task = DownloadTask(task_id=uuid.uuid4().hex)
    build_download_options(request, placeholder_task)

    task = DownloadTask(task_id=uuid.uuid4().hex)
    with TASKS_LOCK:
        TASKS[task.task_id] = task

    try:
        DOWNLOAD_WORKERS.submit(run_download, request, task)
    except RuntimeError as exc:
        with TASKS_LOCK:
            TASKS.pop(task.task_id, None)
        raise HTTPException(status_code=503, detail="Le service de téléchargement est indisponible.") from exc

    return {"task_id": task.task_id}


@app.get("/api/progress/{task_id}")
def download_progress(task_id: str) -> dict[str, Any]:
    task = get_task(task_id)
    with TASKS_LOCK:
        return {
            "progress": task.progress,
            "status": task.status,
            "error": task.error,
        }


@app.post("/api/download/{task_id}/pause")
def pause_download(task_id: str, request: PauseRequest) -> dict[str, str]:
    task = get_task(task_id)
    if task.status not in {"queued", "downloading"}:
        raise HTTPException(status_code=409, detail="Ce téléchargement n'est plus actif.")

    with task.condition:
        task.paused = request.paused
        if not request.paused:
            task.condition.notify_all()

    return {"status": "paused" if request.paused else "downloading"}


@app.delete("/api/download/{task_id}")
def cancel_download(task_id: str) -> dict[str, str]:
    task = get_task(task_id)
    if task.status in {"completed", "error", "cancelled"}:
        raise HTTPException(status_code=409, detail="Ce téléchargement n'est plus actif.")

    task.cancel_event.set()
    with task.condition:
        task.condition.notify_all()
    return {"status": "cancelling"}


@app.get("/api/download/{task_id}/file")
def download_file(task_id: str) -> FileResponse:
    task = get_task(task_id)
    with TASKS_LOCK:
        file_path = task.file_path
        status = task.status

    if status != "completed" or file_path is None or not file_path.is_file():
        raise HTTPException(status_code=409, detail="Le fichier n'est pas encore disponible.")

    return FileResponse(
        file_path,
        filename=file_path.name,
        media_type="application/octet-stream",
    )


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("main:app", host="0.0.0.0", port=int(os.environ.get("PORT", "8000")), reload=False)
