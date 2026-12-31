import hashlib
import hmac
import json
import os
import secrets
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from sqlalchemy import (
    Column,
    Float,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    create_engine,
    delete,
    func,
    select,
    update,
    event,
)
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError


# ============================================================
# PATHS AND CONFIGURATION
# ============================================================

ROOT = Path(__file__).resolve().parents[2]
FRONTEND_DIR = ROOT / "frontend"
EVIDENCE_DIR = ROOT / "challenge_data" / "evidence"
ORGANIZER_CONFIG = ROOT / "organizer" / "secret_config.json"

ENVIRONMENT = os.getenv("ENVIRONMENT", "development").lower()
IS_PRODUCTION = ENVIRONMENT == "production"

DATABASE_URL = os.getenv("DATABASE_URL", "").strip()

# Normalize PostgreSQL URLs for Psycopg 3.
if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = DATABASE_URL.replace(
        "postgres://", "postgresql+psycopg://", 1
    )
elif DATABASE_URL.startswith("postgresql://"):
    DATABASE_URL = DATABASE_URL.replace(
        "postgresql://", "postgresql+psycopg://", 1
    )

if IS_PRODUCTION:
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL must be configured in production.")
    if not DATABASE_URL.startswith("postgresql+psycopg://"):
        raise RuntimeError(
            "Production requires PostgreSQL using the psycopg driver."
        )
    if not os.getenv("CTF_FLAG", "").strip():
        raise RuntimeError("CTF_FLAG must be configured in production.")

# SQLite is permitted only for local development.
if not DATABASE_URL:
    DATABASE_URL = (
        "sqlite:///"
        + str(ROOT / "backend" / "last_pixel.db").replace("\\", "/")
    )

COOKIE_NAME = "last_pixel_session"
COOKIE_SECURE = os.getenv(
    "COOKIE_SECURE", "true" if IS_PRODUCTION else "false"
).lower() == "true"
COOKIE_MAX_AGE = 60 * 60 * 24 * 2

BASE_POINTS = 500
MAX_FLAG_LENGTH = 200
RATE_LIMIT_ATTEMPTS = 10
RATE_LIMIT_WINDOW_SECONDS = 300

ALLOWED_EVIDENCE = {
    "IMG_001.png",
    "AUDIO_002.wav",
    "CCTV_003.mp4",
}

# In the combined deployment, frontend and API share one origin.
DEFAULT_ORIGINS = ["http://127.0.0.1:8001", "http://localhost:8001"]
FRONTEND_ORIGINS = [
    origin.strip().rstrip("/")
    for origin in os.getenv(
        "FRONTEND_ORIGINS", ",".join(DEFAULT_ORIGINS)
    ).split(",")
    if origin.strip()
]

if not FRONTEND_ORIGINS:
    raise RuntimeError("At least one FRONTEND_ORIGINS value is required.")

if IS_PRODUCTION:
    if not COOKIE_SECURE:
        raise RuntimeError("COOKIE_SECURE must be true in production.")
    if any(not origin.startswith("https://") for origin in FRONTEND_ORIGINS):
        raise RuntimeError(
            "Production FRONTEND_ORIGINS must use HTTPS."
        )

if not FRONTEND_DIR.is_dir():
    raise RuntimeError(f"Frontend directory not found: {FRONTEND_DIR}")
if not (FRONTEND_DIR / "index.html").is_file():
    raise RuntimeError("frontend/index.html is missing.")


# ============================================================
# DATABASE
# ============================================================

engine_options = {"pool_pre_ping": True}

if DATABASE_URL.startswith("sqlite:"):
    engine_options["connect_args"] = {
        "check_same_thread": False,
        "timeout": 30,
    }

engine: Engine = create_engine(DATABASE_URL, **engine_options)

if DATABASE_URL.startswith("sqlite:"):

    @event.listens_for(engine, "connect")
    def configure_sqlite(dbapi_connection, connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=30000")
        cursor.close()


metadata = MetaData()

participants = Table(
    "participants",
    metadata,
    Column("session_hash", String(64), primary_key=True),
    Column("created_at", Float, nullable=False),
    Column("solved", Integer, nullable=False, default=0),
    Column("solved_at", Float, nullable=True),
    Column("points", Integer, nullable=False, default=BASE_POINTS),
)

submission_attempts = Table(
    "submission_attempts",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column(
        "session_hash",
        String(64),
        ForeignKey("participants.session_hash", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("created_at", Float, nullable=False),
)

Index(
    "idx_submission_attempts_session_time",
    submission_attempts.c.session_hash,
    submission_attempts.c.created_at,
)

metadata.create_all(engine)


# ============================================================
# APPLICATION
# ============================================================

app = FastAPI(
    title="THE LAST PIXEL - COOKIES CTF 2027",
    version="2.1.0",
    description="Operation NIGHTFALL challenge frontend and backend",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=FRONTEND_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type"],
)


class SubmitRequest(BaseModel):
    flag: str = Field(min_length=1, max_length=MAX_FLAG_LENGTH)


# ============================================================
# SECRET MANAGEMENT
# ============================================================

def get_flag():
    value = os.getenv("CTF_FLAG", "").strip()
    if value:
        return value

    # Local development fallback only.
    if not IS_PRODUCTION and ORGANIZER_CONFIG.is_file():
        try:
            config = json.loads(
                ORGANIZER_CONFIG.read_text(encoding="utf-8")
            )
            value = str(config["flag"]).strip()
            if value:
                return value
        except (OSError, ValueError, KeyError, TypeError):
            raise RuntimeError(
                "Organizer flag configuration is invalid."
            )

    raise RuntimeError("CTF_FLAG environment variable is not configured.")


# ============================================================
# SESSION MANAGEMENT
# ============================================================

def hash_session(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def get_or_create_session(request: Request, response: Response) -> str:
    token = request.cookies.get(COOKIE_NAME)

    if token and len(token) <= 128:
        session_hash = hash_session(token)
        with engine.connect() as db:
            row = db.execute(
                select(participants.c.session_hash).where(
                    participants.c.session_hash == session_hash
                )
            ).first()
        if row:
            return session_hash

    token = secrets.token_urlsafe(32)
    session_hash = hash_session(token)

    with engine.begin() as db:
        db.execute(
            participants.insert().values(
                session_hash=session_hash,
                created_at=time.time(),
                solved=0,
                solved_at=None,
                points=BASE_POINTS,
            )
        )

    response.set_cookie(
        key=COOKIE_NAME,
        value=token,
        httponly=True,
        secure=COOKIE_SECURE,
        samesite="lax",
        max_age=COOKIE_MAX_AGE,
        path="/",
    )
    return session_hash


def participant_row(session_hash: str):
    with engine.connect() as db:
        row = db.execute(
            select(participants).where(
                participants.c.session_hash == session_hash
            )
        ).mappings().first()

    if not row:
        raise HTTPException(
            status_code=401,
            detail="Participant session not found.",
        )
    return row


# ============================================================
# ORIGIN / CSRF PROTECTION
# ============================================================

def require_same_origin(request: Request):
    origin = request.headers.get("origin", "").rstrip("/")
    if not origin:
        raise HTTPException(
            status_code=403,
            detail="Origin header is required.",
        )
    if origin not in FRONTEND_ORIGINS:
        raise HTTPException(
            status_code=403,
            detail="Origin not allowed.",
        )


# ============================================================
# RATE LIMITING
# ============================================================

def register_submission_attempt(session_hash: str):
    now = time.time()
    cutoff = now - RATE_LIMIT_WINDOW_SECONDS

    with engine.begin() as db:
        participant = db.execute(
            select(participants)
            .where(participants.c.session_hash == session_hash)
            .with_for_update()
        ).mappings().first()

        if not participant:
            raise HTTPException(
                status_code=401,
                detail="Participant session not found.",
            )
        if participant["solved"]:
            return

        db.execute(
            delete(submission_attempts).where(
                submission_attempts.c.session_hash == session_hash,
                submission_attempts.c.created_at < cutoff,
            )
        )

        attempts = db.execute(
            select(func.count(submission_attempts.c.id)).where(
                submission_attempts.c.session_hash == session_hash,
                submission_attempts.c.created_at >= cutoff,
            )
        ).scalar_one()

        if attempts >= RATE_LIMIT_ATTEMPTS:
            oldest = db.execute(
                select(func.min(submission_attempts.c.created_at)).where(
                    submission_attempts.c.session_hash == session_hash,
                    submission_attempts.c.created_at >= cutoff,
                )
            ).scalar_one()

            retry_after = max(
                1,
                int(oldest + RATE_LIMIT_WINDOW_SECONDS - now) + 1,
            )
            raise HTTPException(
                status_code=429,
                detail=(
                    "Too many submission attempts. "
                    "Please wait before trying again."
                ),
                headers={"Retry-After": str(retry_after)},
            )

        db.execute(
            submission_attempts.insert().values(
                session_hash=session_hash,
                created_at=now,
            )
        )


# ============================================================
# FRONTEND ROUTE
# ============================================================

@app.get("/", include_in_schema=False)
def frontend_home():
    return FileResponse(
        FRONTEND_DIR / "index.html",
        media_type="text/html",
        headers={"Cache-Control": "no-cache"},
    )


# ============================================================
# API ROUTES — EXISTING ENDPOINTS PRESERVED
# ============================================================

@app.get("/health")
def health():
    try:
        with engine.connect() as db:
            db.execute(select(1)).first()
        return {
            "status": "healthy",
            "database": "connected",
            "challenge": "THE LAST PIXEL",
        }
    except SQLAlchemyError:
        raise HTTPException(
            status_code=503,
            detail="Database connection unavailable.",
        )


@app.get("/api/challenge")
def challenge():
    return {
        "title": "THE LAST PIXEL",
        "event": "COOKIES CTF 2027",
        "challenge_id": "STG-HD-001",
        "category": "Steganography / Digital Forensics",
        "difficulty": "EXPERT",
        "points": BASE_POINTS,
        "author": "Sahil Kanawade",
        "operation": "NIGHTFALL",
        "case_reference": "NX-PLANT-07/IR-2049",
        "description": (
            "Investigate three recovered digital evidence files, "
            "identify concealed information, and reconstruct "
            "the protected intelligence transmission."
        ),
        "evidence": sorted(ALLOWED_EVIDENCE),
    }


@app.get("/api/evidence")
def evidence_list():
    files = []
    for filename in sorted(ALLOWED_EVIDENCE):
        path = EVIDENCE_DIR / filename
        if path.is_file():
            files.append(
                {
                    "filename": filename,
                    "size_bytes": path.stat().st_size,
                    "download": f"/api/evidence/{filename}",
                }
            )
    return {"evidence": files, "count": len(files)}


@app.get("/api/evidence/{filename}")
def download_evidence(filename: str):
    if filename not in ALLOWED_EVIDENCE:
        raise HTTPException(status_code=404, detail="Evidence not found.")

    path = EVIDENCE_DIR / filename
    if not path.is_file():
        raise HTTPException(
            status_code=404,
            detail="Evidence file is unavailable.",
        )

    return FileResponse(
        path=path,
        filename=filename,
        headers={
            "Cache-Control": "public, max-age=3600",
            "X-Content-Type-Options": "nosniff",
        },
    )


@app.get("/api/progress")
def progress(request: Request, response: Response):
    session_hash = get_or_create_session(request, response)
    row = participant_row(session_hash)
    return {
        "solved": bool(row["solved"]),
        "points": row["points"],
        "maximum_points": BASE_POINTS,
    }


@app.post("/api/submit")
def submit_flag(
    body: SubmitRequest,
    request: Request,
    response: Response,
):
    require_same_origin(request)
    session_hash = get_or_create_session(request, response)
    row = participant_row(session_hash)

    if row["solved"]:
        return {
            "correct": True,
            "already_solved": True,
            "points": row["points"],
            "message": "Challenge already solved.",
        }

    register_submission_attempt(session_hash)
    submitted = body.flag.strip()

    if not submitted:
        raise HTTPException(
            status_code=400,
            detail="Flag cannot be empty.",
        )

    expected = get_flag()
    if not hmac.compare_digest(submitted, expected):
        return {
            "correct": False,
            "message": "Incorrect flag. Continue your investigation.",
        }

    with engine.begin() as db:
        result = db.execute(
            update(participants)
            .where(
                participants.c.session_hash == session_hash,
                participants.c.solved == 0,
            )
            .values(
                solved=1,
                solved_at=time.time(),
                points=BASE_POINTS,
            )
        )

        if result.rowcount == 0:
            current = db.execute(
                select(participants).where(
                    participants.c.session_hash == session_hash
                )
            ).mappings().first()

            if current and current["solved"]:
                return {
                    "correct": True,
                    "already_solved": True,
                    "points": current["points"],
                    "message": "Challenge already solved.",
                }

            raise HTTPException(
                status_code=409,
                detail="Unable to update participant progress.",
            )

    return {
        "correct": True,
        "already_solved": False,
        "points": BASE_POINTS,
        "message": "Transmission recovered. Investigation complete.",
    }


@app.get("/api/scoreboard")
def scoreboard():
    with engine.connect() as db:
        participants_count = db.execute(
            select(func.count()).select_from(participants)
        ).scalar_one()

        solved_count = db.execute(
            select(func.count()).select_from(participants).where(
                participants.c.solved == 1
            )
        ).scalar_one()

    return {
        "challenge": "THE LAST PIXEL",
        "participants": participants_count,
        "solved": solved_count,
        "status": "active",
    }


# Serve the remaining frontend assets (CSS, JS, favicon, etc.).
# Keep this mount after API routes so it cannot shadow API endpoints.
app.mount(
    "/",
    StaticFiles(directory=str(FRONTEND_DIR), html=False),
    name="frontend-assets",
)


# ============================================================
# SECURITY HEADERS
# ============================================================

@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)

    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Permissions-Policy"] = (
        "camera=(), microphone=(), geolocation=()"
    )
    response.headers["Cache-Control"] = "no-store"

    if IS_PRODUCTION:
        response.headers["Strict-Transport-Security"] = (
            "max-age=31536000"
        )

    return response
