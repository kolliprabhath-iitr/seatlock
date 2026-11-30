# SeatLock

A ticket-booking backend built to stay correct under heavy concurrent load.
I built it in three versions: first a naive one that breaks, then progressively safer ones, and I load-tested each one with 500 simultaneous requests for the same seat.

**Stack:** Python, FastAPI, PostgreSQL, Redis, Docker Compose

## Run locally

```
docker compose up --build
```

Then open http://localhost:8000/docs, call `POST /seed`, and run the load test:

```
pip install httpx
python tests/race_test.py /v1/book 500
python tests/race_test.py /v2/book 500
```

## Benchmarks (500 concurrent requests for the same seat)

| Version | Run | Success (200) | Bookings in DB | Time | Result |
|---|---|---|---|---|---|
| V1 naive (check, then update) | 1 | 3 | 3 | 3.36s | Double booking |
| V1 naive | 2 | 6 | 6 | 3.60s | Double booking |
| V1 naive | 3 | 4 | 4 | 3.83s | Double booking |
| V2 row lock + unique constraint | 1 | 1 | 1 | 3.83s | Correct |
| V2 row lock + unique constraint | 2 | 1 | 1 | 3.95s | Correct |
| V3 Redis hold + idempotency | - | - | - | - | coming next |

The seat should be booked exactly once. V1 fails every time. V2 is correct every time, at about the same speed.

## Why V1 fails

Each request reads the seat status, does a short piece of work, then writes "booked". Many requests read "available" before any of them has written, so several succeed for the same seat. The check and the update are two separate steps, so they are not atomic.

## Why V2 works

V2 fixes this in two layers.

1. **Row lock.** The booking runs in one database transaction that starts with `SELECT ... FOR UPDATE`. This locks the seat row. If a second request arrives for the same seat, it waits until the first transaction commits. It then reads the row again, sees "booked", and returns 409.
2. **Unique constraint.** The `bookings_v2` table has a `UNIQUE` constraint on `seat_id`. Even if the locking code had a bug, the database itself would refuse a second booking for the same seat.

## Design decisions

- **Why two layers?** The lock is the main protection. The constraint is a safety net that does not depend on my application code being perfect.
- **Why a transaction?** The seat update and the booking insert must succeed or fail together. If the insert fails, the seat update is rolled back.
- **Trade-off:** Requests for the same seat queue up behind the lock. Requests for different seats do not block each other, so normal traffic stays fast.
- **What this version does not cover:** a seat is only reserved at the moment of booking. A real user needs time to pay, so V3 adds temporary seat holds with expiry in Redis, and idempotency keys so a retried request cannot book twice.