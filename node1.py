"""Client node: runs GPT-2 layers 1-6 locally and pays workers for layers 7-12.

The same step is sent to several workers. Their signed answers are compared:
the majority result wins, and a worker that deviates is reported with the
signed receipts as evidence (the chain verifies the evidence and burns the
stake of the cheater).

Usage:
  python node1.py ["your prompt"]

Environment variables:
  WORKERS      comma separated worker URLs
               (default: http://localhost:8000,http://localhost:8001,http://localhost:8002)
  WALLET_FILE  client wallet file (default: user_wallet.json)
"""

import hashlib
import json
import os
import secrets
import sys
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

import requests

from blockchain import (
    COIN,
    MIN_WITNESSES,
    receipt_message,
    transfer_message,
    verify_signature,
)
from wallet import Wallet

DEFAULT_WORKERS = (
    "http://localhost:8000,http://localhost:8001,http://localhost:8002"
)
WORKER_URLS = [
    u.strip().rstrip("/")
    for u in os.getenv("WORKERS", DEFAULT_WORKERS).split(",")
    if u.strip()
]
DEFAULT_PROMPT = "The secret to building a decentralized world is"
NUM_TOKENS = 5
COMPUTE_TIMEOUT_SECONDS = 60


# ------------------------------------------------------------ pure logic
def request_hash_of(tensor_list):
  """Must match the formula used by node2.py."""
  data = json.dumps(tensor_list, separators=(",", ":")).encode()
  return hashlib.sha256(data).hexdigest()


def decide(results):
  """Majority vote over verified worker answers.

  Returns (winning_word, deviants). winning_word is None if no safe decision
  is possible (fewer than 2 answers, or no strict majority).
  """
  answers = [r for r in results if "word" in r]
  if len(answers) < 2:
    return None, []
  groups = defaultdict(list)
  for answer in answers:
    groups[answer["word"]].append(answer)
  word, majority = max(groups.items(), key=lambda item: len(item[1]))
  if len(groups) == 1:
    return word, []
  if len(majority) >= MIN_WITNESSES and 2 * len(majority) > len(answers):
    return word, [a for a in answers if a["word"] != word]
  return None, []


def receipt_of(answer):
  return {
      "worker": answer["worker"],
      "result": answer["word"],
      "signature": answer["signature"],
  }


def build_slash_request(deviant, majority, request_hash):
  """Evidence for POST /slash: the cheater's receipt + the majority's."""
  return {
      "accused": deviant["worker"],
      "request_hash": request_hash,
      "receipts": [receipt_of(deviant)] + [receipt_of(w) for w in majority],
  }


# ------------------------------------------------------------- networking
def get_info(url):
  try:
    return requests.get(f"{url}/info", timeout=5).json()
  except Exception:
    return None


def ask_worker(url, info, wallet, tensor_list, request_hash):
  """Pays one worker and returns its verified answer (or an error dict)."""
  try:
    amount = info["price_per_request"]
    worker_address = info["miner_address"]
    tx_nonce = secrets.randbits(62)
    payload = {
        "sender": wallet.address,
        "recipient": worker_address,
        "amount": amount,
        "tx_nonce": tx_nonce,
        "signature": wallet.sign(
            transfer_message(wallet.address, worker_address, amount, tx_nonce)
        ),
        "tensor_data": tensor_list,
    }
    res = requests.post(
        f"{url}/compute", json=payload, timeout=COMPUTE_TIMEOUT_SECONDS
    )
    if res.status_code != 200:
      return {"url": url, "error": f"HTTP {res.status_code}: {res.text[:200]}"}
    data = res.json()

    # Never trust a worker blindly: check identity, input hash and signature.
    if data["worker"] != worker_address:
      return {"url": url, "error": "worker address mismatch"}
    if data["request_hash"] != request_hash:
      return {"url": url, "error": "request hash mismatch"}
    if not verify_signature(
        worker_address,
        receipt_message(request_hash, data["word"]),
        data["receipt_signature"],
    ):
      return {"url": url, "error": "invalid receipt signature"}
    return {
        "url": url,
        "worker": worker_address,
        "word": data["word"],
        "signature": data["receipt_signature"],
    }
  except Exception as e:
    return {"url": url, "error": str(e)}


def free_balance(address, urls):
  for url in urls:
    try:
      return requests.get(f"{url}/balance/{address}", timeout=5).json()["free"]
    except Exception:
      continue
  return None


# ------------------------------------------------------------------- main
def main():
  # Heavy imports live here so the logic above can be tested without them.
  import torch
  from transformers import AutoModelForCausalLM, AutoTokenizer

  wallet = Wallet(os.getenv("WALLET_FILE", "user_wallet.json"))
  print(f"[Wallet] Your address: {wallet.address}")

  infos = {}
  for url in WORKER_URLS:
    info = get_info(url)
    if info is None:
      print(f"[Warning] {url} is not reachable, skipping.")
    elif not info.get("has_stake"):
      print(f"[Warning] {url} has no stake, skipping.")
    else:
      infos[url] = info
  if len(infos) < 2:
    print("[Error] Need at least 2 staked workers (3 to punish cheaters).")
    return
  if len(infos) == 2:
    print(
        "[Warning] Only 2 workers: disagreements can be detected, but not"
        " attributed. Use 3 or more to punish cheaters."
    )

  cost_per_step = sum(i["price_per_request"] for i in infos.values())
  balance = free_balance(wallet.address, list(infos))
  if balance is None:
    print("[Error] Could not read your balance from any worker.")
    return
  print(f"[Wallet] Free balance: {balance / COIN} coins")
  if balance < cost_per_step:
    print(
        f"\n[Hint] One step costs {cost_per_step / COIN} coins. Send coins to"
        f" your address (e.g. via a node's /admin/send):\n{wallet.address}"
    )
    return

  tokenizer = AutoTokenizer.from_pretrained("gpt2")
  model = AutoModelForCausalLM.from_pretrained("gpt2")
  model.eval()
  first_half = model.transformer.h[:6]

  text = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_PROMPT
  print(f"\nStart: {text}\n")

  for step in range(NUM_TOKENS):
    input_ids = tokenizer.encode(text, return_tensors="pt")
    with torch.no_grad():
      hidden_states = model.transformer.wte(input_ids) + model.transformer.wpe(
          torch.arange(input_ids.size(1))
      )
      for block in first_half:
        out = block(hidden_states)
        hidden_states = out[0] if isinstance(out, tuple) else out

    tensor_list = hidden_states.tolist()
    request_hash = request_hash_of(tensor_list)

    with ThreadPoolExecutor(max_workers=len(infos)) as pool:
      results = list(
          pool.map(
              lambda item: ask_worker(
                  item[0], item[1], wallet, tensor_list, request_hash
              ),
              infos.items(),
          )
      )
    for r in results:
      if "error" in r:
        print(f"[Worker error] {r['url']}: {r['error']}")

    word, deviants = decide(results)
    if word is None:
      print("[Abort] No trustworthy majority. Stopping.")
      return

    text += word
    if not deviants:
      print(f"[VERIFIED] Step {step + 1}: {text}")
      continue

    print(f"[FRAUD ALERT] Step {step + 1}: {len(deviants)} worker(s) deviated.")
    majority = [r for r in results if r.get("word") == word]
    for deviant in deviants:
      body = build_slash_request(deviant, majority, request_hash)
      try:
        res = requests.post(f"{majority[0]['url']}/slash", json=body, timeout=30)
        print(f"[Slash] {deviant['worker'][:12]}... -> HTTP {res.status_code}")
      except Exception as e:
        print(f"[Slash] could not submit evidence: {e}")
    print(f"[Continuing with the majority result] {text}")


if __name__ == "__main__":
  main()