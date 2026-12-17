"""Add made-up sample customers through the Company API (so all database checks apply).

  .venv/bin/python partner_test/seed_customers.py 50      # needs the Company API running (./start.sh)

Names are invented, emails use the reserved example.com domain. Safe to re-run with the same
count: idempotency keys stop duplicates.
"""
import os
import random
import sys
from pathlib import Path

import httpx
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

FIRST = ["Aarav", "Priya", "Rahul", "Divya", "Karthik", "Meera", "Vikram", "Ananya", "Arjun", "Kavya", "Rohan", "Sneha",
         "Aditya", "Lakshmi", "Siddharth", "Fatima", "Imran", "Neha", "Suresh", "Pooja", "Daniel", "Sofia", "Lucas",
         "Emma", "Mateo", "Olivia", "Yuki", "Hana", "Wei", "Mei", "Omar", "Layla", "Noah", "Ava", "Liam", "Chloe",
         "Ethan", "Zara", "Ravi", "Isha", "Kiran", "Nikhil", "Tara", "Manoj", "Deepa", "Gabriel", "Amara", "Kenji",
         "Leila", "Samuel"]
LAST = ["Sharma", "Iyer", "Patel", "Nair", "Reddy", "Menon", "Singh", "Das", "Kumar", "Pillai", "Gupta", "Rao", "Joshi",
        "Bose", "Khan", "Fernandes", "Garcia", "Rossi", "Muller", "Silva", "Tanaka", "Chen", "Kim", "Hassan", "Okafor",
        "Novak", "Dubois", "Martin", "Lopez", "Ali"]
PHONE = ["+91-9{:09d}", "+91-8{:09d}", "+1-415-555-{:04d}", "+44-20-7946-{:04d}", "+65-8{:07d}", "+971-50-{:07d}"]


def main(count: int):
    rnd = random.Random(2026)
    api = httpx.Client(base_url=os.getenv("COMPANY_API_URL", "http://127.0.0.1:8001"), timeout=15,
                       headers={"Authorization": f"Bearer {os.environ['COMPANY_API_TOKEN']}",
                                "X-Acting-Agent": "seed-script"})
    made = []
    for i in range(count):
        first, last = FIRST[i % len(FIRST)], rnd.choice(LAST)
        fmt = rnd.choice(PHONE)
        digits = int(fmt.split("{:0")[1][0])
        phone = fmt.format(rnd.randrange(10 ** (digits - 1), 10 ** digits))
        body = {"name": f"{first} {last}", "email": f"{first.lower()}.{last.lower()}.{i + 1:03d}@example.com",
                "phone": phone}
        r = api.post("/api/customers", json=body, headers={"Idempotency-Key": f"seed-customer-{i + 1:04d}"})
        if r.status_code >= 300:
            print("FAILED", body["name"], r.status_code, r.text)
            continue
        made.append(r.json())
    replayed = sum(1 for x in made if x.get("idempotent_replay"))
    print(f"{len(made) - replayed} new customers added" + (f", {replayed} already existed" if replayed else ""))
    for x in made[:5] + made[-2:]:
        print(f"  {x['id']:>4}  {x['name']:<22} {x['email']:<38} {x['phone']}")
    total = len(api.get("/api/customers", params={"limit": 200}).json()["rows"])
    print(f"total customers now: {total}")


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 50)
