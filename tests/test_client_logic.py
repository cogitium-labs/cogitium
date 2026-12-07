"""Majority vote of the client and the evidence it builds for /slash."""

import pytest

import blockchain as bc
import node1
from helpers import Key, receipt, staked_chain


def answer(worker, request_hash, word):
  r = receipt(worker, request_hash, word)
  return {
      "url": "http://worker",
      "worker": r["worker"],
      "word": word,
      "signature": r["signature"],
  }


def test_request_hash_is_stable():
  tensor = [[[0.1, 0.2], [0.30000000000000004, 1e-7]]]
  assert node1.request_hash_of(tensor) == node1.request_hash_of(
      [[[0.1, 0.2], [0.30000000000000004, 1e-7]]]
  )


def test_all_workers_agree():
  a, b, c = Key(), Key(), Key()
  word, deviants = node1.decide([answer(w, "h", " a") for w in (a, b, c)])
  assert word == " a" and deviants == []


def test_majority_wins_and_the_liar_is_identified():
  a, b, c = Key(), Key(), Key()
  results = [answer(a, "h", " a"), answer(b, "h", " a"), answer(c, "h", " LIE")]
  word, deviants = node1.decide(results)
  assert word == " a"
  assert [d["worker"] for d in deviants] == [c.address]


def test_errors_are_ignored_but_two_matching_answers_are_enough():
  a, b = Key(), Key()
  results = [answer(a, "h", " a"), answer(b, "h", " a"), {"url": "x", "error": "down"}]
  word, deviants = node1.decide(results)
  assert word == " a" and deviants == []


def test_two_disagreeing_workers_give_no_decision():
  a, b = Key(), Key()
  word, deviants = node1.decide([answer(a, "h", " a"), answer(b, "h", " b")])
  assert word is None and deviants == []


def test_three_way_split_gives_no_decision():
  keys = [Key(), Key(), Key()]
  results = [answer(k, "h", w) for k, w in zip(keys, [" a", " b", " c"])]
  assert node1.decide(results) == (None, [])


def test_single_answer_gives_no_decision():
  assert node1.decide([answer(Key(), "h", " a")]) == (None, [])


def test_evidence_built_by_the_client_is_accepted_by_the_chain(tmp_path):
  a, b, c = Key(), Key(), Key()
  chain = staked_chain(tmp_path / "c.json", a, b, c)
  results = [answer(a, "h", " a"), answer(b, "h", " a"), answer(c, "h", " LIE")]
  word, deviants = node1.decide(results)
  majority = [r for r in results if r["word"] == word]
  body = node1.build_slash_request(deviants[0], majority, "h")
  chain.add_to_pool({"typ": "slash", **body})
  chain.mine_block(a.address)
  assert not chain.has_stake(c.address)
  assert chain.has_stake(a.address) and chain.has_stake(b.address)


def test_accusing_an_honest_worker_is_rejected_by_the_chain(tmp_path):
  a, b, c = Key(), Key(), Key()
  chain = staked_chain(tmp_path / "c.json", a, b, c)
  # a is honest (agrees with b); a client claims the opposite
  body = node1.build_slash_request(
      answer(a, "h", " a"), [answer(b, "h", " a"), answer(c, "h", " LIE")], "h"
  )
  with pytest.raises(ValueError):
    chain.add_to_pool({"typ": "slash", **body})
