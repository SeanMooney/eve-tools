# Development principles

Use this guide when designing a feature, a bug fix, or a refactor. The [CLI design](design.md) defines the command contracts. The [architecture guide](architecture.md) shows where those contracts are enforced.

## Start here

| Work | First question | Evidence to look for |
|---|---|---|
| New feature | What should the player or the caller be able to do? | A concrete command and its expected output, file, or decision. |
| Bug fix | Where does the result first depart from the expected behavior? | An input that reproduces the failure and a check at the interface that matters. |
| Refactor | What becomes easier to trace or maintain? | A smaller or clearer implementation with the same observable behavior. |

Before settling on a design, identify the affected contracts. A change to import stdout, a saved snapshot, or a documented flag can break users even when pricing tests pass. Choose the smallest complete change, then decide how you will verify it. Use the principles that bear on the decision.

## Principles to use by default

| Principle | What it means here |
|---|---|
| Outcome-Oriented Execution | State the observable result first. When Multisell moved under `market sell`, success included the help, examples, and pipe behavior. Decide compatibility explicitly when changing a published command or format. |
| Experience First | Work through what the player does next. Recommend buyback when the data supports it and explain a blocked import. Design for terminal, clipboard, and JSON users. |
| Minimize Reader Load | Make it easy to trace where a value comes from. Group order comparisons in one table and give exceptional orders their own notes. Remove code that only forwards a call. |
| Laziness Protocol | Reuse the settings resolver, ESI cache, and output helpers when they fit. Consolidate a decision if several callers need the same rule. |
| Foundational Thinking | Establish data meanings before adding logic. Quantity, ownership, freshness, and price units affect the answer. |
| Model the Domain | Represent states that require different decisions. Unknown ownership, zero outstanding orders, and expired data have different consequences. Keep decisions and actual exports separate. |
| Type System Discipline | Use `Decimal` for amounts and rates. Give repeated records named fields where that prevents mistakes. Validate external values when you parse them. |
| Boundary Discipline | Validate clipboard quantities, TOML settings, ESI pages, and snapshots at entry. Give pricing logic normalized inputs. |
| Test Behavior, Not Implementation | Assert what users and callers observe. Cover the price, output stream, exit status, or file preservation that would expose a regression. |
| Prove It Works | Run the command or inspect the artifact that fulfills the task. Say whether you verified with fixture data or live ESI. |
| Make Operations Idempotent | Make refresh, migration, and sync safe to retry. Re-reading a wallet page must never double-count a fill. A failed refresh should preserve the last complete generation. |

## Principles to use when they fit

| Situation | Principle and use |
|---|---|
| A symptom appears far from the source | **Fix Root Causes.** Trace a stale Jita quote to the freshness decision for that order. Keep the legitimate stale-data check and narrow its effect. |
| Several attempts share the same failure | **Attack the Premise.** Test the shared assumption before another fix. For clearance, check whether regional volume is a usable demand estimate before changing a cutoff. |
| A number drives a decision | **Explain the Number.** Show the units, assumptions, and comparison set. Separate cache hits when measuring refresh speed. |
| Several commands or formats change | **Sequence Work into Verifiable Units.** Check the pricing rule, then the command, then its output. Use one focused check for a small fix. |
| A requirement changes how the model works | **Redesign from First Principles.** Distinguish the importer's full-DST freight rate from the seller's whole-trip bill. Follow that distinction through calculations and reports. |
| A new design has a lasting cost | **Exhaust the Design Space.** Compare a few concrete options. Sample terminal output can settle a table design. |
| An internal helper has a replacement | **Migrate Callers Then Delete Legacy APIs.** Move callers together when you control them. Review compatibility before removing a documented command or saved format. |
| An old path or output duplicates a replacement | **Subtract Before You Add.** Check current consumers and verify the replacement before deleting it. |
| Verification keeps repeating | **Build the Lever.** Add a reusable fixture or script when it saves repeated work. Use an existing test when it already expresses the check. |
| A mistake recurs | **Encode Lessons in Structure.** Prefer a focused test or a code change. Keep `AGENTS.md` for routing and brief guidance that tests cannot express. |
| Concurrent work shares state | **Separate Before Serializing Shared State.** Partition private caches by character or owner. When writers share a SQLite database, use transactions or a lock and test interrupted updates. |
| A large change needs many sources | **Guard the Context Window.** Read files relevant to the decision and summarize the evidence you need. |
| A decision is routine and reversible | **Never Block on the Human.** Proceed within scope and state material assumptions. Ask when product direction, permissions, or irreversible changes require it. |

The tests most often relevant to market changes cover [listing recommendations](../tests/test_market_sell.py), [order checks](../tests/test_market_orders.py), and [refresh](../tests/test_market_refresh.py).

## Source

The guide adapts all 24 `principle-*` skills in the local `../plugins/pstack/skills/` checkout at commit `f99500fa`. [PStack principles guide](https://github.com/cursor/plugins/blob/f99500fad55ea7f3fd1e54fc392364c0762321bc/pstack/docs/guide/08-principles.md) · [Individual skills](https://github.com/cursor/plugins/tree/f99500fad55ea7f3fd1e54fc392364c0762321bc/pstack/skills)
