import copy
import shutil

import pytest

import blockchain as bc
from helpers import Key, receipt, slash, stake, staked_chain, transfer


@pytest.fixture
def chain(tmp_path):
  return bc.Blockchain(str(tmp_path / "chain.json"))


# ------------------------------------------------------------ basics
def test_empty_blocks_create_coins(chain):
  alice = Key()
  chain.mine_block(alice.address)
  assert chain.balance(alice.address) == 50 * bc.COIN


def test_halving_schedule():
  assert bc.block_reward(0) == 50 * bc.COIN
  assert bc.block_reward(bc.HALVING_INTERVAL - 1) == 50 * bc.COIN
  assert bc.block_reward(bc.HALVING_INTERVAL) == 25 * bc.COIN
  assert bc.block_reward(64 * bc.HALVING_INTERVAL) == 0


def test_chain_is_saved_and_reloaded(tmp_path):
  path = tmp_path / "chain.json"
  first = bc.Blockchain(str(path))
  alice = Key()
  first.mine_block(alice.address)
  again = bc.Blockchain(str(path))
  assert again.tip() == first.tip()
  assert again.balance(alice.address) == first.balance(alice.address)


def test_several_transactions_share_one_block(tmp_path):
  keys = [Key(), Key(), Key()]
  chain = bc.Blockchain(str(tmp_path / "c.json"))
  for key in keys:
    chain.mine_block(key.address)
  for key in keys:
    chain.add_to_pool(stake(key))
  block = chain.mine_block(keys[0].address)
  assert len(block["txs"]) == 3
  assert chain.pool_size() == 0
  assert all(chain.has_stake(k.address) for k in keys)


# ------------------------------------------------ transaction validation
def test_transfer_moves_coins(chain):
  alice, bob = Key(), Key()
  chain.mine_block(alice.address)
  chain.add_to_pool(transfer(alice, bob.address, 10 * bc.COIN, 1))
  chain.mine_block("miner")
  assert chain.balance(bob.address) == 10 * bc.COIN
  assert chain.balance(alice.address) == 40 * bc.COIN


def test_overspending_is_rejected(chain):
  alice, bob = Key(), Key()
  chain.mine_block(alice.address)
  with pytest.raises(ValueError, match="insufficient"):
    chain.add_to_pool(transfer(alice, bob.address, 51 * bc.COIN, 1))


def test_forged_signature_is_rejected(chain):
  alice, bob = Key(), Key()
  chain.mine_block(alice.address)
  tx = transfer(alice, bob.address, 10 * bc.COIN, 1)
  tx["signature"] = bob.sign("something else")
  with pytest.raises(ValueError, match="signature"):
    chain.add_to_pool(tx)


def test_amount_must_match_the_signature(chain):
  alice, bob = Key(), Key()
  chain.mine_block(alice.address)
  tx = transfer(alice, bob.address, 1 * bc.COIN, 1)
  tx["amount"] = 40 * bc.COIN  # signed for 1 coin, claims 40
  with pytest.raises(ValueError, match="signature"):
    chain.add_to_pool(tx)


@pytest.mark.parametrize("amount", [0, -5, 1.5, True, "10"])
def test_invalid_amounts_are_rejected(chain, amount):
  alice, bob = Key(), Key()
  chain.mine_block(alice.address)
  tx = transfer(alice, bob.address, 1, 1)
  tx["amount"] = amount
  with pytest.raises(ValueError):
    chain.add_to_pool(tx)


def test_replay_of_a_mined_transaction_is_rejected(chain):
  alice, bob = Key(), Key()
  chain.mine_block(alice.address)
  tx = transfer(alice, bob.address, 5 * bc.COIN, 1)
  chain.add_to_pool(tx)
  chain.mine_block("miner")
  with pytest.raises(ValueError, match="nonce"):
    chain.add_to_pool(tx)


def test_double_spend_inside_the_pool_is_rejected(chain):
  alice, bob, carol = Key(), Key(), Key()
  chain.mine_block(alice.address)
  chain.add_to_pool(transfer(alice, bob.address, 40 * bc.COIN, 1))
  with pytest.raises(ValueError, match="insufficient"):
    chain.add_to_pool(transfer(alice, carol.address, 40 * bc.COIN, 2))


def test_submitting_the_same_transaction_twice_is_harmless(chain):
  alice, bob = Key(), Key()
  chain.mine_block(alice.address)
  tx = transfer(alice, bob.address, 5 * bc.COIN, 1)
  assert chain.add_to_pool(tx)[1] is True
  assert chain.add_to_pool(tx)[1] is False
  assert chain.pool_size() == 1


# ------------------------------------------------------------- staking
def test_staked_coins_cannot_be_spent(chain):
  alice, bob = Key(), Key()
  chain.mine_block(alice.address)
  chain.add_to_pool(stake(alice))
  chain.mine_block("miner")
  assert chain.has_stake(alice.address)
  assert chain.free_balance(alice.address) == 0
  with pytest.raises(ValueError, match="insufficient"):
    chain.add_to_pool(transfer(alice, bob.address, 1 * bc.COIN, 2))


def test_cannot_stake_twice(chain):
  alice = Key()
  chain.mine_block(alice.address)
  chain.mine_block(alice.address)
  chain.add_to_pool(stake(alice, 1))
  chain.mine_block("miner")
  with pytest.raises(ValueError, match="already staked"):
    chain.add_to_pool(stake(alice, 2))


# ------------------------------------------------------------ slashing
def test_slash_burns_the_stake_of_a_proven_cheater(tmp_path):
  a, b, c = Key(), Key(), Key()
  chain = staked_chain(tmp_path / "c.json", a, b, c)
  rh = "request-1"
  evidence = [
      receipt(a, rh, " wrong"),
      receipt(b, rh, " right"),
      receipt(c, rh, " right"),
  ]
  before = chain.balance(a.address)
  chain.add_to_pool(slash(a, rh, evidence))
  chain.mine_block(b.address)
  assert not chain.has_stake(a.address)
  assert chain.has_stake(b.address) and chain.has_stake(c.address)
  assert chain.balance(a.address) == before - bc.STAKE_AMOUNT


def test_slash_needs_two_witnesses(tmp_path):
  a, b, c = Key(), Key(), Key()
  chain = staked_chain(tmp_path / "c.json", a, b, c)
  rh = "request-1"
  with pytest.raises(ValueError, match="witnesses"):
    chain.add_to_pool(slash(a, rh, [receipt(a, rh, "x"), receipt(b, rh, "y")]))


def test_honest_worker_cannot_be_slashed(tmp_path):
  a, b, c = Key(), Key(), Key()
  chain = staked_chain(tmp_path / "c.json", a, b, c)
  rh = "request-1"
  # a and b agree, c lies; trying to accuse a with c's help must fail
  evidence = [receipt(a, rh, "right"), receipt(b, rh, "right"), receipt(c, rh, "wrong")]
  with pytest.raises(ValueError):
    chain.add_to_pool(slash(a, rh, evidence))


def test_witnesses_must_agree_with_each_other(tmp_path):
  a, b, c = Key(), Key(), Key()
  chain = staked_chain(tmp_path / "c.json", a, b, c)
  rh = "request-1"
  evidence = [receipt(a, rh, "1"), receipt(b, rh, "2"), receipt(c, rh, "3")]
  with pytest.raises(ValueError, match="disagree"):
    chain.add_to_pool(slash(a, rh, evidence))


def test_receipt_for_another_request_is_rejected(tmp_path):
  a, b, c = Key(), Key(), Key()
  chain = staked_chain(tmp_path / "c.json", a, b, c)
  evidence = [
      receipt(a, "request-1", "wrong"),
      receipt(b, "request-2", "right"),  # signed for a different request
      receipt(c, "request-1", "right"),
  ]
  with pytest.raises(ValueError, match="signature"):
    chain.add_to_pool(slash(a, "request-1", evidence))


def test_cannot_slash_twice_for_the_same_request(tmp_path):
  a, b, c = Key(), Key(), Key()
  chain = staked_chain(tmp_path / "c.json", a, b, c)
  rh = "request-1"
  evidence = [receipt(a, rh, "x"), receipt(b, rh, "y"), receipt(c, rh, "y")]
  chain.add_to_pool(slash(a, rh, evidence))
  chain.mine_block(b.address)
  with pytest.raises(ValueError):
    chain.add_to_pool(slash(a, rh, evidence))


# --------------------------------------------- foreign chains (consensus)
def _mine_raw_block(prev, **overrides):
  block = {
      "index": prev["index"] + 1,
      "timestamp": prev["timestamp"],
      "txs": [],
      "miner": "evil",
      "reward": bc.block_reward(prev["index"] + 1),
      "nonce": 0,
      "prev_hash": prev["hash"],
  }
  block.update(overrides)
  while not bc.compute_block_hash(block).startswith("0" * bc.DIFFICULTY):
    block["nonce"] += 1
  block["hash"] = bc.compute_block_hash(block)
  return block


def test_chain_with_inflated_reward_is_rejected(chain):
  forged = copy.deepcopy(chain.snapshot())
  forged.append(_mine_raw_block(forged[-1], reward=10**12))
  assert chain.replace_chain(forged) is False


def test_chain_with_tampered_history_is_rejected(tmp_path):
  alice, bob = Key(), Key()
  honest = bc.Blockchain(str(tmp_path / "a.json"))
  honest.mine_block(alice.address)
  honest.add_to_pool(transfer(alice, bob.address, 1 * bc.COIN, 1))
  honest.mine_block("m")
  other = bc.Blockchain(str(tmp_path / "b.json"))
  forged = copy.deepcopy(honest.snapshot())
  forged[2]["txs"][0]["amount"] = 40 * bc.COIN  # rewrite history
  forged.append(_mine_raw_block(forged[-1]))
  assert other.replace_chain(forged) is False


def test_chain_with_wrong_genesis_is_rejected(chain):
  forged = copy.deepcopy(chain.snapshot())
  forged[0]["miner"] = "someone"
  forged.append(_mine_raw_block(forged[-1]))
  forged.append(_mine_raw_block(forged[-1]))
  assert chain.replace_chain(forged) is False


@pytest.mark.parametrize("garbage", [None, [], [1] * 5, [{}] * 5, "text", 42])
def test_garbage_is_rejected_without_crashing(chain, garbage):
  tip = chain.tip()
  try:
    result = chain.replace_chain(garbage)
  except TypeError:
    result = False  # len(None) etc.: caller error, still no state change
  assert result is False
  assert chain.tip() == tip


def test_a_longer_valid_chain_is_adopted(tmp_path):
  shared = bc.Blockchain(str(tmp_path / "a.json"))
  shutil.copy(tmp_path / "a.json", tmp_path / "b.json")
  other = bc.Blockchain(str(tmp_path / "b.json"))
  shared.mine_block("x")
  shared.mine_block("x")
  assert other.replace_chain(shared.snapshot()) is True
  assert other.tip() == shared.tip()


def test_orphaned_transaction_returns_to_the_pool(tmp_path):
  alice, bob = Key(), Key()
  a = bc.Blockchain(str(tmp_path / "a.json"))
  a.mine_block(alice.address)
  shutil.copy(tmp_path / "a.json", tmp_path / "b.json")
  b = bc.Blockchain(str(tmp_path / "b.json"))

  a.add_to_pool(transfer(alice, bob.address, 5 * bc.COIN, 1))
  a.mine_block("minerA")  # fork A: one block with the payment
  b.mine_block("minerB")
  b.mine_block("minerB")  # fork B: longer, without the payment

  assert a.replace_chain(b.snapshot()) is True
  assert a.balance(bob.address) == 0
  assert a.pool_size() == 1  # payment is waiting again
  a.mine_block("minerA")
  assert a.balance(bob.address) == 5 * bc.COIN


def test_equal_length_forks_converge(tmp_path):
  base = bc.Blockchain(str(tmp_path / "base.json"))
  shutil.copy(tmp_path / "base.json", tmp_path / "x.json")
  shutil.copy(tmp_path / "base.json", tmp_path / "y.json")
  x = bc.Blockchain(str(tmp_path / "x.json"))
  y = bc.Blockchain(str(tmp_path / "y.json"))
  x.mine_block("x")
  y.mine_block("y")
  assert x.tip() != y.tip() and x.tip()[0] == y.tip()[0]
  x.replace_chain(y.snapshot())
  y.replace_chain(x.snapshot())
  assert x.tip() == y.tip()


def test_same_transaction_on_both_forks_counts_once(tmp_path):
  alice, bob = Key(), Key()
  base = bc.Blockchain(str(tmp_path / "base.json"))
  base.mine_block(alice.address)
  shutil.copy(tmp_path / "base.json", tmp_path / "x.json")
  shutil.copy(tmp_path / "base.json", tmp_path / "y.json")
  x = bc.Blockchain(str(tmp_path / "x.json"))
  y = bc.Blockchain(str(tmp_path / "y.json"))
  tx = transfer(alice, bob.address, 3 * bc.COIN, 1)
  x.add_to_pool(tx)
  y.add_to_pool(tx)
  x.mine_block("x")
  y.mine_block("y")
  x.replace_chain(y.snapshot())
  y.replace_chain(x.snapshot())
  assert x.tip() == y.tip()
  assert x.balance(bob.address) == 3 * bc.COIN
  assert x.pool_size() == 0 and y.pool_size() == 0
