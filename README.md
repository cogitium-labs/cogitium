# Cogitium: decentralized AI inference paid with a toy blockchain (v0.1 prototype)

> **⚠️ Experimental research prototype.** The coin has no value, the code is not
> audited, and the network layer is not hardened. Run it on `localhost` only and
> never put real money or sensitive prompts into it. See [Known issues](#known-issues).

Cogitium explores one idea: **split a language model into layers, run the layers on
different machines, and pay the machines with a coin that is earned by doing
AI work.** Workers put up a stake, clients check their answers against each
other, and workers that give wrong answers lose their stake.

The name: Latin cogitare, "to think", from co-agitare, literally "to drive together" (many pieces moved into one). Many machines, one thought.

The long-term goal is a censorship-resistant, community-run inference network.
Today it is a small working prototype (GPT-2, three local nodes) that shows the
mechanics end to end. It is meant as a starting point for contributors, not as a
finished system.

## How it works

```
 client (node1.py)                       workers (node2.py), each staked
 ┌──────────────────┐   hidden states   ┌──────────────────────────┐
 │ GPT-2 layers 1-6 │ ────────────────► │ worker A: layers 7-12    │
 │ pays every worker│ ────────────────► │ worker B: layers 7-12    │
 │ compares answers │ ────────────────► │ worker C: layers 7-12    │
 └──────────────────┘ ◄──────────────── └──────────────────────────┘
        signed answers (receipts)                │
                                                 ▼
                         shared chain (gossip sync, proof-of-work blocks)
```

1. The client runs layers 1-6 locally and sends the hidden states to several
   workers together with a signed payment.
2. Each worker runs layers 7-12, returns the next token and a **signed receipt**
   (`request hash + answer`).
3. The client takes the majority answer. If a worker deviates, the client submits
   the signed receipts of the cheater and of the majority to `/slash`.
4. The chain verifies that evidence itself and burns the cheater's stake.

### The chain in short

- SHA-256 blocks with proof-of-work (difficulty: 3 leading zeros), up to 100
  transactions per block, Bitcoin-style halving (50 coins, every 210,000 blocks).
- Integer amounts (1 coin = 10^8 base units), Ed25519 signatures.
- Transaction types: `transfer`, `stake` (locks exactly 50 coins) and `slash`
  (needs receipts as evidence).
- Every node replays and validates the whole chain before adopting it
  (signatures, balances, rewards, genesis block, proof-of-work). Each signed
  message contains a chain id and a unique `tx_nonce` (replay protection).
- New coins only come from block rewards: a node can mine empty blocks.
- Transactions are validated against the chain **and** the pending pool (no
  double spending inside the pool), queued, gossiped to peers and mined by a
  background miner within about 2 seconds.
- Nodes poll their peers' chain tips every 2 seconds and adopt a better chain:
  the longer one, or at equal length the one with the smaller tip hash (so all
  nodes converge). Transactions of an abandoned fork go back into the pool.

## Files

| File | Purpose |
|---|---|
| `blockchain.py` | Chain, validation, staking, slashing, state replay |
| `wallet.py` | Ed25519 wallet stored in a local JSON file |
| `node2.py` | Worker + miner node (FastAPI): GPT-2 layers 7-12, chain API, gossip sync |
| `node1.py` | Client: GPT-2 layers 1-6, payments, majority vote, slash reports |
| `setup_network.py` | Demo helper: connects the workers, mines the first coins, stakes |
| `fund_client.py` | Demo helper: sends coins to the client wallet |
| `tests/` | pytest suite for the chain and the client logic |

## Quick start

Requirements: Python 3.10+ and a few GB of free disk space (PyTorch, plus GPT-2
which is downloaded on first start). A CPU is enough.

```bash
pip install -r requirements.txt
```

### 1. Start three workers (three terminals)

Linux / macOS:

```bash
WALLET_FILE=miner1.json CHAIN_FILE=chain.json      ADMIN_TOKEN=test123 uvicorn node2:app --port 8000
WALLET_FILE=miner2.json CHAIN_FILE=chain_8001.json ADMIN_TOKEN=test123 uvicorn node2:app --port 8001
WALLET_FILE=miner3.json CHAIN_FILE=chain_8002.json ADMIN_TOKEN=test123 uvicorn node2:app --port 8002
```

Windows (`cmd`), one block per terminal (change the numbers for the others):

```
set WALLET_FILE=miner1.json
set CHAIN_FILE=chain.json
set ADMIN_TOKEN=test123
uvicorn node2:app --port 8000
```

`ADMIN_TOKEN=test123` is fine for a local demo. Without it a random token is
printed at startup. The admin endpoints below require it as header
`X-Admin-Token`.

### 2. Set up the network (one script)

In a fourth terminal:

```bash
python setup_network.py
```

It connects the three workers, mines the first coins (a block reward is 50
coins) and lets every worker stake. This takes about a minute. At the end every
worker should print `has_stake=True` and all of them the same block height.

<details>
<summary>What the script does by hand (admin endpoints, header <code>X-Admin-Token: test123</code>)</summary>

1. `POST /admin/peers` with `{"url": "http://localhost:8001"}` etc., so that
   every node knows the other two.
2. One node after the other: `POST /admin/mine`, wait about 3 seconds for the
   sync, then `POST /admin/stake`. Do not mine on two nodes at the same time:
   one of the two new blocks would be thrown away.
3. `GET /info` on every worker must show `"has_stake": true`.

</details>

### 3. Fund the client and run it

```bash
python fund_client.py        # sends 20 demo coins to user_wallet.json
python node1.py              # or: python node1.py "your own prompt"
```

One step costs 1 coin per worker (3 coins with three workers), so 20 coins are
enough for the 5 demo tokens. Output like `[VERIFIED] Step 1: ...` means all
workers agreed. If the client has too few coins it tells you so.

### 4. Test the fraud detection (optional)

Stop one worker (Ctrl+C in its terminal) and restart it with the test switch:

```
set CHEAT_MODE=1
uvicorn node2:app --port 8002
```

(Linux / macOS: `CHEAT_MODE=1 WALLET_FILE=miner3.json CHAIN_FILE=chain_8002.json ADMIN_TOKEN=test123 uvicorn node2:app --port 8002`.)
This worker now returns a wrong word on purpose. Fund the client again (`python fund_client.py`) and run `python node1.py`:
the client sees two matching answers against one deviating answer, prints
`[FRAUD ALERT]` and submits the signed receipts as evidence. The chain checks
the evidence and burns the cheater's 50-coin stake (`GET /info` on port 8002
then shows `"has_stake": false`).

## Running the tests

```bash
pip install pytest
python -m pytest
```

The tests (`tests/`) need neither the model nor a running network. They check
the chain rules: signatures, replay protection, double spending, locked
stakes, slashing with evidence, forged and garbage chains, fork resolution, and
the client's majority vote.

## API overview (worker node)

| Endpoint | Access | Description |
|---|---|---|
| `GET /info` | public | Address, height, balance, stake, price |
| `GET /balance/{address}` | public | Total, free and staked balance |
| `GET /tip` | public | Chain length and hash of the last block |
| `GET /chain` | public | Full chain (used by gossip sync) |
| `POST /tx` | public | Gossip: queue a transaction from another node |
| `POST /transfer` | public | Submit a signed transfer, it is queued and mined shortly |
| `POST /compute` | public | Signed payment + hidden states, returns word + signed receipt |
| `POST /slash` | public | Submit receipts as evidence, queued and verified by the chain |
| `POST /admin/peers` | token | Add a peer |
| `POST /admin/mine` | token | Mine a block now (pending transactions + block reward) |
| `POST /admin/stake` | token | Lock this node's 50-coin stake (mined immediately) |
| `POST /admin/send` | token | Send coins from this node's wallet (mined immediately) |

## Known issues

This is the honest list. Most of it is open for contributors.

**What the project is *not* (yet)**
- **It is not proof of *useful* work yet.** The mining nonce is plain hash
  mining. AI work is paid for and cross-checked by redundancy, but it is not
  proven inside the chain and does not create coins.
- Only GPT-2, a fixed 6/6 layer split and one token per round trip without a
  KV cache. It is slow and not meant for practical use.
- Similar goals are pursued by projects such as Petals, Hivemind and exo; this
  prototype adds an on-chain payment and slashing experiment, nothing more.

**Security and economics**
- Colluding workers (two of three) can get an honest worker slashed.
  Nothing prevents one person from running many identities (Sybil attack).
- **Coins are practically free.** Difficulty is fixed and tiny (3 hex zeros,
  a few thousand hashes), every transaction triggers a block, and every block
  pays 50 coins to whoever mines it. The "scarce supply" of the halving
  schedule therefore has no economic effect yet, and a slashed worker can
  simply mine new coins and stake again (in the demo the cheater still owned
  hundreds of free coins after losing its stake). Real scarcity needs a
  realistic difficulty with adjustment, a target block time and block rewards
  that do not depend on the number of transactions.
- The stake is a fixed 50 coins, cannot be withdrawn, and the reporter of a
  cheater gets no reward.
- Different hardware can produce slightly different floating point results and
  therefore false fraud alerts. There is no tolerance logic.
- Activations are sent in plain text: **workers can see (and may reconstruct)
  your prompt.** No privacy at all.
- No rate limiting, no request size limits, no TLS, no authentication on
  `/transfer`, `/compute` and `/slash` (they trigger mining or computation).
  Run on `localhost` only.
- Wallet files store the private key unencrypted.

**Chain and networking**
- Fixed difficulty, no difficulty adjustment, longest-chain rule only.
- Transactions are gossiped, but blocks are not pushed: nodes poll `/tip` and
  download and replay the whole chain (O(n)) when a peer has a better one.
  Short forks are normal and resolve within a few seconds.
- **Workers start computing when the payment is valid and queued, not when it
  is mined.** A client can try to spend the same coins on several workers at
  once; the workers that lose the race have worked for free.
- Pool and block size limits are small constants; there are no transaction fees.
- Peers are added manually. No discovery, no NAT traversal.
- Used `tx_nonce` values are kept in memory forever.
- Automated tests cover the chain and the client's voting logic (see
  [Running the tests](#running-the-tests)), but **not** the HTTP layer, the
  gossip threads or the model computation. Those were only tested by hand.

## Roadmap / good first issues

- Tests for the node API (FastAPI test client, multi-node gossip) and CI
- Tolerance-based comparison of worker outputs
- Unstaking with a delay, reporter rewards, variable stake sizes
- **Make coins scarce:** difficulty adjustment with a target block time, rewards
  independent of transaction count, a cool-down before a slashed node can stake again
- Block push gossip, transaction fees
- Peer discovery (DHT / UDP) instead of manual peers
- Dynamic layer routing over many workers, KV cache, bigger models (Llama, Mistral)
- Something closer to real proof of useful work (e.g. verifiable inference or
  spot-check challenges that influence rewards)
- Encrypted wallet files, rate limiting, TLS

Issues and pull requests are welcome. If you find a security problem, please open
an issue; at this stage there is nothing to protect.

## License

MIT, see [LICENSE](LICENSE).
