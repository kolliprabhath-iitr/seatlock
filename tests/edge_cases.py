import asyncio
import time

import httpx
import redis

BASE = "http://localhost:8000"
rd = redis.from_url("redis://localhost:6379/0")

passed = 0
failed = 0


def check(name, condition, detail=""):
    global passed, failed
    if condition:
        passed += 1
        print(f"PASS  {name}")
    else:
        failed += 1
        print(f"FAIL  {name}  {detail}")


async def main():
    async with httpx.AsyncClient(timeout=60) as c:

        async def post(path, seat, user):
            r = await c.post(f"{BASE}{path}", json={"seat_id": seat, "user_id": user})
            return r.status_code

        await c.post(f"{BASE}/seed")

        # 1. Confirm without ever holding
        check("confirm without a hold is rejected",
              await post("/v3/confirm", 1, "alice") == 409)

        # 2. Normal flow and wrong-user cases on seat 2
        check("alice can hold seat 2", await post("/v3/hold", 2, "alice") == 200)
        check("bob cannot hold a seat alice holds", await post("/v3/hold", 2, "bob") == 409)
        check("bob cannot confirm alice's hold", await post("/v3/confirm", 2, "bob") == 409)
        check("alice can confirm her own hold", await post("/v3/confirm", 2, "alice") == 200)
        check("confirming twice is rejected", await post("/v3/confirm", 2, "alice") == 409)
        check("holding an already booked seat is rejected", await post("/v3/hold", 2, "bob") == 409)

        # 3. Hold expiry (we shorten the TTL to 1 second to avoid waiting 5 minutes)
        check("alice can hold seat 3", await post("/v3/hold", 3, "alice") == 200)
        rd.expire("hold:3", 1)
        await asyncio.sleep(2)
        check("confirm after the hold expired is rejected", await post("/v3/confirm", 3, "alice") == 409)
        check("bob can hold seat 3 after expiry", await post("/v3/hold", 3, "bob") == 200)
        # 3b. Cancelling a hold
        check("alice can hold seat 4", await post("/v3/hold", 4, "alice") == 200)
        check("bob cannot release alice's hold", await post("/v3/release", 4, "bob") == 409)
        check("alice can release her own hold", await post("/v3/release", 4, "alice") == 200)
        check("releasing again is rejected", await post("/v3/release", 4, "alice") == 409)
        check("bob can hold seat 4 after the release", await post("/v3/hold", 4, "bob") == 200)

        # 4. Different seats at the same time should not block each other
        await c.post(f"{BASE}/seed")  # reset: 100 seats

        async def book_own_seat(i):
            h = await post("/v3/hold", i, f"user{i}")
            if h != 200:
                return h
            return await post("/v3/confirm", i, f"user{i}")

        start = time.perf_counter()
        codes = await asyncio.gather(*(book_own_seat(i) for i in range(1, 101)))
        elapsed = time.perf_counter() - start
        check("100 users booking 100 different seats all succeed",
              codes.count(200) == 100, f"(got {codes.count(200)} successes)")
        print(f"      100 different seats took {elapsed:.2f}s")

    print(f"\n{passed} passed, {failed} failed")


asyncio.run(main())