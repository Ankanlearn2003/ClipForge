---
title: ClipForge
emoji: 🎬
colorFrom: indigo
colorTo: blue
sdk: docker
app_port: 7860
---

# ClipForge

Web-based media downloader built with **FastAPI**, **yt-dlp**, **FFmpeg**, and **Docker**.

## Features
- Video metadata preview (thumbnail, uploader, duration, platform)
- Resolution selector with automatic MP4 video+audio stream merging
- Audio-only MP3 (192 kbps) extraction
- SSRF domain/IP validation, IP rate limiting, 200 MB file cap, and automatic temp cleanup

## Run Locally
```bash
pip install -r requirements.txt
uvicorn main:app --reload
