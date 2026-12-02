# SeatLock

A ticket-booking backend built to stay correct under heavy concurrent load.
I built it in versions: first a naive one that breaks, then progressively safer ones, and I load-tested each one with simultaneous requests for the same seat.

**Live demo:** https://seatlock-lpa5.onrender.com/ui/
(Hosted on a free plan, so the very first load after a long idle period can take up to a minute.)

**Stack:** Python, FastAPI, PostgreSQL (Neon), Redis (Upstash), Docker Compose, Render

<!-- After recording a demo, add it here: ![demo](docs/demo.gif) -->

## Architecture

```mermaid
flowchart LR
    U[Browser: seat grid] -->|hold / confirm| A[FastAPI app]
    A -->|SET NX EX: temporary seat hold| R[(Redis)]
    A -->|transaction + FOR UPDATE + unique constraint| P[(PostgreSQL)]
```

Redis decides who holds a seat for a few minutes. PostgreSQL is the source of truth for confirmed bookings.

## Run locally

```
docker compose up --build
```

Then open http://localhost:8000/ui, and run the tests:

```
pip install httpx redis
python tests/race_test.py /v1/book 500
python tests/race_test.py /v2/book 500
python tests/race_test.py /v3 500
python tests/edge_cases.py
python tests/idempotency_test.py
```

## Benchmarks (500 concurrent requests for the same seat)

| Version | Run | Success (200) | Bookings in DB | Time | Result |
|---|---|---|---|---|---|
| V1 naive | 1 | 3 | 3 | 3.36s | Double booking |
| V1 naive | 2 | 6 | 6 | 3.60s | Double booking |
| V1 naive | 3 | 4 | 4 | 3.83s | Double booking |
| V1 naive | 4 | 8 | 8 | 3.74s | Double booking |
| V2 row lock + unique constraint | 1 | 1 | 1 | 3.83s | Correct |
| V2 row lock + unique constraint | 2 | 1 | 1 | 3.95s | Correct |
| V2 row lock + unique constraint | 3 | 1 | 1 | 3.95s | Correct |
| V3 Redis hold + confirm | 1 | 1 | 1 | 4.29s | Correct |
| V3 Redis hold + confirm | 2 | 1 | 1 | 4.40s | Correct |

The seat should be booked exactly once. V1 fails every time. V2 and V3 are correct every time. V3 is slightly slower because it adds a Redis step, and in return it gives a realistic hold-then-pay flow.

### Live deployment check

I also ran the V3 test against the deployed app (Render + Neon + Upstash), with 100 concurrent requests from my laptop:

| Version | Requests | Success (200) | Bookings in DB | Time | Result |
|---|---|---|---|---|---|
| V3 Redis hold + confirm (live) | 100 | 1 | 1 | 7.57s | Correct |

Throughput is lower than the local runs because the app is on a free plan with a small instance, and the requests cross the internet. The V1 double-booking bug did not reproduce on the live site, because the free instance handles requests slowly enough that they rarely overlap. Race conditions depend on timing, so the local runs, where 500 requests hit the server almost at once, are the reliable proof of the bug.


## Why V1 fails

Each request reads the seat status, does a short piece of work, then writes "booked". Many requests read "available" before any of them has written, so several succeed for the same seat. The check and the update are two separate steps, so they are not atomic.

## Why V2 works

V2 fixes this in two layers.

1. **Row lock.** The booking runs in one database transaction that starts with `SELECT ... FOR UPDATE`. This locks the seat row. If a second request arrives for the same seat, it waits until the first transaction commits. It then reads the row again, sees "booked", and returns 409.
2. **Unique constraint.** The `bookings_v2` table has a `UNIQUE` constraint on `seat_id`. Even if the locking code had a bug, the database itself would refuse a second booking for the same seat.

## How V3 works

V3 splits booking into two steps, as a real ticketing site does.

1. **Hold:** `POST /v3/hold` runs a Redis `SET ... NX EX 300`. This sets a key for the seat only if no key exists, and the key expires after 5 minutes. Redis runs the command atomically, so with 500 simultaneous requests exactly one wins the hold and the rest get a 409.
2. **Confirm:** `POST /v3/confirm` checks that the hold belongs to the same user, then books the seat in a Postgres transaction with `FOR UPDATE` and a unique constraint, exactly as in V2. The hold is then released.
3. **Release:** `POST /v3/release` lets the user who holds a seat give it up before it expires. It uses the same safe-delete Lua script, so nobody can release someone else's hold.

If a user holds a seat and never confirms, Redis deletes the hold after 5 minutes and the seat becomes available again.

## Design decisions

- **Why two layers (Redis and Postgres)?** Redis decides who holds the seat. Postgres is the source of truth and guarantees correctness even if a hold expires early or Redis fails.
- **Why Redis for holds?** Holds are short-lived and frequent, which suits Redis's atomic commands and automatic expiry.
- **Why a transaction?** The seat update and the booking insert must succeed or fail together. If the insert fails, the seat update is rolled back.
- **Releasing a hold safely:** The release uses a small Lua script that deletes the key only if it still belongs to the same user. Without that check, a slow request could delete another user's newer hold.
- **If a hold expires during confirm:** The row lock and unique constraint still make a double booking impossible. The hold reduces conflicts, and the database guarantees correctness.
- **Trade-off:** Requests for the same seat queue up behind the lock. Requests for different seats do not block each other, so normal traffic stays fast.

## Idempotency keys

In real systems a request can time out after the server has already processed it, and the client will retry. Without protection, a retry could book twice, or show the user an error for a booking that actually succeeded.

`POST /v3/confirm` accepts an `Idempotency-Key` header.

1. The first request claims the key in Redis with `SET ... NX`, which is atomic, so only one request can claim it.
2. When the booking finishes, the response is saved under the key for 24 hours.
3. A retry with the same key gets the saved response back, with an `Idempotent-Replay: true` header, and no second booking is made.
4. If a request with the same key is still running, the retry gets a 409 instead of running twice.
5. Failed requests are not saved, so the client can safely try again.

The key is scoped to the user and the seat. While a request is in progress the key expires after 60 seconds, so a crashed server cannot block a key forever.

## Frontend

A small seat-selection page is served by the same FastAPI app at `/ui`. It is plain HTML and JavaScript with no build step.

- Click an available seat to hold it. A panel under the grid then lets you **confirm the booking** or **cancel the hold**.
- Seat colours show available, held by someone else, held by you, and booked.
- The page refreshes every 5 seconds (and pauses when the tab is hidden), so a second browser window shows changes made by another user.
- Each confirm request sends a random `Idempotency-Key`, so a retried request cannot book twice.

## Edge case tests

`tests/edge_cases.py` checks the situations a happy-path demo would miss:

- Confirming a seat without holding it first is rejected
- Another user cannot hold or confirm a seat that someone else holds
- Confirming the same booking twice is rejected
- Holding an already booked seat is rejected
- After a hold expires, the original user can no longer confirm, and another user can take the seat
- 100 users booking 100 different seats at the same time all succeed, which shows the lock only affects requests for the same seat

`tests/idempotency_test.py` checks that a retry returns the original response, that only one booking exists, that a retry without a key is rejected, and that 20 simultaneous requests with the same key create exactly one booking.

## Deployment and security notes

- Deployed on Render (app), Neon (PostgreSQL) and Upstash (Redis), all on free plans.
- Connection strings and secrets are environment variables and are not stored in the repo.
- The admin reset endpoint `/seed` requires a secret token. The public "Reset demo" button uses `/demo/reset`, which has a one-minute cooldown.
- On startup, the app creates the tables and, if the database is empty, the demo seats.

## What I would add next

- User login and per-user permissions
- Rate limiting on the public endpoints
- WebSockets for instant seat updates instead of polling
- Metrics and monitoring for lock wait times
- Payment step between hold and confirm