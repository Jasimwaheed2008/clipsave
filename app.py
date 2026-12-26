import re, shutil, tempfile, threading, time, uuid
from pathlib import Path
from datetime import datetime, timezone
from urllib.parse import parse_qs, urljoin, urlparse
import os

import deno
import imageio_ffmpeg
import yt_dlp
from curl_cffi import requests as web
from fastapi import Cookie, FastAPI, HTTPException, Request
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.staticfiles import StaticFiles
from pymongo.errors import PyMongoError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from pydantic import BaseModel, Field

from auth import NO_LOGIN, SECURE, current_user, db, limit, router, setup

BASE = Path(__file__).parent
TMP = Path(tempfile.gettempdir()) / "clipsave"
FFMPEG = shutil.which("ffmpeg") or imageio_ffmpeg.get_ffmpeg_exe()
DOMAINS = ("youtube.com", "youtu.be", "tiktok.com", "facebook.com", "fb.watch", "fb.com", "instagram.com")
SITES = ["youtube.*", ".*tiktok.*", "facebook.*", "instagram.*"]
COOKIES = BASE / "cookies.txt"  # optional, only needed for login-required posts
MAX_GB = int(os.getenv("MAX_GB", "4"))
QUALITIES = {"360", "480", "720", "1080", "mp3"}
jobs: dict[str, dict] = {}
jobs_lock = threading.Lock()
# How many downloads run at once. Extra ones wait in a queue instead of failing.
slots = threading.Semaphore(int(os.getenv("MAX_JOBS", "3")))
ACTIVE = ("queued", "downloading", "processing")
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
HOSTS = os.getenv("ALLOWED_HOSTS", "127.0.0.1,localhost").split(",")
app.add_middleware(TrustedHostMiddleware,
                   allowed_hosts=[h.strip() for h in HOSTS] + ["*.vercel.app"])
app.include_router(router)
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")
shutil.rmtree(TMP, ignore_errors=True)
try:
    if not NO_LOGIN:  # testing without login needs no database
        setup()
except PyMongoError:
    print("MongoDB is not running. Start it, then restart this app.")
CSP = ("default-src 'self'; img-src 'self' https:; style-src 'self' https://fonts.googleapis.com; "
       "font-src https://fonts.gstatic.com; frame-ancestors 'none'; base-uri 'none'")


@app.middleware("http")
async def headers(req: Request, call_next):
    res = await call_next(req)
    res.headers.update({"Content-Security-Policy": CSP, "X-Content-Type-Options": "nosniff",
                        "Referrer-Policy": "no-referrer"})
    return res


@app.exception_handler(PyMongoError)
def db_down(req: Request, exc: PyMongoError):
    return JSONResponse({"detail": "Database unavailable. Is MongoDB running?"}, 503)


class Link(BaseModel):
    url: str = Field(max_length=300)


class Order(Link):
    quality: str = "720"


def allowed(url: str) -> bool:
    p = urlparse(url)
    return p.scheme in ("http", "https") and any(
        p.hostname == d or (p.hostname or "").endswith("." + d) for d in DOMAINS)


def check(url: str) -> str:
    url = url.strip()
    if not allowed(url):
        raise HTTPException(400, "Paste a YouTube, TikTok, Facebook or Instagram link.")
    p = urlparse(url)
    host = p.hostname or ""
    # A playlist or channel link would download hundreds of videos.
    if host == "youtube.com" or host.endswith(".youtube.com"):
        one = (p.path == "/watch" and parse_qs(p.query).get("v")) or re.match(r"/(shorts|live|embed)/[\w-]+", p.path)
        if not one:
            raise HTTPException(400, "Paste the link of one video, not a playlist or channel.")
    return url


def resolve(url: str) -> str:
    """Turn Facebook and Instagram share links into the real video link."""
    p = urlparse(url)
    if p.hostname not in ("fb.watch", "fb.com", "www.fb.com") and not p.path.startswith("/share/"):
        return url
    real = url
    try:
        for _ in range(5):
            r = web.get(real, allow_redirects=False, impersonate="chrome", timeout=15)
            target = r.headers.get("location")
            if not target:
                break
            target = urljoin(real, target)
            if urlparse(target).path.startswith("/login"):
                target = parse_qs(urlparse(target).query).get("next", [""])[0]
            if not allowed(target):  # never follow a redirect to another website
                break
            real = target
    except Exception:
        pass
    return real


def base_opts(folder: Path) -> dict:
    opts = {"quiet": True, "ffmpeg_location": FFMPEG, "noprogress": True, "noplaylist": True, "allowed_extractors": SITES, "socket_timeout": 30, "playlist_items": "1",
            "retries": 10, "fragment_retries": 10, "extractor_retries": 3,
            "js_runtimes": {"deno": {"path": deno.find_deno_bin()}}}
    if COOKIES.exists():
        # A private copy per request, so parallel downloads cannot damage the original.
        folder.mkdir(parents=True, exist_ok=True)
        opts["cookiefile"] = str(shutil.copy(COOKIES, folder / "cookies.tmp"))
    return opts


def reason(e: Exception) -> str:
    """Short message for the customer. The full error is printed in the server window."""
    low = str(e).lower()
    for words, message in (
        (("not a bot",), "YouTube is blocking this server right now. Please try again later."),
        (("requested format",), "This quality is not available. Choose another one."),
        (("private", "log in", "login", "sign in", "cookies", "registered users"),
         "This post needs a login or is private. Try a public video."),
        (("drm",), "This video is copy protected and cannot be downloaded."),
        (("429", "too many requests", "rate-limit"), "The site is busy. Wait a few minutes and try again."),
        (("unavailable", "not available", "removed", "404"),
         "This video was removed or is not available here."),
        (("no video", "no media"), "There is no video in this link."),
        (("403", "timed out", "connection"), "Connection problem. Please try again."),
        (("ffmpeg", "ffprobe"), "The server could not prepare this file. Try another quality."),
        (("no space",), "The server is out of storage. Please try again later."),
    ):
        if any(w in low for w in words):
            return message
    return "Could not download this video. Check the link or try again later."


@app.get("/")
def home(session: str | None = Cookie(None)):
    page = (BASE / "static" / "index.html").read_text(encoding="utf-8")
    footer = (BASE / "static" / "footer.html").read_text(encoding="utf-8")
    footer = footer.replace("{year}", str(datetime.now().year))
    res = HTMLResponse(page.replace("<!--footer-->", footer))
    if NO_LOGIN and not session:  # tells visitors apart, so each sees only their own download
        res.set_cookie("session", uuid.uuid4().hex, httponly=True, samesite="strict", secure=SECURE)
    return res


@app.post("/api/info")
def info(link: Link, req: Request, session: str | None = Cookie(None)):
    limit("info-ip:" + req.client.host, 30, 60)
    limit(f"info:{current_user(session)['_id']}", 20, 60)
    url = check(link.url)
    folder = TMP / ("info-" + uuid.uuid4().hex)
    try:
        with yt_dlp.YoutubeDL(base_opts(folder)) as y:
            d = y.extract_info(resolve(url), download=False)
        if d and "entries" in d:  # a post with several videos: use the first
            d = next((x for x in d["entries"] if x), None)
        if not d:
            raise ValueError("no video found")
    except Exception as e:
        print("Info failed:", url, e)
        raise HTTPException(400, reason(e))
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    # The short side of the picture is the "p" number, also for vertical videos.
    sizes = [min(f["height"], f.get("width") or f["height"])
             for f in d.get("formats") or [d] if f.get("height")]
    return {**{k: d.get(k) for k in ("title", "thumbnail", "uploader", "duration_string")},
            "max": max(sizes, default=None)}


def run(job_id: str, url: str, quality: str, user):
    job = jobs[job_id]
    folder = TMP / job_id

    def hook(d):
        if d["status"] == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate")
            job["status"] = "downloading"
            # Video and audio often arrive separately, so say which one this is.
            job["part"] = "audio" if (d.get("info_dict") or {}).get("vcodec") == "none" else "video"
            if total:
                job["percent"] = min(100, round(d.get("downloaded_bytes", 0) * 100 / total))
        elif d["status"] == "finished":
            job["status"] = "processing"

    with slots:
        try:
            job["status"] = "downloading"
            folder.mkdir(parents=True, exist_ok=True)
            opts = base_opts(folder) | {
                "outtmpl": str(folder / "%(title).60B [%(id).20B].%(ext)s"),
                "progress_hooks": [hook], "windowsfilenames": True, "concurrent_fragment_downloads": 4,
                "http_chunk_size": 10 * 1024**2, "max_filesize": MAX_GB * 1024**3}
            if quality == "mp3":
                opts["format"] = "bestaudio/best"
                opts["postprocessors"] = [{"key": "FFmpegExtractAudio", "preferredcodec": "mp3",
                                           "preferredquality": "192"}]
            else:
                yt = "youtu" in urlparse(url).hostname
                # A ready-made MP4 needs no merging, so it finishes sooner.
                opts["format"] = "bv*+ba/b" if yt else "b[ext=mp4]/bv*+ba/b"
                opts["format_sort"] = [f"res:{quality}", "vcodec:h264", "acodec:m4a"]
                opts["merge_output_format"] = "mp4"
            real = resolve(url)
            for attempt in range(3):
                try:
                    with yt_dlp.YoutubeDL(opts) as y:
                        y.download([real])
                    break
                except Exception as e:
                    print(f"Attempt {attempt + 1} failed:", url, e)
                    if attempt == 2:
                        raise
                    # Start clean and go slower: fresh links, one connection.
                    for f in folder.iterdir():
                        if f.name != "cookies.tmp":
                            f.unlink(missing_ok=True)
                    opts["concurrent_fragment_downloads"] = 1
                    job.update(status="downloading", percent=0)
                    time.sleep(3 * (attempt + 1))
            files = [f for f in folder.iterdir() if f.suffix not in (".part", ".ytdl", ".tmp")]
            if quality == "mp3":
                files = [f for f in files if f.suffix == ".mp3"]
            if not files:
                job.update(status="error", finished=time.time(),
                           error=f"No file was saved. It may be larger than {MAX_GB} GB.")
                return
            job["file"] = max(files, key=lambda f: f.stat().st_size)
            job.update(status="done", percent=100, finished=time.time())
        except Exception as e:
            print("Download failed:", url, e)
            job.update(status="error", error=reason(e), finished=time.time())
            return
    if NO_LOGIN:
        return
    try:
        db.history.insert_one({"user": user, "title": job["file"].stem, "url": url,
                               "quality": quality, "at": datetime.now(timezone.utc)})
    except PyMongoError as e:
        print("History not saved:", e)


def cleanup():
    """Delete downloads that finished more than one hour ago."""
    for key, job in list(jobs.items()):
        if job["status"] in ("done", "error") and time.time() - job.get("finished", time.time()) > 3600:
            shutil.rmtree(TMP / key, ignore_errors=True)
            jobs.pop(key, None)


@app.post("/api/download")
def download(order: Order, req: Request, session: str | None = Cookie(None)):
    limit("dl-ip:" + req.client.host, 30, 600)
    user = current_user(session)["_id"]
    limit(f"dl:{user}", 10, 600)
    url = check(order.url)
    if order.quality not in QUALITIES:
        raise HTTPException(400, "Unknown quality.")
    with jobs_lock:
        cleanup()
        for job_id, j in jobs.items():
            if j["user"] == user and j["status"] in ACTIVE:
                # Same request again (page refreshed, double tap): carry on with it.
                if (j["url"], j["quality"]) == (url, order.quality):
                    return {"id": job_id}
                raise HTTPException(429, "Your other download is still running. Please wait.")
        if sum(j["status"] in ACTIVE for j in jobs.values()) >= 30:
            raise HTTPException(429, "The server is very busy. Try again in a few minutes.")
        job_id = uuid.uuid4().hex
        jobs[job_id] = {"status": "queued", "percent": 0, "user": user, "url": url, "quality": order.quality}
        threading.Thread(target=run, args=(job_id, url, order.quality, user), daemon=True).start()
    return {"id": job_id}


def own_job(job_id: str, session: str | None) -> dict:
    user = current_user(session)["_id"]
    job = jobs.get(job_id)
    if not job or job["user"] != user:
        raise HTTPException(404, "Download not found.")
    return job


@app.get("/api/progress/{job_id}")
def progress(job_id: str, session: str | None = Cookie(None)):
    job = own_job(job_id, session)
    return {k: job.get(k) for k in ("status", "percent", "part", "error")}


@app.get("/api/file/{job_id}")
def file(job_id: str, session: str | None = Cookie(None)):
    job = own_job(job_id, session)
    if job["status"] != "done" or not job["file"].exists():
        raise HTTPException(404, "This file has expired. Download it again.")
    return FileResponse(job["file"], filename=job["file"].name)
