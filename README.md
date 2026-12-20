# OpsLore

**LORE: Log · Observe · Recall · Evaluate. Fix once. Verify always.**

An on-call incident assistant with outcome-aware memory. It remembers which fixes worked, which failed, and under what conditions, and it checks whether an old fix still applies to today's incident before anyone repeats it.

![Verdict: DON'T REPEAT, with condition differences](docs/screenshots/01-verdict.png)

Demo video: https://youtu.be/Qqj_srrKQ5k

Article: https://dev.to/thriveni2006/how-hindsight-stopped-my-on-call-agent-repeating-failed-fixes-37dp

All incident data in this repository is synthetic.

## Why it is unique (in 30 seconds)

> Other tools remember **what happened**. OpsLore remembers **whether the fix worked, and whether it still applies today**.

| A typical incident memory | OpsLore |
|---|---|
| Recalls a similar past incident | Recalls similar incidents **and** failed fixes, on purpose |
| Stores the fix | Stores the fix, its **verified outcome** and its **conditions** |
| Trusts the closest match | Scores whether the old fix **applies today**, with a visible condition diff |
| Always has an answer | **Abstains** when there is no precedent |
| Learns from everything | Learns only from **human-approved** outcomes |
| Hard to judge | **Measured**: plain recall 3/6, OpsLore 6/6 on a small synthetic check |


---

## The problem

Incident notes record the fix that was applied. They rarely record whether it worked, or the conditions it ran under (traffic, memory pressure, version, region). A fix that worked at 1.0x traffic on one version can be the wrong move at 1.1x on the next. Engineers repeat fixes that already failed because the memory of the fix survives and the memory of the failure does not.

Commercial incident tools already recall past incidents. OpsLore focuses on a narrower, testable idea: **applicability-aware memory**. Every stored fix carries a verified outcome and the conditions it ran under, and recall is followed by an explicit check of "does this still apply today?"

## What it does

| Step | Meaning |
|---|---|
| **L**og | Each incident is stored with its fix, verified outcome (success, failed, partial, unverified) and conditions. |
| **O**bserve | The new alert's service, type, traffic, memory, version and region are read. |
| **R**ecall | Hindsight is queried for similar incidents, and separately for failed fixes. |
| **E**valuate | Old conditions are compared with today's and a verdict is returned. |

Verdicts: `SAFE TO REUSE`, `RE-CHECK BEFORE REUSE`, `DON'T REPEAT`, `NO PRECEDENT, INVESTIGATE`, and `GENERIC (memory off)`.

Principles:
- It **abstains** when there is no precedent instead of guessing.
- It **warns** when a similar fix failed before.
- It **never executes anything**. A human decides.
- It **learns only from human-approved outcomes**.

![Memory on versus memory off](docs/screenshots/02-memory-off-vs-on.png)

## Architecture

![OpsLore system architecture](docs/screenshots/09-architecture-detailed.png)

```mermaid
flowchart LR
    A["Alert<br/>(app or Band room)"] --> B["OBSERVE<br/>service, traffic, memory,<br/>version, region"]
    B --> C["RECALL<br/>similar incidents +<br/>failed fixes"]
    M[("Hindsight<br/>memory")] -. "recall" .-> C
    C --> E["EVALUATE<br/>applicability score +<br/>condition diff"]
    E --> V["VERDICT<br/>safe to reuse | re-check |<br/>DON'T REPEAT | no precedent"]
    V --> H["HUMAN REVIEWER<br/>approves the outcome"]
    H --> L["LOG<br/>retain outcome +<br/>conditions + tags"]
    L --> M
```

Everything is advisory. LORE never executes anything: a human decides, and only a human-approved outcome is written back to Hindsight, so the next recall is smarter.

## How Hindsight is used

Hindsight is the long-term memory of the agent. The integration is in `core/memory.py`.

**Retain.** After an outcome is approved, the incident is written as a short factual sentence with tags:

```python
client.retain(
    bank_id=BANK_ID,
    content="Incident INC-102, orders-api latency. Fix: scale replicas from 4 to 8. "
            "Outcome: failed. Conditions: traffic 1.0x, memory 98%, version v2.4, region ap-south.",
    tags=["outcome:failed", "service:orders-api", "type:latency"],
)
```

**Recall.** Each analysis makes two recall calls:

```python
# 1) semantic recall for similar incidents
similar = client.recall(bank_id=BANK_ID, query=query, budget="low", max_tokens=1024)

# 2) tag-filtered recall so failed fixes always surface
failed = client.recall(
    bank_id=BANK_ID, query="orders-api latency failed fix",
    tags=["outcome:failed"], tags_match="any_strict", budget="low", max_tokens=768,
)
```

Semantic ranking alone can bury a failed fix under many successful ones. The tag-filtered call makes sure failed fixes reach the evaluator. Results are de-duplicated, capped at 12 facts, mapped back to structured incident records, and compared with the current conditions.

**Learning loop.** A reviewer approves an outcome, it is retained in Hindsight, and the next recall uses it. The Learning view shows this.

**Fallback.** If Hindsight is unreachable, OpsLore falls back to a local JSON store and says so in the interface.

`core/memory.py` also contains a `reflect` helper for service-level lessons.

![Hindsight calls and timings](docs/screenshots/03-hindsight-calls.png)

## Applicability score (0 to 100)

A hand-set heuristic, not a learned model:

| Factor | Weight | Tolerance |
|---|---|---|
| Memory pressure | 35 | within 15 points |
| Traffic | 25 | within 50% |
| Version | 20 | same minor version |
| Region | 10 | same region |
| Service and type | 10 | exact |

For a failed precedent, a high score means "today matches the failed fix closely", so the verdict is `DON'T REPEAT`. The interface labels the gauge accordingly.

## Results

A small check on 6 held-out synthetic cases (`python eval.py`, results in `data/eval_results.json`):

| Mode | Correct verdicts |
|---|---|
| Memory off | 0 / 6 (by design: generic mode never gives a specific verdict) |
| Naive top-recall | 3 / 6 |
| OpsLore | 6 / 6 |

This is a sanity check on synthetic data, not a benchmark. The meaningful comparison is naive recall versus OpsLore.

![Learning and evaluation](docs/screenshots/05-learning-eval.png)

## Band integration

`band_agent.py` runs LORE as a remote agent in a Band room (band-sdk, LangGraph adapter, Groq). Tools:

- `analyze_incident`: runs the same recall and evaluation pipeline as the app.
- `ask_memory`: answers from Hindsight recall, and says "no precedent" when nothing matches.
- `record_outcome`: stages a draft only. A human reviewer must reply `APPROVE INC-xxx` before anything is written to memory.

![LORE in a Band room](docs/screenshots/06-band-room.png)

Run it: `python band_agent.py`, add the agent to a room, and mention `@LORE`.

## Run it

```
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

Create a `.env` file (never commit it):

```
HINDSIGHT_BASE_URL=
HINDSIGHT_API_KEY=
GROQ_API_KEY=
BAND_AGENT_ID=
BAND_AGENT_KEY=
```

Then:

```
python seed.py          # stores 10 synthetic incidents in Hindsight (run once)
streamlit run app.py    # the web app on http://localhost:8501
python band_agent.py    # optional: the Band agent
pytest -q               # 13 tests
python eval.py          # the small evaluation
```

Demo accounts (demo only): `oncall / oncall123` and `reviewer / reviewer123`. Only the reviewer can approve outcomes.

## What makes it different

Existing incident tools already recall past incidents. OpsLore is built around four narrower ideas:

1. **Outcome-aware memory.** Every fix is stored with a verified result, including failures.
2. **Condition-aware recall.** Recall finds candidates. An explicit score and a side-by-side diff decide whether the old fix applies today.
3. **Failure-first retrieval.** A tag-filtered Hindsight recall makes sure failed fixes always reach the evaluator.
4. **Honest abstention.** No precedent means "no precedent", never a guess.

It is human-gated (only approved outcomes are learned) and measured (see Results).

## Future and impact

**Why it is feasible.** OpsLore is advisory and read-only, so it needs no production access to start. History can be loaded from postmortems, ticket exports and incident channels through the same `retain` call, and the Band agent works inside the rooms where on-call teams already coordinate.

**Roadmap.**
- Ingest real postmortems and ticket history.
- Learn the score weights from outcomes instead of hand-setting them.
- Add richer conditions such as dependencies and recent deploys.
- Show a confidence level when only one precedent supports a verdict.
- Integrate with the paging and chat tools teams already use.

**Impact we would measure in a pilot:** repeat-failure rate, time to the first useful action, and onboarding time for new on-call engineers. We have not measured these on real incidents yet.

## Scope and next steps

- The data is synthetic: 10 incidents and 6 evaluation cases.
- The applicability score is a hand-set heuristic, not learned from data.
- The evaluation is tiny and is a sanity check, not a benchmark.
- The login is a demo (PBKDF2 hashing), not production authentication.
- The language model sometimes adds generic suggestions beyond the tool output. Those are not from memory.
- Free-tier rate limits on the language model can slow replies.
- One workflow and one persona by design: on-call incident response.

## Tech stack

Hindsight (agent memory), Groq (`openai/gpt-oss-120b`, fallback `qwen/qwen3-32b`; Whisper for voice input), Streamlit, Band (band-sdk with LangGraph), Python.

## Project layout

```
app.py            Streamlit app
band_agent.py     Band remote agent
seed.py           stores the synthetic incidents
eval.py           small evaluation
core/             memory, comparison, decision, chat, audit, voice
data/             synthetic incidents and results
tests/            unit tests
```

## Learn more

- Hindsight: https://github.com/vectorize-io/hindsight
- Docs: https://hindsight.vectorize.io/
- What is agent memory: https://vectorize.io/what-is-agent-memory


