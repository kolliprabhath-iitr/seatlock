import json
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path

import psycopg
import redis
from fastapi.staticfiles import StaticFiles
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel

DATABASE_URL = os.getenv(
    "DATABASE_URL", "postgresql://seatlock:seatlock@localhost:5432/seatlock"
)
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")
ADMIN_TOKEN = os.getenv("ADMIN_TOKEN")  # if set, /seed requires this secret

r = redis.from_url(REDIS_URL)


def get_conn():
    return psycopg.connect(DATABASE_URL)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # create tables on startup
    schema = (Path(__file__).parent / "schema.sql").read_text()
    with get_conn() as conn:
        conn.execute(schema)
        seat_count = conn.execute("SELECT COUNT(*) FROM seats").fetchone()[0]
    if seat_count == 0:
        reset_demo_data()  # first start on an empty database: create the demo seats
    yield


app = FastAPI(title="SeatLock", lifespan=lifespan)


class BookRequest(BaseModel):
    seat_id: int
    user_id: str

@app.api_route("/", methods=["GET", "HEAD"])
def hello():
    return {"message": "SeatLock is running"}


@app.get("/health")
def health():
    with get_conn() as conn:
        db_ok = conn.execute("SELECT 1").fetchone()[0] == 1
    return {"postgres": db_ok, "redis": r.ping()}


def reset_demo_data(rows: int = 10, cols: int = 10):
    """Reset everything and create one event with rows*cols seats."""
    with get_conn() as conn:
        conn.execute(
            "TRUNCATE bookings, bookings_v2, bookings_v3, seats, events RESTART IDENTITY CASCADE"
        )
        event_id = conn.execute(
            "INSERT INTO events (name) VALUES ('Demo Concert') RETURNING id"
        ).fetchone()[0]
        for i in range(rows):
            for j in range(1, cols + 1):
                label = f"{chr(65 + i)}{j}"
                conn.execute(
                    "INSERT INTO seats (event_id, label) VALUES (%s, %s)",
                    (event_id, label),
                )
    for pattern in ("hold:*", "idem:*"):  # also clear old holds and saved idempotency results
        for key in r.scan_iter(pattern):
            r.delete(key)
    return {"event_id": event_id, "seats_created": rows * cols}


@app.post("/seed")
def seed(rows: int = 10, cols: int = 10, x_admin_token: str | None = Header(default=None)):
    """Admin reset. Needs the X-Admin-Token header when ADMIN_TOKEN is set."""
    if ADMIN_TOKEN and x_admin_token != ADMIN_TOKEN:
        raise HTTPException(401, "Admin token required")
    return reset_demo_data(rows, cols)


@app.post("/demo/reset")
def demo_reset():
    """Public reset for the demo page, limited to once per minute."""
    if not r.set("demo:reset-cooldown", "1", nx=True, ex=60):
        wait = r.ttl("demo:reset-cooldown")
        raise HTTPException(429, f"Reset was used recently. Try again in {wait} seconds.")
    return reset_demo_data()


@app.get("/events/{event_id}/seats")
def list_seats(event_id: int):
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT id, label, status FROM seats WHERE event_id = %s ORDER BY id",
            (event_id,),
        ).fetchall()
    holders = r.mget([f"hold:{seat_id}" for seat_id, _, _ in rows]) if rows else []
    seats = []
    for (seat_id, label, status), holder in zip(rows, holders):
        item = {"id": seat_id, "label": label, "status": status, "held_by": None}
        if status == "available" and holder is not None:
            item["status"] = "held"
            item["held_by"] = holder.decode()
        seats.append(item)
    return seats


@app.post("/v1/book")
def book_naive(req: BookRequest):
    """V1: NAIVE. Check, then update. Has a race condition on purpose."""
    with get_conn() as conn:
        row = conn.execute(
            "SELECT status FROM seats WHERE id = %s", (req.seat_id,)
        ).fetchone()
        if row is None:
            raise HTTPException(404, "Seat not found")
        if row[0] != "available":
            raise HTTPException(409, "Seat already booked")

        time.sleep(0.05)  # simulates real work (payment check etc.) and widens the race window

        conn.execute("UPDATE seats SET status = 'booked' WHERE id = %s", (req.seat_id,))
        conn.execute(
            "INSERT INTO bookings (seat_id, user_id) VALUES (%s, %s)",
            (req.seat_id, req.user_id),
        )
    return {"booked": True, "seat_id": req.seat_id, "user_id": req.user_id}


@app.get("/seats/{seat_id}/bookings")
def seat_bookings(seat_id: int, version: str = "v1"):
    """How many bookings exist for one seat. Should never be more than 1."""
    tables = {"v1": "bookings", "v2": "bookings_v2", "v3": "bookings_v3"}
    table = tables.get(version, "bookings")
    with get_conn() as conn:
        count = conn.execute(
            f"SELECT COUNT(*) FROM {table} WHERE seat_id = %s", (seat_id,)
        ).fetchone()[0]
    return {"seat_id": seat_id, "bookings": count}


@app.post("/v2/book")
def book_locked(req: BookRequest):
    """V2: row lock + unique constraint. Safe under concurrency."""
    try:
        with get_conn() as conn:  # one transaction: commits when the block ends
            row = conn.execute(
                "SELECT status FROM seats WHERE id = %s FOR UPDATE", (req.seat_id,)
            ).fetchone()
            if row is None:
                raise HTTPException(404, "Seat not found")
            if row[0] != "available":
                raise HTTPException(409, "Seat already booked")

            time.sleep(0.05)  # same simulated work as V1, for a fair comparison

            conn.execute(
                "UPDATE seats SET status = 'booked' WHERE id = %s", (req.seat_id,)
            )
            conn.execute(
                "INSERT INTO bookings_v2 (seat_id, user_id) VALUES (%s, %s)",
                (req.seat_id, req.user_id),
            )
    except psycopg.errors.UniqueViolation:
        raise HTTPException(409, "Seat already booked")
    return {"booked": True, "seat_id": req.seat_id, "user_id": req.user_id}


HOLD_TTL = 300  # seconds a seat stays held

# Delete the hold only if it still belongs to this user (done atomically inside Redis)
RELEASE_LUA = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
  return redis.call('DEL', KEYS[1])
else
  return 0
end
"""


@app.post("/v3/hold")
def hold_seat(req: BookRequest):
    """V3 step 1: reserve a seat temporarily in Redis."""
    with get_conn() as conn:
        row = conn.execute(
            "SELECT status FROM seats WHERE id = %s", (req.seat_id,)
        ).fetchone()
    if row is None:
        raise HTTPException(404, "Seat not found")
    if row[0] != "available":
        raise HTTPException(409, "Seat already booked")

    # SET ... NX EX: only set if the key does not exist, and expire automatically.
    # Redis runs this as one atomic command, so only one request can win.
    ok = r.set(f"hold:{req.seat_id}", req.user_id, nx=True, ex=HOLD_TTL)
    if not ok:
        raise HTTPException(409, "Seat is held by someone else")
    return {"held": True, "seat_id": req.seat_id, "expires_in_seconds": HOLD_TTL}


IDEM_PROCESSING_TTL = 60      # a request that never finishes frees its key after 60s
IDEM_DONE_TTL = 86400         # keep finished results for 24 hours


def confirm_logic(req: BookRequest) -> dict:
    """The actual booking work. Raises HTTPException on failure."""
    key = f"hold:{req.seat_id}"
    holder = r.get(key)
    if holder is None or holder.decode() != req.user_id:
        raise HTTPException(409, "No valid hold for this user (expired or held by someone else)")

    try:
        with get_conn() as conn:
            row = conn.execute(
                "SELECT status FROM seats WHERE id = %s FOR UPDATE", (req.seat_id,)
            ).fetchone()
            if row is None:
                raise HTTPException(404, "Seat not found")
            if row[0] != "available":
                raise HTTPException(409, "Seat already booked")

            conn.execute(
                "UPDATE seats SET status = 'booked' WHERE id = %s", (req.seat_id,)
            )
            conn.execute(
                "INSERT INTO bookings_v3 (seat_id, user_id) VALUES (%s, %s)",
                (req.seat_id, req.user_id),
            )
    except psycopg.errors.UniqueViolation:
        raise HTTPException(409, "Seat already booked")

    r.eval(RELEASE_LUA, 1, key, req.user_id)  # release the hold
    return {"booked": True, "seat_id": req.seat_id, "user_id": req.user_id}


@app.post("/v3/confirm")
def confirm_booking(
    req: BookRequest,
    idempotency_key: str | None = Header(default=None),
):
    """V3 step 2: confirm a hold. Safe to retry when an Idempotency-Key header is sent."""
    if idempotency_key is None:
        return confirm_logic(req)

    # The key is scoped to this user and seat, so one key cannot affect other bookings.
    ikey = f"idem:{req.user_id}:{req.seat_id}:{idempotency_key}"

    # Claim the key atomically. Only one request can claim it.
    claimed = r.set(ikey, json.dumps({"state": "processing"}), nx=True, ex=IDEM_PROCESSING_TTL)
    if not claimed:
        saved = json.loads(r.get(ikey) or "{}")
        if saved.get("state") == "done":
            # Same request again: return the original response, do not book again.
            return JSONResponse(saved["body"], headers={"Idempotent-Replay": "true"})
        raise HTTPException(409, "A request with this key is still being processed")

    try:
        body = confirm_logic(req)
    except Exception:
        r.delete(ikey)  # failures are not saved, so a retry can run again safely
        raise

    r.set(ikey, json.dumps({"state": "done", "body": body}), ex=IDEM_DONE_TTL)
    return body

@app.post("/v3/release")
def release_hold(req: BookRequest):
    """Cancel a hold. Only the user who holds the seat can release it."""
    released = r.eval(RELEASE_LUA, 1, f"hold:{req.seat_id}", req.user_id)
    if not released:
        raise HTTPException(409, "You do not hold this seat")
    return {"released": True, "seat_id": req.seat_id}

app.mount(
    "/ui",
    StaticFiles(directory=Path(__file__).parent / "static", html=True),
    name="ui",
)