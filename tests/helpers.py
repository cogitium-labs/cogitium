"""Small helpers to build signed transactions in tests."""

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import blockchain as bc


class Key:
  """A throw-away key pair; `address` is the public key in hex."""

  def __init__(self):
    self.private = Ed25519PrivateKey.generate()
    self.address = (
        self.private.public_key()
        .public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        .hex()
    )

  def sign(self, message):
    return self.private.sign(message.encode()).hex()


def transfer(sender, recipient, amount, nonce):
  return {
      "typ": "transfer",
      "sender": sender.address,
      "recipient": recipient,
      "amount": amount,
      "tx_nonce": nonce,
      "signature": sender.sign(
          bc.transfer_message(sender.address, recipient, amount, nonce)
      ),
  }


def stake(sender, nonce=1):
  return {
      "typ": "stake",
      "sender": sender.address,
      "amount": bc.STAKE_AMOUNT,
      "tx_nonce": nonce,
      "signature": sender.sign(
          bc.stake_message(sender.address, bc.STAKE_AMOUNT, nonce)
      ),
  }


def receipt(worker, request_hash, result):
  return {
      "worker": worker.address,
      "result": result,
      "signature": worker.sign(bc.receipt_message(request_hash, result)),
  }


def slash(accused, request_hash, receipts):
  return {
      "typ": "slash",
      "accused": accused.address,
      "request_hash": request_hash,
      "receipts": receipts,
  }


def staked_chain(path, *keys):
  """A chain where every key owns 50 coins of free balance and a stake."""
  chain = bc.Blockchain(str(path))
  for key in keys:
    chain.mine_block(key.address)  # block reward: 50 coins
    chain.add_to_pool(stake(key))
    chain.mine_block(key.address)  # one more reward + the stake tx
  return chain
