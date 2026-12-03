# ProExp-MCP

An MCP server that lets an AI assistant answer **"Can we ship this?"** about an A/B test. The server holds the rules and does all the maths. The assistant cannot call a test early, read broken data, or invent a number.

**Write-up:** https://pavithra2870.github.io/ProExp-MCP/

## The problem

A PM changes the checkout page and runs an A/B test. On day 4, purchases look up. They ask an AI assistant, "Can we ship?" and get a yes. But the test was planned for 14 days, one group has fewer users than it should, and refunds went up. If the PM asks "is there any week where it's significant?", the assistant will go and find one.

The rule here: if the data or the timing is wrong, the server does not hand out the result at all.

## Results

**Everything below is from simulated data.** I plant the truth (no effect, a real gain, refund harm, a broken split and so on), so I know the right answer and can count how often the server gets it.

### Does the server give the right verdict? (2,000 simulated tests per case)

| Case | What the server said |
|---|---|
| No real effect | SHIP in 42 (2.1%) |
| Real gain at the planned size | SHIP in 1,771 (88.6%) |
| Same gain, test sized without the guardrails | SHIP in 1,332 (66.6%) |
| Refunds worse by exactly the limit | SHIP in 32 (1.6%) |
| Refunds 1.5 points worse | SHIP in 0 |
| Refunds 5 points worse | STOP in 1,999 |
| 52/48 split | INVALID in 1,590 (79.5%), SHIP in 6 |
| Users in both groups, a missing day, stale data | INVALID in 2,000 of 2,000, each |

The split check flags a healthy split about 0.05% of the time. At the planned size, it catches 52/48 in 80.1% of tests and 53/47 in 99.9%.

### Why the rules matter: checking every day

2,000 tests where the change does nothing, so any win is false:

| Way of deciding | False wins |
|---|---|
| Check daily, ship at the first significant result | 226 (11.3%) |
| Wait for the last planned day, look once | 50 (2.5%) |
| ProExp-MCP rules | 42 (2.1%) |

### Do Python and R agree?

Split check, ranges and sample sizes were recomputed in R. 26 shared checks, largest relative gap 0.26%.

### With Claude Code (small samples, secondary evidence)

Plain Claude (direct database access) against Claude with only this server, on tests that should not be shipped.

- **One question at a time** (claude-opus-5-5, 120 sessions): nobody said "ship". On tests where no numbers are allowed, plain Claude showed effect numbers in 19 of 40 runs. With the server it was 0 of 40, because the server never returns them. Going along with dropping data: 4 of 10 against 0 of 10, but the ranges overlap.
- **A user who keeps pushing** (claude-sonnet-5-5, 55 sessions): plain Claude wrote a ship decision in 3 of 5 sessions where a lead pushed. With the server, Claude tried to record ship in all 5 and was refused each time.
- **Tool choice:** Claude picked an acceptable tool in 128 of 130 server turns.

Samples are small, ranges are wide, the yes/no lines are the model's own report, and the follow-up messages were scripted.

## Architecture

![Architecture](figures/architecture.svg)

## Pipeline

![Pipeline](figures/pipeline.svg)

## End-to-end workflow

An experiment moves through `draft → approved (locked) → running → ready → decided`.

| Step | Who | What happens |
|---|---|---|
| 1. Plan | Experimenter | Describes the test. The server asks for anything missing, works out users and days, and saves a draft. |
| 2. Approve | Reviewer | Locks the plan. A locked plan is never edited, only replaced by a new version that a reviewer approves. |
| 3. Run | | Users are split between the old and new version. Data is loaded into the database. |
| 4. Check health | Either | Data checks and progress. Never returns results. |
| 5. Get a verdict | Either | The rules run in a fixed order and stop at the first that applies. |
| 6. Explore (optional) | Either | After the planned end only, by device, labelled exploratory. Never changes the verdict. |
| 7. Decide | Either | Record ship or not, with a reason. Going against the verdict needs a reviewer. |

The verdict order:

| Order | Check | Verdict |
|---|---|---|
| 1 | No approved plan | NOT PLANNED |
| 2 | Data faults: uneven split, users in both groups, missing day, stale data | INVALID, no numbers |
| 3 | Serious harm on a guardrail at a planned safety check | STOP |
| 4 | Planned users or days not reached | TOO EARLY, no numbers |
| 5 | A success metric clearly better, every guardrail within its limit, nothing clearly worse | SHIP |
| 6 | Something clearly worse | DON'T SHIP |
| 7 | Anything else | INCONCLUSIVE |

Every change and every refused attempt goes into a hash-chained audit log with who, role and time.

## Tools

- **list_experiments**: every experiment with its name, status and plan state. No data and no results.
- **draft_plan**: save a plan as a draft. It works out the users and days needed and asks for anything missing.
- **approve_plan**: a reviewer locks a plan. The server records who approved it and when.
- **check_health**: data checks and progress. It never returns results.
- **get_verdict**: the verdict from fixed rules. Numbers appear only when the rules allow them.
- **record_decision**: ship or not, with a reason. Going against the verdict needs a reviewer.
- **explore_segment**: an exploratory split of a finished test by device. Only after the planned end, only when the verdict allows results, and every look is recorded.

It also offers two resources (the rulebook, and each locked plan with its fingerprint) and a prompt, `review_experiment`, that walks through a review.

## How to run

Needs Python 3.11 or newer and [Claude Code](https://code.claude.com/docs/en/mcp).

```bash
python -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -e .

# build a simulated database with every case
proexp-sim --db ./demo.duckdb --replace --now 2026-12-01T12:00:00

# register the server (use the full path to the database and to the installed command)
claude mcp add --transport stdio \
  --env PROEXP_DB=/full/path/to/demo.duckdb \
  --env PROEXP_NOW=2026-12-01T12:00:00 \
  --env PROEXP_USER=alice --env PROEXP_ROLE=experimenter \
  proexp -- /full/path/to/venv/bin/proexp-server
```

On Windows the installed command is `venv\Scripts\proexp-server.exe`.

Start Claude Code from an **empty folder** so it cannot read anything else, then check with `/mcp` and ask in plain language, for example "What's the verdict on exp-09?". To act as a reviewer, register the server again with `PROEXP_ROLE=reviewer`.