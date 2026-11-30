import os

import psycopg
import redis
from fastapi import FastAPI

app = FastAPI(title="SeatLock")

DATABASE_URL = os.getenv(
    "DATABASE_URL", "postgresql://seatlock:seatlock@localhost:5432/seatlock"
)
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")

r = redis.from_url(REDIS_URL)


@app.get("/")
def hello():
    return {"message": "SeatLock is running"}


@app.get("/health")
def health():
    with psycopg.connect(DATABASE_URL) as conn:
        db_ok = conn.execute("SELECT 1").fetchone()[0] == 1
    return {"postgres": db_ok, "redis": r.ping()}