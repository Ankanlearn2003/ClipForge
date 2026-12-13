# ClipForge

Multi-platform video and audio downloader (MP4/MP3) built with **FastAPI**, **yt-dlp**, **FFmpeg**, **Deno**, and **Docker**.

- **Frontend (GitHub Pages):** https://ankanlearn2003.github.io/ClipForge/
- **Backend API (Render):** https://clipforge-12qy.onrender.com

## Features
- Video metadata preview (thumbnail, uploader, duration, platform)
- Quality selector with automatic FFmpeg MP4 video + audio stream merging
- Audio-only MP3 (192 kbps) extraction
- SSRF domain/IP validation, IP rate limiting, 200 MB file cap, and automatic temp cleanup
- Support for Render Secret Files (`cookies.txt`) via writable per-request temp copies

## Run Locally
```bash
pip install -r requirements.txt
uvicorn main:app --reload
