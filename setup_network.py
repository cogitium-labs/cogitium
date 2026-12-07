"""Sets up a local demo network: connects the workers, mines the first coins
and lets every worker stake. Run it once after starting the workers.

Assumes three workers on ports 8000-8002 started with ADMIN_TOKEN=test123.
"""

import time

import requests

PORTS = [8000, 8001, 8002]
URLS = [f"http://localhost:{p}" for p in PORTS]
HEADERS = {"X-Admin-Token": "test123"}
COIN = 100_000_000


def post(url, path, body=None):
  r = requests.post(url + path, headers=HEADERS, json=body, timeout=60)
  r.raise_for_status()
  return r.json()


def info(url):
  return requests.get(url + "/info", timeout=10).json()


def wait_sync(max_seconds=40):
  """Wait until all nodes have the same chain tip."""
  for _ in range(max_seconds):
    tips = {
        (t["length"], t["hash"])
        for t in (requests.get(u + "/tip", timeout=10).json() for u in URLS)
    }
    if len(tips) == 1:
      return True
    time.sleep(1)
  return False


print("1/3 Connecting nodes...")
for url in URLS:
  for other in URLS:
    if other != url:
      post(url, "/admin/peers", {"url": other})

print("2/3 Mining the first coins and staking (one node after the other)...")
for url in URLS:
  for attempt in range(4):
    wait_sync()
    node = info(url)
    if node["has_stake"]:
      break
    if node["balance"] - node["staked"] < 50 * COIN:
      post(url, "/admin/mine")
      wait_sync()
    try:
      post(url, "/admin/stake")
    except requests.HTTPError as e:
      print("   stake attempt failed:", e.response.text)
  wait_sync()
  print(f"   {url} staked: {info(url)['has_stake']}")

print("3/3 Result:")
wait_sync()
for url in URLS:
  node = info(url)
  print(
      f"   {url}: block height {node['block_height']}, "
      f"balance {node['balance'] / COIN} coins, "
      f"staked {node['staked'] / COIN}, has_stake={node['has_stake']}"
  )