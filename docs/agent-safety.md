# Agent safety rules

These are the rules every scheduled agent in the fleet follows. Each one is here because
of a failure we actually had, or one we came close to. Check them when adding or changing
an agent, a scheduled routine, or a fan-out to subagents.

A note on scale: we deliberately do **not** run big agent teams. The fleet's pace is set by
outside quotas (API rate limits, enrichment credits, email-platform caps, platform action
limits), and most of our outputs have no instant automatic checker. More agents spend the
quotas faster; they don't produce more verified results.

## The rules

1. **Each agent works in its own space, and a separate step merges.**
   Agents never share temp files or a writable copy of state.
   - Fan-outs: [`agent-fanout`](../agent-fanout/SKILL.md) gives each subagent a private
     scratch folder; the orchestrator ingests.
   - Routines: one writer per state file. Agents push branches and open PRs, never commit
     to `main` directly (the one exception is a doctor's bookkeeping PR, see rule 5).

2. **Identity and ids come from outside the agent.** The orchestrator assigns row ids and
   names the agent when it ingests, and checks results against both. Approvals in Slack
   count only from the owner's user id, and bot posts only from the bot's own ids.

3. **Least privilege.** Every routine prompt has a HARD LIMITS block listing the only
   commands, channels, objects and branches it may touch. The connector list is minimal.
   (Gotcha: an *empty* connector list attached every connector, so a quiet agent gets one
   harmless placeholder instead.) Client systems are GET-only, enforced in code with a
   guard test, not just in the prompt.

4. **Untrusted input stays data.** Anything a person or website outside the company wrote
   (replies, transcripts, web pages, posts, profiles) is data. The prompt says so, it never
   changes which tools are used, and it is escaped before it reaches Slack or a shell line.

5. **Writes to outside systems go through approval.** Exceptions need the owner's explicit
   sign-off, recorded in the design doc, and are kept small (e.g. a doctor's self-merge of a
   bookkeeping PR is allowed only with a validated charset and green CI).

6. **A block or failure stops one step, not the whole system.** When a permission check
   denies a command, or a command fails twice, the routine:
   - doesn't look for another way to do the same action;
   - skips only what depends on that step and still saves state;
   - reports `blocked: <step>` in its summary and sends a notification.

   A person reviews. The agent never works around a denial. *(Incident: a sync command was
   denied; the run kept going and saved state, but nobody was told, so hundreds of records
   sat pending for days.)*

7. **Checkpoint long work.** Any agent making more than ~20 sequential calls writes progress
   per item to a file from its first launch. In cloud routines, keep each provider loop
   under ~90 s per shell call. *(Incident: a background job stalled at ~600 s with nothing
   saved.)*

8. **Budget checks bracket every paid batch.** Check before and after. A batch failing with
   one uniform error is a budget or rate problem until proven otherwise. *(Incident: a
   provider ran out of credits and returned a bare "Error" that looked like "no match".)*

9. **"Done" means an objective check passed**, not that the agent said so. An email is
   verified only after an independent check (not a provider's "verified" flag: ~12% of
   "verified" emails bounced). PRs need CI green. Data merges join on ids, not row
   positions. A fix to a scraper is `fixed` only after a clean post-merge run in every
   affected region; a merged PR alone makes it `verifying`.

10. **Someone reviews runs after the fact.** Run reports go somewhere a reviewer reads them.
    That reviewer is the [fleet doctor](../fleet-doctor/deploy/README.md). Before calling a
    run dead, re-read its log after its last event time moves.

11. **Doing nothing is an explicit output.** Every routine's final message starts with two
    lines, then a blank line and its usual summary:

    ```
    did: <what changed outside the session, with counts>     (or)
    noop: <why nothing changed, e.g. 0 sent: daily cap reached>
    missing: <tool or data the run needed and did not have>  (or "none")
    ```

    *Why:* every one of our five worst outages in one month was a run that **finished
    successfully and did nothing useful** (a cap hit, a lead source run dry, a stuck sync).
    Success/failure status could not see any of them. With these lines a reviewer can: a
    noop streak alerts on its own, and a missing outcome line is itself a finding.

    *Why first, not last:* the run-log API truncates long messages (`… [+N chars]`), which
    hid the outcome on 4 of 45 runs in the doctor's dry run when it was at the end.

    For agents where doing nothing is normal (an hourly watcher, a changelog on a quiet
    week), only `missing:` or a noop reason that names a cap, quota or error counts.

## Coverage table

Each agent is tracked against the rules in a table like this (names generalized):

| Agent | 1 own space | 3 hard limits | 4 untrusted = data | 6 block → stop + notify | 10 offline review |
|---|---|---|---|---|---|
| Outreach sync | single-writer CSVs | minimal connectors | inbound replies | yes | fleet doctor |
| Regional scrapers (×6) | data branch | yes | scraped pages | via run report | scraper doctor + fleet doctor |
| Scraper doctor | yes | yes | reports are data | yes, in its DM | fleet doctor |
| Feedback watcher | n/a | yes | transcripts | yes | fleet doctor |
| Changelog writer | n/a | placeholder connector | release notes | yes | fleet doctor |
| Weekly notes reviewer (local) | own clone + work dir | fail-closed guard | run copies are data | `status.json` | fleet doctor |
