"""Python backend for public TikTok links using yt-dlp and ShazamIO."""
from __future__ import annotations

import asyncio
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from pathlib import Path
from urllib.parse import urlparse

import yt_dlp
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, HttpUrl

ROOT = Path(__file__).resolve().parent
MEDIA_DIR = Path(__import__("os").environ.get("MEDIA_DIR", str(ROOT / "media")))
FRONTEND_FILE = Path(__import__("os").environ.get("FRONTEND_FILE", str(ROOT / "index.html")))
MAX_VIDEO_BYTES = 80 * 1024 * 1024
MEDIA_TTL_SECONDS = 60 * 60
ALLOWED_HOSTS = {"tiktok.com", "www.tiktok.com", "vm.tiktok.com", "vt.tiktok.com"}

app = FastAPI(title="TikTok video and music", docs_url=None, redoc_url=None, openapi_url=None)

# Cross-origin access is opt-in and restricted to the exact configured HTTPS frontend.
from instagram_private import router as instagram_router
from instagram_private import _origin as instagram_allowed_origin
_allowed_frontend = instagram_allowed_origin()
if _allowed_frontend:
    app.add_middleware(
        CORSMiddleware, allow_origins=[_allowed_frontend], allow_credentials=False,
        allow_methods=["GET", "POST"],
        allow_headers=["Authorization", "Content-Type", "X-CSRF-Token"],
    )
app.include_router(instagram_router)


@app.middleware("http")
async def no_store_private_instagram(request: Request, call_next):
    response = await call_next(request)
    if request.url.path.startswith("/api/instagram/"):
        response.headers["Cache-Control"] = "no-store"
        response.headers["Pragma"] = "no-cache"
    return response


class GenerateRequest(BaseModel):
    url: HttpUrl


def validate_tiktok_url(value: str) -> str:
    parsed = urlparse(value)
    if parsed.scheme != "https" or parsed.hostname not in ALLOWED_HOSTS:
        raise HTTPException(status_code=400, detail="Informe um link HTTPS público do TikTok.")
    if parsed.username or parsed.password or (parsed.port and parsed.port != 443):
        raise HTTPException(status_code=400, detail="O link do TikTok não é válido.")
    return value


def public_music_metadata(info: dict) -> dict | None:
    """Accept only track/artist fields, never post caption, title, or uploader."""
    title = info.get("track")
    if not isinstance(title, str):
        return None
    title = title.strip()
    if not title or re.match(r"(?i)^(?:original\s+)?sound(?:\s*[-—:].*)?$", title):
        return None

    artists = info.get("artists")
    artist = ""
    if isinstance(artists, list):
        artist = ", ".join(x.strip() for x in artists if isinstance(x, str) and x.strip())
    if not artist:
        candidate = info.get("artist")
        if isinstance(candidate, str):
            artist = candidate.strip()
    return {"titulo": title[:200], "artista": artist[:200], "hipotese": False}


def recognize_with_shazam(audio_path: Path) -> dict | None:
    """Send a short audio excerpt to ShazamIO/Shazam for online recognition."""
    from shazamio import Shazam

    async def _recognize():
        async with Shazam() as shazam:
            return await shazam.recognize(str(audio_path), max_skew=1e-3)

    try:
        result = asyncio.run(asyncio.wait_for(_recognize(), timeout=22))
        track = result.get("track") if isinstance(result, dict) else getattr(result, "track", None)
        title = track.get("title") if isinstance(track, dict) else getattr(track, "title", None)
        artist = track.get("subtitle") if isinstance(track, dict) else getattr(track, "subtitle", None)
        if isinstance(title, str) and title.strip():
            return {"titulo": title.strip()[:200], "artista": artist.strip()[:200] if isinstance(artist, str) else "", "hipotese": False}
    except Exception:
        return None
    return None


def cleanup_expired_media() -> None:
    MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    now = time.time()
    for item in MEDIA_DIR.iterdir():
        try:
            if item.is_file() and now - item.stat().st_mtime > MEDIA_TTL_SECONDS:
                item.unlink(missing_ok=True)
        except OSError:
            pass


def strip_common_metadata(source: Path, destination: Path) -> None:
    """Re-encode into a normalized MP4, dropping common container/stream metadata.

    This is best-effort privacy hygiene, not a guarantee that every possible
    identifying signal or side channel is removed.
    """
    destination.parent.mkdir(parents=True, exist_ok=True)
    command = [
        "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
        "-threads", "1", "-filter_threads", "1", "-i", str(source), "-map", "0:v:0", "-map", "0:a?", "-sn", "-dn",
        "-map_metadata", "-1", "-map_metadata:s", "-1", "-map_chapters", "-1",
        "-vf", "scale='min(720,iw)':'min(1280,ih)':force_original_aspect_ratio=decrease:force_divisible_by=2", "-threads", "1", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "23", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart",
        "-metadata", "title=", "-metadata", "comment=", "-metadata", "creation_time=",
        str(destination),
    ]
    try:
        result = subprocess.run(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                timeout=120, check=False)
    except (OSError, subprocess.TimeoutExpired):
        destination.unlink(missing_ok=True)
        raise HTTPException(status_code=422, detail="Não foi possível preparar o vídeo para a prévia segura.") from None
    if result.returncode or not destination.is_file() or destination.stat().st_size == 0:
        destination.unlink(missing_ok=True)
        raise HTTPException(status_code=422, detail="Não foi possível preparar o vídeo para a prévia segura.")
    if destination.stat().st_size > MAX_VIDEO_BYTES:
        destination.unlink(missing_ok=True)
        raise HTTPException(status_code=413, detail="O vídeo processado excede o limite de 80 MB.")


def download_public_video(url: str) -> tuple[Path, dict | None]:
    MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    request_id = uuid.uuid4().hex
    with tempfile.TemporaryDirectory(prefix="tiktok-") as tmp:
        temp_dir = Path(tmp)
        options = {
            "outtmpl": str(temp_dir / "video.%(ext)s"),
            "noprogress": True,
            "format": "best[ext=mp4]/best",
            "merge_output_format": "mp4",
            "noplaylist": True,
            "quiet": True,
            "no_warnings": True,
            "socket_timeout": 20,
            "retries": 1,
            "fragment_retries": 1,
            "max_filesize": MAX_VIDEO_BYTES,
            "cachedir": False,
            # No cookies, account, proxy, captcha bypass, or auth tokens.
        }
        try:
            with yt_dlp.YoutubeDL(options) as downloader:
                info = downloader.extract_info(url, download=True)
        except Exception as exc:
            raise HTTPException(
                status_code=422,
                detail="Não consegui obter esse vídeo público do TikTok. Ele pode estar privado, indisponível ou protegido.",
            ) from exc

        candidates = [p for p in temp_dir.glob("video.*") if p.is_file() and p.stat().st_size]
        if not candidates:
            raise HTTPException(status_code=422, detail="O TikTok não forneceu um arquivo de vídeo disponível.")
        source = max(candidates, key=lambda p: p.stat().st_size)
        if source.stat().st_size > MAX_VIDEO_BYTES:
            raise HTTPException(status_code=413, detail="O vídeo excede o limite de 80 MB deste teste.")
        destination = MEDIA_DIR / f"{request_id}.mp4"
        staged = MEDIA_DIR / f".{request_id}.processing.mp4"
        # Normalize/re-encode before the user previews or can approve the file.
        strip_common_metadata(source, staged)
        staged.replace(destination)
        # Try recognizing the audio itself first; only send the first 12 seconds.
        # Recognition uses the source audio only; the posted artifact is the staged MP4 above.
        recognized = None
        audio_file = temp_dir / "recognize.wav"
        extract = subprocess.run(
            ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", str(source),
             "-vn", "-t", "12", "-ac", "1", "-ar", "44100", "-c:a", "pcm_s16le", str(audio_file)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30, check=False,
        )
        if extract.returncode == 0 and audio_file.is_file() and audio_file.stat().st_size > 4096:
            recognized = recognize_with_shazam(audio_file)

        return destination, recognized or public_music_metadata(info if isinstance(info, dict) else {})


@app.get("/", response_class=HTMLResponse)
def home():
    if not FRONTEND_FILE.is_file():
        raise HTTPException(status_code=500, detail="A interface do site não está instalada.")
    return HTMLResponse(FRONTEND_FILE.read_text(encoding="utf-8"), headers={"Cache-Control": "no-store"})


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "backend": "python-yt-dlp-shazamio"}


@app.post("/api/gerar")
def generate(payload: GenerateRequest, request: Request):
    url = validate_tiktok_url(str(payload.url))
    cleanup_expired_media()
    video_path, music = download_public_video(url)
    return JSONResponse({
        "musica": music or {"titulo": "", "artista": "", "hipotese": False},
        "legenda": "",
        "alt": "",
        "video_url": f"/media/{video_path.name}",
    }, headers={"Cache-Control": "no-store"})


@app.get("/media/{filename}")
def serve_media(filename: str):
    if not re.fullmatch(r"[0-9a-f]{32}\.[a-z0-9]{1,8}", filename):
        raise HTTPException(status_code=404, detail="Arquivo não encontrado.")
    path = MEDIA_DIR / filename
    if not path.is_file() or time.time() - path.stat().st_mtime > MEDIA_TTL_SECONDS:
        path.unlink(missing_ok=True)
        raise HTTPException(status_code=404, detail="O link temporário do vídeo expirou.")
    return FileResponse(path, media_type="video/mp4", headers={"Cache-Control": "private, no-store"})


@app.exception_handler(Exception)
async def unexpected_error(request: Request, exc: Exception):
    if isinstance(exc, HTTPException):
        return JSONResponse({"erro": exc.detail}, status_code=exc.status_code, headers=exc.headers)
    return JSONResponse({"erro": "Não foi possível processar este vídeo agora."}, status_code=500)
