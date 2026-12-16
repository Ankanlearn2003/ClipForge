import base64
import ipaddress
import logging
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

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("clipforge")

MAX_FILESIZE_MB = int(os.environ.get("MAX_FILESIZE_MB", "200"))
MAX_FILESIZE_BYTES = MAX_FILESIZE_MB * 1024 * 1024

limiter = Limiter(key_func=get_remote_address)
app = FastAPI(title="ClipForge API", version="1.4.1")
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "https://ankanlearn2003.github.io",
        "http://127.0.0.1:8000",
        "http://localhost:8000",
        "http://127.0.0.1:7860",
        "http://localhost:7860",
        "http://127.0.0.1:5500",
        "http://localhost:5500",
    ],
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["*"],
)


class VideoInfoRequest(BaseModel):
    url: str


class YtdlpLogger:
    def __init__(self):
        self.warnings: list[str] = []

    def debug(self, msg):
        pass

    def warning(self, msg):
        text = str(msg)
        logger.warning("[yt-dlp] %s", text)
        self.warnings.append(text)

    def error(self, msg):
        logger.error("[yt-dlp] %s", msg)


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
            raise HTTPException(
                status_code=400, detail="Private or internal URLs are not permitted."
            )

    return clean_url


def is_youtube_url(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host in (
        "youtube.com",
        "www.youtube.com",
        "m.youtube.com",
        "music.youtube.com",
        "youtu.be",
    )


def get_vimeo_embed_url(url: str) -> str | None:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if host not in ("vimeo.com", "www.vimeo.com"):
        return None
    match = re.match(r"^/(\d+)(?:/([A-Za-z0-9]+))?/?$", parsed.path)
    if not match:
        return None
    video_id, privacy_hash = match.group(1), match.group(2)
    if privacy_hash:
        return f"https://player.vimeo.com/video/{video_id}?h={privacy_hash}"
    return f"https://player.vimeo.com/video/{video_id}"


def get_proxy_url() -> str | None:
    proxy = (os.environ.get("YTDLP_PROXY") or "").strip()
    return proxy or None


def get_youtube_clients_override() -> list[str] | None:
    raw = (os.environ.get("YTDLP_YT_CLIENTS") or "").strip()
    if not raw:
        return None
    clients = [c.strip() for c in raw.split(",") if c.strip()]
    return clients or None


def find_cookie_source() -> str | None:
    candidates = [
        os.environ.get("YTDLP_COOKIES"),
        "/etc/secrets/cookies.txt",
        os.path.join(os.getcwd(), "cookies.txt"),
    ]
    for path in candidates:
        if path and os.path.isfile(path) and os.path.getsize(path) > 0:
            return path
    return None


def get_cookie_env_bytes() -> bytes | None:
    b64_raw = (os.environ.get("YTDLP_COOKIES_B64") or "").strip()
    if b64_raw:
        try:
            decoded = base64.b64decode(b64_raw)
            if decoded.strip():
                return decoded
        except Exception:
            logger.warning("Failed to decode YTDLP_COOKIES_B64")

    text_raw = (os.environ.get("YTDLP_COOKIES_TEXT") or "").strip()
    if text_raw:
        if "\n" not in text_raw and "\\n" in text_raw:
            text_raw = text_raw.replace("\\n", "\n")
        return text_raw.encode("utf-8")

    return None


def has_cookies_configured() -> bool:
    return find_cookie_source() is not None or get_cookie_env_bytes() is not None


def get_writable_cookiefile(target_dir: str) -> str | None:
    dst = os.path.join(target_dir, "cookies.txt")
    src = find_cookie_source()
    if src:
        shutil.copyfile(src, dst)
        return dst

    env_bytes = get_cookie_env_bytes()
    if env_bytes:
        with open(dst, "wb") as f:
            f.write(env_bytes)
        return dst

    return None


def find_downloaded_file(temp_dir: str, preferred_ext: str) -> str | None:
    files = [
        os.path.join(temp_dir, f)
        for f in os.listdir(temp_dir)
        if f != "cookies.txt"
        and not f.endswith((".part", ".ytdl", ".temp"))
        and os.path.isfile(os.path.join(temp_dir, f))
    ]
    if not files:
        return None
    for path in files:
        if path.lower().endswith(f".{preferred_ext}"):
            return path
    return max(files, key=os.path.getsize)


def apply_runtime_opts(ydl_opts: dict, cookiefile: str | None) -> dict:
    proxy_url = get_proxy_url()
    yt_clients = get_youtube_clients_override()

    if cookiefile:
        ydl_opts["cookiefile"] = cookiefile
    if proxy_url:
        ydl_opts["proxy"] = proxy_url
    else:
        ydl_opts["source_address"] = "0.0.0.0"

    if yt_clients:
        ydl_opts["extractor_args"] = {
            **(ydl_opts.get("extractor_args") or {}),
            "youtube": {"player_client": yt_clients},
        }

    return ydl_opts


def run_ytdlp_with_fallback(
    url: str, base_opts: dict, download: bool, warnings: list[str]
):
    try:
        with yt_dlp.YoutubeDL(base_opts) as ydl:
            return ydl.extract_info(url, download=download)
    except yt_dlp.utils.DownloadError as err:
        err_text = str(err).lower()
        warn_text = " ".join(warnings).lower()

        embed_url = get_vimeo_embed_url(url)
        if embed_url and "logged-in" in err_text:
            logger.info("Retrying Vimeo via embed player URL: %s", embed_url)
            retry_opts = {
                **base_opts,
                "http_headers": {
                    **(base_opts.get("http_headers") or {}),
                    "Referer": "https://vimeo.com/",
                },
            }
            with yt_dlp.YoutubeDL(retry_opts) as ydl:
                return ydl.extract_info(embed_url, download=download)

        if (
            is_youtube_url(url)
            and not get_youtube_clients_override()
            and (
                "403" in err_text
                or "403" in warn_text
                or "player response" in err_text
            )
        ):
            fallback_clients = ["web_safari", "tv", "web"]
            logger.info(
                "Retrying YouTube with fallback player clients: %s", fallback_clients
            )
            retry_opts = {
                **base_opts,
                "extractor_args": {
                    **(base_opts.get("extractor_args") or {}),
                    "youtube": {"player_client": fallback_clients},
                },
            }
            with yt_dlp.YoutubeDL(retry_opts) as ydl:
                return ydl.extract_info(url, download=download)

        raise


def format_ytdlp_error(
    err: Exception,
    has_cookies: bool,
    has_proxy: bool,
    warnings: list[str] | None = None,
) -> str:
    msg = str(err).splitlines()[-1] if str(err) else "Extraction failed."
    lower_msg = msg.lower()
    last_warning = warnings[-1] if warnings else ""

    if "sign in to confirm" in lower_msg and "not a bot" in lower_msg:
        if has_cookies:
            return (
                "Platform rejected the server session (bot check). "
                "Refresh cookies.txt (Render Secret Files or Railway YTDLP_COOKIES_B64)."
            )
        return (
            "Platform blocked this cloud IP (bot check). "
            "Configure cookies.txt (Render Secret Files or Railway YTDLP_COOKIES_B64)."
        )

    if (
        "403" in lower_msg or "403" in last_warning.lower()
    ) and has_cookies and not has_proxy:
        return (
            "YouTube returned HTTP 403 Forbidden to this cloud server IP even with cookies. "
            "Configure YTDLP_PROXY or run the backend locally on your home IP."
        )

    if "failed to extract any player response" in lower_msg and last_warning:
        return f"{msg} | Cause: {last_warning}"

    return msg


def extract_formats_with_sizes(info: dict) -> list[dict]:
    duration = info.get("duration") or 0
    all_formats = info.get("formats", [])

    # Estimate best audio track size so merged MP4 sizes reflect video + audio
    best_audio_bytes = 0.0
    for f in all_formats:
        vcodec = f.get("vcodec")
        acodec = f.get("acodec")
        if (not vcodec or vcodec == "none") and acodec and acodec != "none":
            a_bytes = f.get("filesize") or f.get("filesize_approx")
            if not a_bytes and f.get("tbr") and duration:
                a_bytes = (f["tbr"] * 1000 / 8) * duration
            if a_bytes and a_bytes > best_audio_bytes:
                best_audio_bytes = float(a_bytes)

    by_height: dict[int, dict] = {}

    for f in all_formats:
        height = f.get("height")
        vcodec = f.get("vcodec")
        acodec = f.get("acodec")
        ext = f.get("ext")
        protocol = (f.get("protocol") or "").lower()

        if not (height and vcodec and vcodec != "none" and ext in ("mp4", "webm")):
            continue

        raw_bytes = f.get("filesize") or f.get("filesize_approx")
        is_exact = bool(raw_bytes)
        if not raw_bytes and f.get("tbr") and duration:
            raw_bytes = (f["tbr"] * 1000 / 8) * duration

        has_embedded_audio = bool(acodec and acodec != "none")
        total_bytes = None
        if raw_bytes:
            total_bytes = float(raw_bytes) + (
                0.0 if has_embedded_audio else best_audio_bytes
            )

        is_hls = "m3u8" in protocol
        # Prefer formats with real byte sizes over HLS streams without size metadata
        score = (
            1 if is_exact else 0,
            0 if is_hls else 1,
            1 if ext == "mp4" else 0,
            1 if total_bytes else 0,
        )

        if height not in by_height or score > by_height[height]["_score"]:
            filesize_mb = (
                max(0.1, round(total_bytes / (1024 * 1024), 1))
                if total_bytes
                else None
            )
            by_height[height] = {
                "_score": score,
                "format_id": f["format_id"],
                "resolution": f"{height}p",
                "height": height,
                "ext": ext,
                "filesize_mb": filesize_mb,
                "size_estimated": not is_exact or not has_embedded_audio,
            }

    formats = []
    for item in sorted(by_height.values(), key=lambda x: x["height"], reverse=True):
        item.pop("_score", None)
        formats.append(item)

    return formats[:8]


@app.api_route("/", methods=["GET", "HEAD"])
def root():
    return {
        "status": "ok",
        "service": "ClipForge API",
        "frontend": "https://ankanlearn2003.github.io/ClipForge/",
        "docs": "/docs",
    }


@app.api_route("/health", methods=["GET", "HEAD"])
def health_check():
    return {
        "status": "ok",
        "service": "ClipForge",
        "cookies_configured": has_cookies_configured(),
        "proxy_configured": get_proxy_url() is not None,
        "ffmpeg_available": shutil.which("ffmpeg") is not None,
        "deno_available": shutil.which("deno") is not None,
    }


@app.post("/api/info")
@limiter.limit("15/minute")
def get_video_info(request: Request, payload: VideoInfoRequest):
    url = validate_url(payload.url)
    temp_dir = tempfile.mkdtemp(prefix="clipforge_info_")
    cookiefile = get_writable_cookiefile(temp_dir)
    ydl_logger = YtdlpLogger()

    ydl_opts = apply_runtime_opts(
        {
            "quiet": False,
            "no_warnings": False,
            "noplaylist": True,
            "skip_download": True,
            "cachedir": False,
            "logger": ydl_logger,
        },
        cookiefile,
    )

    try:
        info = run_ytdlp_with_fallback(
            url, ydl_opts, download=False, warnings=ydl_logger.warnings
        )
    except yt_dlp.utils.DownloadError as e:
        raise HTTPException(
            status_code=400,
            detail=format_ytdlp_error(
                e,
                cookiefile is not None,
                get_proxy_url() is not None,
                ydl_logger.warnings,
            ),
        )
    except Exception:
        logger.exception("Unexpected error during /api/info")
        raise HTTPException(
            status_code=500, detail="Unexpected error while analyzing the link."
        )
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)

    return {
        "title": info.get("title") or "Untitled Video",
        "thumbnail": info.get("thumbnail"),
        "duration": info.get("duration"),
        "uploader": info.get("uploader") or info.get("channel") or "Unknown",
        "platform": info.get("extractor_key") or "Web",
        "formats": extract_formats_with_sizes(info),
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
    cookiefile = get_writable_cookiefile(temp_dir)
    ydl_logger = YtdlpLogger()
    output_template = os.path.join(temp_dir, "%(title).75s.%(ext)s")

    if mode == "audio":
        ydl_opts = {
            "format": "bestaudio/best",
            "outtmpl": output_template,
            "restrictfilenames": True,
            "noplaylist": True,
            "quiet": False,
            "no_warnings": False,
            "cachedir": False,
            "logger": ydl_logger,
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
            "quiet": False,
            "no_warnings": False,
            "cachedir": False,
            "logger": ydl_logger,
            "max_filesize": MAX_FILESIZE_BYTES,
        }
        preferred_ext = "mp4"

    ydl_opts = apply_runtime_opts(ydl_opts, cookiefile)

    try:
        run_ytdlp_with_fallback(
            clean_url, ydl_opts, download=True, warnings=ydl_logger.warnings
        )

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
        raise HTTPException(
            status_code=400,
            detail=format_ytdlp_error(
                e,
                cookiefile is not None,
                get_proxy_url() is not None,
                ydl_logger.warnings,
            ),
        )
    except Exception:
        shutil.rmtree(temp_dir, ignore_errors=True)
        logger.exception("Unexpected error during /api/download")
        raise HTTPException(
            status_code=500, detail="Server error while processing media."
        )

    background_tasks.add_task(shutil.rmtree, temp_dir, True)
    return FileResponse(
        path=final_path,
        filename=os.path.basename(final_path),
        media_type="application/octet-stream",
    )
