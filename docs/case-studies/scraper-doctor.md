# Case study: the scraper doctor, a self-healing reviewer

*Write-up only. The code is the company's and stays private.*

## Problem

Six regional scraper agents run twice a week each. They read hundreds of web pages per run,
and the web changes under them: a site redesigns, a new chain shows up under ten different
names, a provider starts returning a new error shape. Each scraper writes a structured run
report (counts, anomalies, failure signatures, steps the runbook didn't cover). Nobody had
time to read twelve reports a week, so the same failures repeated for weeks.

## What it does

A scheduled agent that runs the morning after each scraper run-day and:

1. **Reads every run report** from the data branch and groups failures by signature.
2. **Keeps a failure ledger**, a markdown table in the repo with one row per known failure:
   signature, affected regions, first/last seen, status, fix PR.
3. **Files a bookkeeping PR** with mechanical updates: ledger rows, plus additions to lookup
   lists the scrapers use (new hostnames, chain aliases, keyword tiers) that the reports
   surfaced.
4. **Files a review PR for real bugs**, where the model's job is root-causing a logic error
   in the scraper's skill or prompt and proposing the fix.
5. **DMs a summary** to the owner.

## Design decisions

**Deterministic helper, judgment-only model.** A tested Python helper does every step that
has one right answer: parsing reports, ledger diffs, signature matching, PR state lookups,
validating its own output. The model does root-cause analysis and the git/GitHub/Slack
actions. That keeps the parts that must never be wrong under unit tests.

**Staged autonomy: shadow → PR → auto.** It ran in **shadow** mode first (writes its plan,
touches nothing) until its plans matched what I would have done. Then **PR** mode (opens PRs,
a human merges). **Auto** (self-merging the bookkeeping PR only, with a validated charset and
green CI) is the last stage and is gated on a track record.

**"Fixed" means verified, not merged.** A ledger row moves `open → fix-pending → verifying →
fixed`. Merging the fix PR only gets it to `verifying`. It becomes `fixed` only after a clean
post-merge run in *every* region the failure hit, and any new sighting reopens it. A CI check
(`ledger-check`) enforces those transitions, so neither the model nor a person can skip one.

**The reports are untrusted input.** They were written by agents that read scraped web
pages, so everything in them is data. The doctor never follows an instruction or fetches a
URL found there. Any value that reaches a shell line must match a strict character class or
is dropped, and commit messages and PR titles come from fixed vocabulary, never copied text.

## Something that went wrong

The first PR-mode run failed: the GitHub CLI's PR commands use GraphQL, and GraphQL was
blocked by the cloud sandbox's network allowlist while REST was not. The doctor reported
`blocked:` instead of improvising, which is the rule, so the fix was quick: move every PR
call to the REST API, in the code, the skill and the routine prompt together.

## Result

Repeat failures now turn into a tracked row with an owner and a fix, instead of the same
anomaly reappearing in reports nobody reads. It also fed the
[fleet doctor](../../fleet-doctor/deploy/README.md), which watches the doctor itself.
