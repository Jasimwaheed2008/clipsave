# ClipSave
YouTube, TikTok, Facebook and Instagram downloader.
Requires Python 3.10+.

Windows: double-click start.bat.

Mac/Linux:
    python3 -m venv .venv && source .venv/bin/activate
    pip install -r requirements.txt
    uvicorn app:app --port 8000

Open http://127.0.0.1:8000
If downloads stop working, update: pip install -U "yt-dlp[default]"
Only download videos you own or have permission to save.

## Database
MongoDB is required. Install MongoDB Community Server (runs as a Windows service),
or set an Atlas connection string before starting:

    $env:MONGO_URI="mongodb+srv://USER:PASS@cluster/..."

For public hosting: use HTTPS, set COOKIE_SECURE=1 and ALLOWED_HOSTS=yourdomain.com.

## Login-required posts (optional)
Some Instagram, Facebook or age-restricted videos need a login. Export cookies.txt
(Netscape format) from a SPARE account and put it next to app.py. Every user of the
site can then download whatever that account can see, so never use your own account
and never share the file.

## Footer and settings
Footer: static/footer.html and static/footer.css.
MAX_JOBS (default 3) sets how many downloads run at once; others wait in a queue.
MAX_GB (default 4) sets the largest file.

## Hosting note
YouTube often blocks downloads from hosting/VPS servers ("not a bot" error).
The server window shows the full error for every failed download.
