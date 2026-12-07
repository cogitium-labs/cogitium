"""Sends demo coins from worker 1 to the client wallet (user_wallet.json).

Usage: python fund_client.py [coins]   (default: 20)
"""

import sys
import time

import requests

from wallet import Wallet

COINS = int(sys.argv[1]) if len(sys.argv) > 1 else 20

wallet = Wallet("user_wallet.json")
print("Client address:", wallet.address)

res = requests.post(
    "http://localhost:8000/admin/send",
    headers={"X-Admin-Token": "test123"},
    json={"recipient": wallet.address, "coins": COINS},
    timeout=60,
)
print("Send result:", res.status_code, res.text)

time.sleep(5)  # let the other nodes sync
free = requests.get(
    f"http://localhost:8000/balance/{wallet.address}", timeout=10
).json()["free"]
print("Free balance of the client:", free / 100_000_000, "coins")