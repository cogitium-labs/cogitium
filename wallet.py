"""Ed25519 wallet stored in a local JSON file. Never commit the file!"""

import json
import os

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


class Wallet:

  def __init__(self, path="wallet.json"):
    self.path = path
    if os.path.exists(path):
      with open(path, "r") as f:
        data = json.load(f)
      self.private_key = Ed25519PrivateKey.from_private_bytes(
          bytes.fromhex(data["private_key"])
      )
    else:
      self.private_key = Ed25519PrivateKey.generate()
      private_hex = self.private_key.private_bytes(
          encoding=serialization.Encoding.Raw,
          format=serialization.PrivateFormat.Raw,
          encryption_algorithm=serialization.NoEncryption(),
      ).hex()
      with open(path, "w") as f:
        json.dump({"private_key": private_hex}, f, indent=2)
      try:
        os.chmod(path, 0o600)  # owner-only where the OS supports it
      except OSError:
        pass

    # The address is simply the public key in hex.
    self.address = (
        self.private_key.public_key()
        .public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        .hex()
    )

  def sign(self, message):
    return self.private_key.sign(message.encode()).hex()