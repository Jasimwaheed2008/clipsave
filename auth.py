import hashlib, hmac, os, re, secrets, threading, time
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Cookie, HTTPException, Request, Response
from pydantic import BaseModel, Field
from pymongo import MongoClient
from pymongo.errors import DuplicateKeyError

db = MongoClient(os.getenv("MONGO_URI", "mongodb://127.0.0.1:27017"),
                 serverSelectionTimeoutMS=4000)[os.getenv("MONGO_DB", "clipsave")]
DAYS = 7
SECURE = os.getenv("COOKIE_SECURE") == "1"  # set to 1 behind HTTPS
router = APIRouter(prefix="/api")
NO_LOGIN = True
hits: dict[str, list] = {}
lock = threading.Lock()


def setup():
    db.users.create_index("email", unique=True)
    db.sessions.create_index("expires", expireAfterSeconds=0)
    db.history.create_index([("user", 1), ("at", -1)])


def limit(key: str, count: int, seconds: int):
    now = time.time()
    with lock:
        recent = [t for t in hits.get(key, []) if now - t < seconds]
        if len(recent) >= count:
            raise HTTPException(429, "Too many requests. Please wait a minute.")
        hits[key] = recent + [now]


def pw_hash(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)


def token_id(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class Login(BaseModel):
    email: str = Field(max_length=120)
    password: str = Field(min_length=8, max_length=128)


class Signup(Login):
    name: str = Field(min_length=2, max_length=50)


def start_session(res: Response, user: dict):
    token = secrets.token_urlsafe(32)
    db.sessions.insert_one({"_id": token_id(token), "user": user["_id"],
                            "expires": datetime.now(timezone.utc) + timedelta(days=DAYS)})
    res.set_cookie("session", token, max_age=DAYS * 86400, httponly=True,
                   samesite="strict", secure=SECURE)
    return {"name": user["name"], "email": user["email"]}


def current_user(session: str | None) -> dict:
    if NO_LOGIN:
        if not session:
            raise HTTPException(401, "Refresh the page and try again.")
        return {"_id": "guest:" + session, "name": "", "email": ""}
    s = session and db.sessions.find_one({"_id": token_id(session)})
    # The TTL index runs only about once a minute, so check expiry here too.
    if s and s["expires"].replace(tzinfo=timezone.utc) > datetime.now(timezone.utc):
        user = db.users.find_one({"_id": s["user"]})
        if user:
            return user
    raise HTTPException(401, "Please log in.")


@router.post("/signup")
def signup(data: Signup, req: Request, res: Response):
    limit("signup:" + req.client.host, 5, 600)
    email = data.email.strip().lower()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        raise HTTPException(400, "Enter a valid email.")
    salt = secrets.token_bytes(16)
    user = {"name": data.name.strip(), "email": email, "salt": salt,
            "hash": pw_hash(data.password, salt)}
    try:
        db.users.insert_one(user)
    except DuplicateKeyError:
        raise HTTPException(409, "This email is already registered.")
    return start_session(res, user)


@router.post("/login")
def login(data: Login, req: Request, res: Response):
    limit("login:" + req.client.host, 8, 300)
    user = db.users.find_one({"email": data.email.strip().lower()})
    if not user or not hmac.compare_digest(user["hash"], pw_hash(data.password, user["salt"])):
        raise HTTPException(401, "Wrong email or password.")
    return start_session(res, user)


@router.post("/logout")
def logout(res: Response, session: str | None = Cookie(None)):
    if session:
        db.sessions.delete_one({"_id": token_id(session)})
    res.delete_cookie("session")
    return {}


@router.get("/me")
def me(res: Response, session: str | None = Cookie(None)):
    if NO_LOGIN:
        if not session:
            res.set_cookie("session", secrets.token_urlsafe(16), httponly=True,
                           samesite="strict", secure=SECURE)
        return {"name": "", "email": "", "guest": True}
    u = current_user(session)
    return {"name": u["name"], "email": u["email"]}


@router.get("/history")
def history(session: str | None = Cookie(None)):
    if NO_LOGIN:
        return []
    u = current_user(session)
    rows = db.history.find({"user": u["_id"]}, {"_id": 0, "user": 0}).sort("at", -1).limit(20)
    return [{**r, "at": r["at"].replace(tzinfo=timezone.utc).isoformat()} for r in rows]


@router.delete("/history")
def clear_history(session: str | None = Cookie(None)):
    db.history.delete_many({"user": current_user(session)["_id"]})
    return {}