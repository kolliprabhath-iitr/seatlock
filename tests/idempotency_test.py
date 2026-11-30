import asyncio

import httpx

BASE = "http://localhost:8000"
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

        async def hold(seat, user):
            return (await c.post(f"{BASE}/v3/hold", json={"seat_id": seat, "user_id": user})).status_code

        async def confirm(seat, user, key=None):
            headers = {"Idempotency-Key": key} if key else {}
            return await c.post(
                f"{BASE}/v3/confirm", json={"seat_id": seat, "user_id": user}, headers=headers
            )

        async def count(seat):
            res = await c.get(f"{BASE}/seats/{seat}/bookings", params={"version": "v3"})
            return res.json()["bookings"]

        await c.post(f"{BASE}/seed")

        # 1. Retry with the same key returns the original success, with no second booking
        await hold(1, "alice")
        first = await confirm(1, "alice", key="k1")
        retry = await confirm(1, "alice", key="k1")
        check("first confirm succeeds", first.status_code == 200)
        check("retry with same key also returns 200", retry.status_code == 200)
        check("retry body equals the original body", retry.json() == first.json())
        check("retry is marked as a replay", retry.headers.get("Idempotent-Replay") == "true")
        check("only 1 booking exists after the retry", await count(1) == 1)

        # 2. Without a key, the same retry fails (this is the problem keys solve)
        no_key_retry = await confirm(1, "alice")
        check("retry WITHOUT a key is rejected (409)", no_key_retry.status_code == 409)

        # 3. 20 simultaneous requests with the same key: exactly one booking, no server errors
        await hold(2, "bob")
        results = await asyncio.gather(*(confirm(2, "bob", key="k2") for _ in range(20)))
        codes = [x.status_code for x in results]
        check("20 concurrent requests, same key: only 1 booking", await count(2) == 1)
        check("no server errors (5xx)", all(code < 500 for code in codes), str(codes))
        check("at least one request succeeded", codes.count(200) >= 1)
        print(f"      status codes: {codes.count(200)} x 200, {codes.count(409)} x 409")

        # 4. A new key for an already booked seat is rejected
        other = await confirm(2, "bob", key="different-key")
        check("different key on a booked seat is rejected", other.status_code == 409)

    print(f"\n{passed} passed, {failed} failed")


asyncio.run(main())