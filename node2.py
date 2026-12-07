"""Worker / miner node: runs GPT-2 layers 7-12 and maintains the chain.

Experimental prototype. Run it on localhost only; see README "Known issues".

Environment variables:
  CHAIN_FILE    chain file          (default: chain.json)
  WALLET_FILE   node wallet file    (default: miner_wallet.json)
  ADMIN_TOKEN   token for /admin/*  (default: random, printed at startup)
"""

import hashlib
import json
import os
import secrets
import threading
import time
from contextlib import asynccontextmanager

import requests
import torch
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, StrictInt
from transformers import AutoModelForCausalLM, AutoTokenizer

from blockchain import (
    COIN,
    STAKE_AMOUNT,
    Blockchain,
    receipt_message,
    stake_message,
    transfer_message,
)
from wallet import Wallet

PRICE_PER_REQUEST = 1 * COIN  # minimum payment for one inference step
MAX_SEQ_LEN = 256  # longest accepted prompt (tokens) per request
SYNC_INTERVAL_SECONDS = 2  # how often peers are polled for a better chain
MINE_INTERVAL_SECONDS = 2  # how often pending transactions are mined

chain = Blockchain(os.getenv("CHAIN_FILE", "chain.json"))
wallet = Wallet(os.getenv("WALLET_FILE", "miner_wallet.json"))

ADMIN_TOKEN = os.getenv("ADMIN_TOKEN") or secrets.token_urlsafe(16)
if not os.getenv("ADMIN_TOKEN"):
  print(f"[Node] No ADMIN_TOKEN set. Random token for this run: {ADMIN_TOKEN}")

# Test switch: a node started with CHEAT_MODE=1 returns a wrong answer on
# purpose. Used to test fraud detection and slashing. Never set this in
# a real network.
CHEAT_MODE = os.getenv("CHEAT_MODE") == "1"
if CHEAT_MODE:
  print("[Node] WARNING: CHEAT_MODE is on, this node returns wrong answers!")

print(f"[Node] Miner address: {wallet.address}")
print("[Node] Loading model (GPT-2 layers 7-12)...")
tokenizer = AutoTokenizer.from_pretrained("gpt2")
model = AutoModelForCausalLM.from_pretrained("gpt2")
model.eval()
second_half = model.transformer.h[6:]
HIDDEN_SIZE = model.config.n_embd

peers = set()
peers_lock = threading.Lock()
compute_lock = threading.Lock()  # one inference at a time on this node


# ----------------------------------------------------------------- models
class TransferTx(BaseModel):
  sender: str
  recipient: str
  amount: StrictInt
  tx_nonce: StrictInt
  signature: str


class ComputeRequest(TransferTx):
  tensor_data: list


class Receipt(BaseModel):
  worker: str
  result: str
  signature: str


class SlashRequest(BaseModel):
  accused: str
  request_hash: str
  receipts: list[Receipt]


class TxEnvelope(BaseModel):
  tx: dict


class PeerData(BaseModel):
  url: str


class SendRequest(BaseModel):
  recipient: str
  coins: StrictInt


# ---------------------------------------------------------------- helpers
def require_admin(token):
  if not token or not secrets.compare_digest(token, ADMIN_TOKEN):
    raise HTTPException(status_code=401, detail="Admin token required.")


def transfer_dict(tx):
  return {
      "typ": "transfer",
      "sender": tx.sender,
      "recipient": tx.recipient,
      "amount": tx.amount,
      "tx_nonce": tx.tx_nonce,
      "signature": tx.signature,
  }


def broadcast_tx(tx):
  with peers_lock:
    targets = list(peers)
  for url in targets:
    try:
      requests.post(f"{url}/tx", json={"tx": tx}, timeout=3)
    except Exception:
      pass  # peer offline: it will not see this transaction


def submit_tx(tx):
  """Validates tx against chain + pool, queues it and gossips it to peers.

  Raises ValueError if the transaction is invalid. Peers only forward a
  transaction they have not seen yet, so gossip stops by itself.
  """
  tid, is_new = chain.add_to_pool(tx)
  if is_new:
    threading.Thread(target=broadcast_tx, args=(tx,), daemon=True).start()
  return tid


def parse_hidden_states(data):
  """Turns the received list into a validated [1, seq, hidden] tensor."""
  try:
    tensor = torch.tensor(data, dtype=torch.float32)
  except (ValueError, TypeError, RuntimeError):
    raise HTTPException(status_code=400, detail="Malformed tensor_data.")
  if (
      tensor.dim() != 3
      or tensor.shape[0] != 1
      or tensor.shape[2] != HIDDEN_SIZE
      or not 1 <= tensor.shape[1] <= MAX_SEQ_LEN
  ):
    raise HTTPException(status_code=400, detail="Unexpected tensor shape.")
  if not torch.isfinite(tensor).all():
    raise HTTPException(status_code=400, detail="Tensor contains NaN/inf.")
  return tensor


def run_second_half(hidden_states):
  with compute_lock, torch.no_grad():
    for block in second_half:
      out = block(hidden_states)
      # Depending on the transformers version a block returns a tuple.
      hidden_states = out[0] if isinstance(out, tuple) else out
    hidden_states = model.transformer.ln_f(hidden_states)
    logits = model.lm_head(hidden_states)
  next_token_id = torch.argmax(logits[0, -1, :]).item()
  return tokenizer.decode([next_token_id])


# ------------------------------------------------------ background threads
def sync_loop():
  """Polls peers and adopts a better chain (longer, or smaller tip hash)."""
  while True:
    time.sleep(SYNC_INTERVAL_SECONDS)
    with peers_lock:
      current_peers = list(peers)
    for url in current_peers:
      try:
        tip = requests.get(f"{url}/tip", timeout=5).json()
        my_length, my_hash = chain.tip()
        if tip["length"] < my_length or (
            tip["length"] == my_length and tip["hash"] >= my_hash
        ):
          continue
        data = requests.get(f"{url}/chain", timeout=10).json()
        if chain.replace_chain(data["chain"]):
          print(f"[Sync] Adopted chain from {url} (length {chain.tip()[0]})")
      except Exception:
        pass  # peer offline or sent garbage: ignore


def miner_loop():
  """Mines a block whenever transactions are waiting in the pool."""
  while True:
    time.sleep(MINE_INTERVAL_SECONDS)
    try:
      if chain.pool_size() > 0:
        block = chain.mine_block(wallet.address)
        print(
            f"[Mining] Block #{block['index']} with {len(block['txs'])} tx"
        )
    except Exception as e:
      print(f"[Mining] error: {e}")


@asynccontextmanager
async def lifespan(_app):
  threading.Thread(target=sync_loop, daemon=True).start()
  threading.Thread(target=miner_loop, daemon=True).start()
  yield


app = FastAPI(title="Decentralized AI Node", lifespan=lifespan)


# -------------------------------------------------------- public endpoints
@app.get("/info")
def node_info():
  return {
      "miner_address": wallet.address,
      "current_reward": chain.current_reward(),
      "block_height": chain.tip()[0],
      "pool_size": chain.pool_size(),
      "balance": chain.balance(wallet.address),
      "staked": chain.staked(wallet.address),
      "has_stake": chain.has_stake(wallet.address),
      "price_per_request": PRICE_PER_REQUEST,
  }


@app.get("/balance/{address}")
def get_balance(address: str):
  return {
      "address": address,
      "balance": chain.balance(address),
      "free": chain.free_balance(address),
      "staked": chain.staked(address),
  }


@app.get("/tip")
def get_tip():
  length, block_hash = chain.tip()
  return {"length": length, "hash": block_hash}


@app.get("/chain")
def get_chain():
  blocks = chain.snapshot()
  return {"length": len(blocks), "chain": blocks}


@app.post("/tx")
def receive_tx(envelope: TxEnvelope):
  """Gossip endpoint: queue a transaction coming from another node."""
  try:
    tid = submit_tx(envelope.tx)
  except ValueError as e:
    raise HTTPException(status_code=400, detail=str(e))
  return {"status": "queued", "tx_id": tid}


@app.post("/transfer")
def send_coins(tx: TransferTx):
  try:
    tid = submit_tx(transfer_dict(tx))
  except ValueError as e:
    raise HTTPException(status_code=400, detail=str(e))
  return {"status": "queued", "tx_id": tid}


@app.post("/compute")
def compute_second_half(req: ComputeRequest):
  if not chain.has_stake(wallet.address):
    raise HTTPException(
        status_code=403,
        detail=f"This node has no stake ({STAKE_AMOUNT // COIN} coins needed).",
    )
  if req.recipient != wallet.address:
    raise HTTPException(status_code=400, detail="Wrong recipient address.")
  if req.amount < PRICE_PER_REQUEST:
    raise HTTPException(status_code=402, detail="Payment below the price.")

  hidden_states = parse_hidden_states(req.tensor_data)  # validate before paying
  request_hash = hashlib.sha256(
      json.dumps(req.tensor_data, separators=(",", ":")).encode()
  ).hexdigest()

  # The payment must be valid; it is queued and mined in one of the next blocks.
  try:
    submit_tx(transfer_dict(req))
  except ValueError as e:
    raise HTTPException(status_code=402, detail=str(e))

  word = run_second_half(hidden_states)
  if CHEAT_MODE:
    word = " CHEAT"  # deliberately wrong (see CHEAT_MODE above)
  return {
      "word": word,
      "request_hash": request_hash,
      "worker": wallet.address,
      # Signed receipt: the proof a client needs to report a cheating worker.
      "receipt_signature": wallet.sign(receipt_message(request_hash, word)),
  }


@app.post("/slash")
def punish_cheater(req: SlashRequest):
  """Anyone may submit evidence. The chain verifies it, not this node."""
  tx = {
      "typ": "slash",
      "accused": req.accused,
      "request_hash": req.request_hash,
      "receipts": [r.model_dump() for r in req.receipts],
  }
  try:
    tid = submit_tx(tx)
  except ValueError as e:
    raise HTTPException(status_code=400, detail=str(e))
  print(f"[SLASHING] evidence against {req.accused[:12]}... queued.")
  return {"status": "queued", "tx_id": tid}


# --------------------------------------------------------- admin endpoints
@app.post("/admin/peers")
def add_peer(peer: PeerData, x_admin_token: str = Header(None)):
  require_admin(x_admin_token)
  if not peer.url.startswith(("http://", "https://")):
    raise HTTPException(status_code=400, detail="URL must be http(s).")
  with peers_lock:
    peers.add(peer.url.rstrip("/"))
    return {"peers": sorted(peers)}


@app.post("/admin/mine")
def mine_now(x_admin_token: str = Header(None)):
  """Mines a block right now (pending transactions + the block reward)."""
  require_admin(x_admin_token)
  block = chain.mine_block(wallet.address)
  return {"block_index": block["index"], "balance": chain.balance(wallet.address)}


@app.post("/admin/stake")
def stake_coins(x_admin_token: str = Header(None)):
  """Locks the stake of this node's wallet (required to serve /compute)."""
  require_admin(x_admin_token)
  tx_nonce = secrets.randbits(62)
  tx = {
      "typ": "stake",
      "sender": wallet.address,
      "amount": STAKE_AMOUNT,
      "tx_nonce": tx_nonce,
      "signature": wallet.sign(
          stake_message(wallet.address, STAKE_AMOUNT, tx_nonce)
      ),
  }
  try:
    submit_tx(tx)
  except ValueError as e:
    raise HTTPException(status_code=400, detail=str(e))
  block = chain.mine_block(wallet.address)
  return {"block_index": block["index"], "staked": chain.staked(wallet.address)}


@app.post("/admin/send")
def send_from_node(req: SendRequest, x_admin_token: str = Header(None)):
  """Sends coins from this node's wallet (e.g. to fund a client wallet)."""
  require_admin(x_admin_token)
  amount = req.coins * COIN
  tx_nonce = secrets.randbits(62)
  tx = {
      "typ": "transfer",
      "sender": wallet.address,
      "recipient": req.recipient,
      "amount": amount,
      "tx_nonce": tx_nonce,
      "signature": wallet.sign(
          transfer_message(wallet.address, req.recipient, amount, tx_nonce)
      ),
  }
  try:
    submit_tx(tx)
  except ValueError as e:
    raise HTTPException(status_code=400, detail=str(e))
  block = chain.mine_block(wallet.address)
  return {"block_index": block["index"]}