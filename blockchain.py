"""Minimal proof-of-work chain for the decentralized AI prototype (v0.1).

Experimental code. Not secure, no real value. See README "Known issues".
"""

import hashlib
import json
import os
import threading
import time

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

CHAIN_ID = "cogitium-v0.1"  # part of every signed message (no cross-chain replay)
COIN = 100_000_000  # 1 coin = 10^8 base units; all amounts are integers
START_REWARD = 50 * COIN
HALVING_INTERVAL = 210_000
STAKE_AMOUNT = 50 * COIN
DIFFICULTY = 3  # required number of leading zeros in the block hash
MIN_WITNESSES = 2  # workers that must agree against the accused one
MAX_FUTURE_SECONDS = 2 * 60 * 60
MAX_TXS_PER_BLOCK = 100
MAX_POOL_SIZE = 500


# ---------------------------------------------------------------- helpers
def sha256_json(obj):
  data = json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()
  return hashlib.sha256(data).hexdigest()


def tx_id(tx):
  return sha256_json(tx)


def verify_signature(pub_key_hex, message, signature_hex):
  try:
    pub_key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(pub_key_hex))
    pub_key.verify(bytes.fromhex(signature_hex), message.encode())
    return True
  except Exception:
    return False


def is_int(value):
  return isinstance(value, int) and not isinstance(value, bool)


def block_reward(height):
  halvings = height // HALVING_INTERVAL
  if halvings >= 64:
    return 0
  return START_REWARD >> halvings


# Signed messages: one definition, used by wallet, nodes and chain.
def transfer_message(sender, recipient, amount, tx_nonce):
  return f"{CHAIN_ID}:TRANSFER:{sender}:{recipient}:{amount}:{tx_nonce}"


def stake_message(sender, amount, tx_nonce):
  return f"{CHAIN_ID}:STAKE:{sender}:{amount}:{tx_nonce}"


def receipt_message(request_hash, result):
  return f"{CHAIN_ID}:RECEIPT:{request_hash}:{result}"


GENESIS = {
    "index": 0,
    "timestamp": 0,
    "txs": [],
    "miner": "GENESIS",
    "reward": 0,
    "nonce": 0,
    "prev_hash": "0" * 64,
}
GENESIS["hash"] = sha256_json(GENESIS)


# ------------------------------------------------------------------ state
class State:
  """Balances derived from the chain. Rebuilt by replaying every block."""

  def __init__(self):
    self.balance = {}  # address -> total coins (including staked)
    self.staked = {}  # address -> locked coins
    self.used_nonces = set()  # (sender, tx_nonce): replay protection
    self.slashed = set()  # (accused, request_hash): no double punishment

  def copy(self):
    other = State()
    other.balance = dict(self.balance)
    other.staked = dict(self.staked)
    other.used_nonces = set(self.used_nonces)
    other.slashed = set(self.slashed)
    return other

  def free(self, address):
    return self.balance.get(address, 0) - self.staked.get(address, 0)

  def has_stake(self, address):
    return self.staked.get(address, 0) >= STAKE_AMOUNT

  def check_tx(self, tx):
    """Raises ValueError if the transaction is not valid in this state."""
    if not isinstance(tx, dict):
      raise ValueError("tx must be an object")
    typ = tx.get("typ")
    if typ == "transfer":
      self._check_transfer(tx)
    elif typ == "stake":
      self._check_stake(tx)
    elif typ == "slash":
      self._check_slash(tx)
    else:
      raise ValueError("unknown tx type")

  def _check_common(self, tx, message):
    sender = tx.get("sender")
    amount = tx.get("amount")
    tx_nonce = tx.get("tx_nonce")
    if not isinstance(sender, str) or not is_int(amount) or amount <= 0:
      raise ValueError("invalid sender or amount")
    if not is_int(tx_nonce) or (sender, tx_nonce) in self.used_nonces:
      raise ValueError("invalid or reused tx_nonce")
    if self.free(sender) < amount:
      raise ValueError("insufficient free balance")
    if not verify_signature(sender, message, str(tx.get("signature"))):
      raise ValueError("invalid signature")

  def _check_transfer(self, tx):
    recipient = tx.get("recipient")
    if not isinstance(recipient, str):
      raise ValueError("invalid recipient")
    self._check_common(
        tx,
        transfer_message(
            tx.get("sender"), recipient, tx.get("amount"), tx.get("tx_nonce")
        ),
    )

  def _check_stake(self, tx):
    if tx.get("amount") != STAKE_AMOUNT:
      raise ValueError("stake amount must be exactly STAKE_AMOUNT")
    if self.staked.get(tx.get("sender"), 0) > 0:
      raise ValueError("already staked")
    self._check_common(
        tx,
        stake_message(tx.get("sender"), tx.get("amount"), tx.get("tx_nonce")),
    )

  def _check_slash(self, tx):
    accused = tx.get("accused")
    request_hash = tx.get("request_hash")
    receipts = tx.get("receipts")
    if not isinstance(accused, str) or not isinstance(request_hash, str):
      raise ValueError("invalid slash fields")
    if not isinstance(receipts, list):
      raise ValueError("receipts must be a list")
    if not self.has_stake(accused):
      raise ValueError("accused has no stake")
    if (accused, request_hash) in self.slashed:
      raise ValueError("already slashed for this request")

    by_worker = {}
    for receipt in receipts:
      if not isinstance(receipt, dict):
        raise ValueError("invalid receipt")
      worker = receipt.get("worker")
      result = receipt.get("result")
      if not isinstance(worker, str) or not isinstance(result, str):
        raise ValueError("invalid receipt fields")
      if worker in by_worker:
        raise ValueError("duplicate worker in receipts")
      if not verify_signature(
          worker,
          receipt_message(request_hash, result),
          str(receipt.get("signature")),
      ):
        raise ValueError("invalid receipt signature")
      by_worker[worker] = result

    if accused not in by_worker:
      raise ValueError("no receipt of the accused worker")
    witnesses = {w: r for w, r in by_worker.items() if w != accused}
    if len(witnesses) < MIN_WITNESSES:
      raise ValueError("not enough witnesses")
    if not all(self.has_stake(w) for w in witnesses):
      raise ValueError("witnesses must be staked workers")
    witness_results = set(witnesses.values())
    if len(witness_results) != 1:
      raise ValueError("witnesses disagree with each other")
    if by_worker[accused] in witness_results:
      raise ValueError("accused result matches the witnesses")

  def apply_tx(self, tx):
    """Applies an already validated transaction."""
    if tx["typ"] == "transfer":
      self.balance[tx["sender"]] = self.balance.get(tx["sender"], 0) - tx["amount"]
      self.balance[tx["recipient"]] = (
          self.balance.get(tx["recipient"], 0) + tx["amount"]
      )
      self.used_nonces.add((tx["sender"], tx["tx_nonce"]))
    elif tx["typ"] == "stake":
      self.staked[tx["sender"]] = self.staked.get(tx["sender"], 0) + tx["amount"]
      self.used_nonces.add((tx["sender"], tx["tx_nonce"]))
    elif tx["typ"] == "slash":
      accused = tx["accused"]
      self.staked[accused] -= STAKE_AMOUNT  # stake is burned
      self.balance[accused] -= STAKE_AMOUNT
      self.slashed.add((accused, tx["request_hash"]))


def compute_block_hash(block):
  return sha256_json({k: v for k, v in block.items() if k != "hash"})


def apply_block(state, block, prev_block):
  """Validates a block (header + transactions) and applies it to the state.

  The state may be partially modified if this raises: callers work on a
  fresh or copied State.
  """
  if not isinstance(block, dict):
    raise ValueError("block must be an object")
  if block.get("index") != prev_block["index"] + 1:
    raise ValueError("wrong index")
  if block.get("prev_hash") != prev_block["hash"]:
    raise ValueError("wrong prev_hash")
  if block.get("reward") != block_reward(block["index"]):
    raise ValueError("wrong mining reward")
  if not isinstance(block.get("miner"), str):
    raise ValueError("invalid miner")
  timestamp = block.get("timestamp")
  if not is_int(timestamp) or timestamp < prev_block["timestamp"]:
    raise ValueError("invalid timestamp")
  if timestamp > time.time() + MAX_FUTURE_SECONDS:
    raise ValueError("timestamp too far in the future")
  block_hash = block.get("hash")
  if block_hash != compute_block_hash(block):
    raise ValueError("hash mismatch")
  if not block_hash.startswith("0" * DIFFICULTY):
    raise ValueError("insufficient proof of work")

  txs = block.get("txs")
  if not isinstance(txs, list) or len(txs) > MAX_TXS_PER_BLOCK:
    raise ValueError("invalid transaction list")
  for tx in txs:
    state.check_tx(tx)
    state.apply_tx(tx)
  state.balance[block["miner"]] = (
      state.balance.get(block["miner"], 0) + block["reward"]
  )


def replay_chain(chain):
  """Validates a full chain and returns the resulting State."""
  if not isinstance(chain, list) or not chain or chain[0] != GENESIS:
    raise ValueError("invalid genesis block")
  state = State()
  for i in range(1, len(chain)):
    apply_block(state, chain[i], chain[i - 1])
  return state


# ------------------------------------------------------------- blockchain
class Blockchain:

  def __init__(self, path="chain.json"):
    self.path = path
    self.lock = threading.RLock()
    self.pool = {}  # tx_id -> tx: valid transactions waiting for a block
    if os.path.exists(path):
      with open(path, "r") as f:
        self.chain = json.load(f)
      self.state = replay_chain(self.chain)  # raises if the file is corrupt
    else:
      self.chain = [dict(GENESIS)]
      self.state = State()
      self._save()

  # -- read access
  def balance(self, address):
    with self.lock:
      return self.state.balance.get(address, 0)

  def free_balance(self, address):
    with self.lock:
      return self.state.free(address)

  def staked(self, address):
    with self.lock:
      return self.state.staked.get(address, 0)

  def has_stake(self, address):
    with self.lock:
      return self.state.has_stake(address)

  def current_reward(self):
    with self.lock:
      return block_reward(len(self.chain))

  def snapshot(self):
    with self.lock:
      return list(self.chain)

  def tip(self):
    """(chain length, hash of the last block): cheap to compare with peers."""
    with self.lock:
      return len(self.chain), self.chain[-1]["hash"]

  def pool_size(self):
    with self.lock:
      return len(self.pool)

  # -- transaction pool
  def add_to_pool(self, tx):
    """Validates tx against the chain state plus the pool and queues it.

    Returns (tx_id, is_new). Raises ValueError if the tx is invalid.
    """
    with self.lock:
      if not isinstance(tx, dict):
        raise ValueError("tx must be an object")
      tid = tx_id(tx)
      if tid in self.pool:
        return tid, False
      if len(self.pool) >= MAX_POOL_SIZE:
        raise ValueError("transaction pool is full")
      scratch = self.state.copy()
      for pending in self.pool.values():
        scratch.apply_tx(pending)  # pending txs count: no double spending
      scratch.check_tx(tx)
      self.pool[tid] = tx
      return tid, True

  def _select_pool_txs(self):
    scratch = self.state.copy()
    selected = []
    for tid, tx in list(self.pool.items()):
      if len(selected) >= MAX_TXS_PER_BLOCK:
        break
      try:
        scratch.check_tx(tx)
      except ValueError:
        del self.pool[tid]  # no longer valid (e.g. included elsewhere)
        continue
      scratch.apply_tx(tx)
      selected.append(tx)
    return selected

  # -- write access
  def mine_block(self, miner_address):
    """Mines one block with the pending pool transactions (possibly none).

    A block without transactions just pays the block reward: this is how
    coins enter the system.
    """
    with self.lock:
      prev = self.chain[-1]
      txs = self._select_pool_txs()
      block = {
          "index": len(self.chain),
          "timestamp": max(int(time.time()), prev["timestamp"]),
          "txs": txs,
          "miner": miner_address,
          "reward": block_reward(len(self.chain)),
          "nonce": 0,
          "prev_hash": prev["hash"],
      }
      target = "0" * DIFFICULTY
      while True:
        block_hash = compute_block_hash(block)
        if block_hash.startswith(target):
          block["hash"] = block_hash
          break
        block["nonce"] += 1

      new_state = self.state.copy()
      apply_block(new_state, block, prev)
      self.state = new_state
      self.chain.append(block)
      for tx in txs:
        self.pool.pop(tx_id(tx), None)
      self._save()
      return block

  def replace_chain(self, new_chain):
    """Adopts a better valid chain. Returns True if adopted.

    Better = longer, or equally long with a smaller tip hash (a fixed
    tie-break so that all nodes converge on the same chain). Transactions of
    the abandoned blocks go back into the pool.
    """
    with self.lock:
      try:
        if len(new_chain) < len(self.chain):
          return False
        if len(new_chain) == len(self.chain):
          if not new_chain[-1]["hash"] < self.chain[-1]["hash"]:
            return False
        new_state = replay_chain(new_chain)
      except (ValueError, KeyError, TypeError, AttributeError):
        return False

      old_chain = self.chain
      common = 0
      limit = min(len(old_chain), len(new_chain))
      while common < limit and old_chain[common]["hash"] == new_chain[common]["hash"]:
        common += 1
      orphaned = [tx for block in old_chain[common:] for tx in block["txs"]]

      self.chain = new_chain
      self.state = new_state
      old_pool = list(self.pool.values())
      self.pool = {}
      scratch = new_state.copy()
      for tx in orphaned + old_pool:
        try:
          scratch.check_tx(tx)
        except ValueError:
          continue  # already included in the new chain, or no longer valid
        scratch.apply_tx(tx)
        self.pool[tx_id(tx)] = tx
      self._save()
      return True

  def _save(self):
    tmp = self.path + ".tmp"
    with open(tmp, "w") as f:
      json.dump(self.chain, f, indent=2)
    os.replace(tmp, self.path)  # atomic: no half-written chain file