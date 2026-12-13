import ipaddress
import os
import re
import shutil
import socket
import tempfile
from urllib.parse import urlparse

from fastapi import BackgroundTasks, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.util import get_remote_address
import yt_dlp

MAX_FILESIZE_MB = 200
MAX_FILESIZE_BYTES = MAX_FILESIZE_MB * 1024 * 1024

limiter = Limiter(key_func=get_remote_address)
app = FastAPI(title="ClipForge API", version="1.0.0")
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # Replace with your domain if frontend is hosted separately
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)


class VideoInfoRequest(BaseModel):
    url: str


def validate_url(url: str) -> str:
    clean_url = url.strip()
    parsed = urlparse(clean_url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise HTTPException(status_code=400, detail="Enter a valid HTTP or HTTPS link.")

    try:
        addr_info = socket.getaddrinfo(parsed.hostname, None)
    except socket.gaierror:
        raise HTTPException(status_code=400, detail="Could not resolve the domain.")

    for entry in addr_info:
        ip_obj = ipaddress.ip_address(entry[4][0])
        if (
            ip_obj.is_private
            or ip_obj.is_loopback
            or ip_obj.is_link_local
            or ip_obj.is_multicast
            or ip_obj.is_reserved
        ):
            raise HTTPException(status_code=400, detail="Private or internal URLs are not permitted.")

    return clean_url


def find_downloaded_file(temp_dir: str, preferred_ext: str) -> str | None:
    files = [
        os.path.join(temp_dir, f)
        for f in os.listdir(temp_dir)
        if not f.endswith((".part", ".ytdl", ".temp"))
        and os.path.isfile(os.path.join(temp_dir, f))
    ]
    if not files:
        return None
    for path in files:
        if path.lower().endswith(f".{preferred_ext}"):
            return path
    return max(files, key=os.path.getsize)


@app.get("/")
def serve_frontend():
    return FileResponse("static/index.html")


@app.get("/health")
def health_check():
    return {"status": "ok", "service": "ClipForge"}


@app.post("/api/info")
@limiter.limit("15/minute")
def get_video_info(request: Request, payload: VideoInfoRequest):
    url = validate_url(payload.url)
    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "skip_download": True,
    }

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)
    except yt_dlp.utils.DownloadError as e:
        raise HTTPException(status_code=400, detail=f"Unable to fetch video info: {str(e).splitlines()[-1]}")
    except Exception:
        raise HTTPException(status_code=500, detail="Unexpected error while analyzing the link.")

    formats = []
    seen_heights = set()

    for f in info.get("formats", []):
        height = f.get("height")
        vcodec = f.get("vcodec")
        ext = f.get("ext")
        filesize = f.get("filesize") or f.get("filesize_approx")

        if height and vcodec and vcodec != "none" and ext in ("mp4", "webm"):
            if height not in seen_heights:
                seen_heights.add(height)
                formats.append({
                    "format_id": f["format_id"],
                    "resolution": f"{height}p",
                    "height": height,
                    "ext": ext,
                    "filesize_mb": round(filesize / (1024 * 1024), 1) if filesize else None,
                })

    formats.sort(key=lambda x: x["height"], reverse=True)

    return {
        "title": info.get("title") or "Untitled Video",
        "thumbnail": info.get("thumbnail"),
        "duration": info.get("duration"),
        "uploader": info.get("uploader") or info.get("channel") or "Unknown",
        "platform": info.get("extractor_key") or "Web",
        "formats": formats[:8],
    }


@app.get("/api/download")
@limiter.limit("6/minute")
def download_media(
    request: Request,
    background_tasks: BackgroundTasks,
    url: str = Query(..., description="Public video URL"),
    format_id: str = Query("best", description="Format ID or 'best'"),
    mode: str = Query("video", pattern="^(video|audio)$"),
):
    clean_url = validate_url(url)

    if not re.fullmatch(r"[A-Za-z0-9_+-]+", format_id):
        raise HTTPException(status_code=400, detail="Invalid format identifier.")

    temp_dir = tempfile.mkdtemp(prefix="clipforge_")
    output_template = os.path.join(temp_dir, "%(title).75s.%(ext)s")

    if mode == "audio":
        ydl_opts = {
            "format": "bestaudio/best",
            "outtmpl": output_template,
            "restrictfilenames": True,
            "noplaylist": True,
            "quiet": True,
            "no_warnings": True,
            "max_filesize": MAX_FILESIZE_BYTES,
            "postprocessors": [
                {
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": "mp3",
                    "preferredquality": "192",
                }
            ],
        }
        preferred_ext = "mp3"
    else:
        fmt_selector = (
            f"{format_id}+bestaudio[ext=m4a]/{format_id}+bestaudio/best"
            if format_id != "best"
            else "bestvideo[ext=mp4]+bestaudio[ext=m4a]/bestvideo+bestaudio/best"
        )
        ydl_opts = {
            "format": fmt_selector,
            "outtmpl": output_template,
            "merge_output_format": "mp4",
            "restrictfilenames": True,
            "noplaylist": True,
            "quiet": True,
            "no_warnings": True,
            "max_filesize": MAX_FILESIZE_BYTES,
        }
        preferred_ext = "mp4"

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            ydl.extract_info(clean_url, download=True)

        final_path = find_downloaded_file(temp_dir, preferred_ext)
        if not final_path:
            raise HTTPException(
                status_code=413,
                detail=f"Download aborted: file may exceed the {MAX_FILESIZE_MB} MB limit or is unavailable.",
            )

        if os.path.getsize(final_path) > MAX_FILESIZE_BYTES:
            raise HTTPException(
                status_code=413,
                detail=f"Merged file exceeds the {MAX_FILESIZE_MB} MB limit.",
            )

    except HTTPException:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise
    except yt_dlp.utils.DownloadError as e:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise HTTPException(status_code=400, detail=f"Download failed: {str(e).splitlines()[-1]}")
    except Exception:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise HTTPException(status_code=500, detail="Server error while processing media.")

    background_tasks.add_task(shutil.rmtree, temp_dir, True)
    return FileResponse(
        path=final_path,
        filename=os.path.basename(final_path),
        media_type="application/octet-stream",
    )
