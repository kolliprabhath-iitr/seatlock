# SeatLock

A ticket-booking backend built to stay correct under heavy concurrent load.
I built it in three versions: first a naive one that breaks, then two progressively safer ones, and I load-tested each.

**Stack:** Python, FastAPI, PostgreSQL, Redis, Docker Compose

## Run locally

```
docker compose up --build
```

Then open http://localhost:8000/docs, call `POST /seed`, and run the load test:

```
pip install httpx
python tests/race_test.py /v1/book 500
```

## Benchmarks (500 concurrent requests for the same seat)

| Version | Run | Success (200) | Bookings in DB | Result |
|---|---|---|---|---|
| V1 naive (check, then update) | 1 | 3 | 3 | Double booking |
| V1 naive | 2 | 6 | 6 | Double booking |
| V1 naive | 3 | 4 | 4 | Double booking |
| V2 DB lock | - | - | - | coming next |
| V3 Redis hold + idempotency | - | - | - | coming next |

### Why V1 fails

Each request reads the seat status, waits briefly, then writes "booked". Many requests read "available" before any of them writes, so several succeed for the same seat. The check and the update are not one atomic step.