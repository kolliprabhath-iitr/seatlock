import asyncio
import sys
import time

import httpx

import os
BASE = os.getenv("BASE", "http://localhost:8000")
ADMIN_HEADERS = {"x-admin-token": os.getenv("ADMIN_TOKEN", "")}

async def main(endpoint: str, n: int, seat_id: int):
    async with httpx.AsyncClient(timeout=60) as client:
        await client.post(f"{BASE}/seed", headers=ADMIN_HEADERS)  # reset: all seats available, no bookings
        async def one(i: int):
            body = {"seat_id": seat_id, "user_id": f"user{i}"}
            if "/v3" in endpoint:
                h = await client.post(f"{BASE}/v3/hold", json=body)
                if h.status_code != 200:
                    return h.status_code
                c = await client.post(f"{BASE}/v3/confirm", json=body)
                return c.status_code
            r = await client.post(f"{BASE}{endpoint}", json=body)
            return r.status_code

        start = time.perf_counter()
        codes = await asyncio.gather(*(one(i) for i in range(n)))
        elapsed = time.perf_counter() - start

        version = "v3" if "/v3" in endpoint else ("v2" if "/v2/" in endpoint else "v1")
        bookings = (
            await client.get(f"{BASE}/seats/{seat_id}/bookings", params={"version": version})
        ).json()["bookings"]

    print(f"endpoint        : {endpoint}")
    print(f"requests sent   : {n}")
    print(f"200 (success)   : {codes.count(200)}")
    print(f"409 (conflict)  : {codes.count(409)}")
    print(f"other           : {n - codes.count(200) - codes.count(409)}")
    print(f"bookings in DB  : {bookings}   <-- should be exactly 1")
    print(f"time            : {elapsed:.2f}s ({n / elapsed:.0f} req/s)")
    print("RESULT          :", "OK" if bookings == 1 else "DOUBLE BOOKING BUG")


if __name__ == "__main__":
    endpoint = sys.argv[1] if len(sys.argv) > 1 else "/v1/book"
    n = int(sys.argv[2]) if len(sys.argv) > 2 else 500
    asyncio.run(main(endpoint, n, seat_id=1))