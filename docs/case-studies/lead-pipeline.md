# Case study: a signal-driven lead pipeline run by agents

*Write-up only. The code, prompts, sources and lists are the company's and stay private.*

## Problem

A small sales team selling to local businesses needed a steady supply of prospects who had
a *reason to buy now*, not a static list. The strongest buying signal turned out to be a
**staffing gap**: a business hiring for the exact role the product helps with. Business data
vendors don't sell that signal fresh, and the team had no engineer for data work.

## Shape of the system

```mermaid
flowchart LR
  subgraph Signals
    A[Job-posting aggregator<br/>6 regional scrapers, 2x/week]
    B[Public business registry<br/>weekly new-business feed]
  end
  A --> C[Qualify + dedupe<br/>chains, repeats, tiers]
  B --> C
  C --> D[Enrichment waterfall<br/>fixed quota per run, deferrals ledger]
  D --> E[Independent email check]
  E --> F[(Data branch<br/>leads + run reports)]
  F --> G[Outreach sync<br/>routes by mail provider, holds, cleanup]
  G --> H[Sending platform]
  F --> I[Scraper doctor]
  F --> J[Fleet doctor]
```

- **Signals.** Six regional scraper agents, each on its own schedule, read job postings
  through a search aggregator (scraping job boards directly was blocked; the aggregator
  covers them cheaply). A separate weekly agent reads a public government registry for newly
  registered businesses.
- **Qualify and dedupe.** The same business appears under many names and postings repeat for
  weeks, so each run checks against a ledger before spending anything on it.
- **Enrichment waterfall.** Contacts come from several providers tried in order. Each run gets
  a **fixed quota**; leads over quota are written to a deferral ledger and picked up next
  run, so a busy week can't drain a month of credits.
- **Verification.** An email counts as good only after an independent check. Provider
  "verified" flags weren't enough: about 12% of them bounced.
- **State in git.** Leads and run reports are committed to a dedicated data branch. Every
  change is auditable, and other agents read it without a database.
- **Outreach sync.** A routine moves verified leads into the sending platform. It routes each
  lead by its mail provider into separate campaigns (deliverability differs), holds leads that
  can't be sent safely yet, and deletes finished leads to stay under the platform's
  stored-lead limit.

## What I learned

- **"It ran" is not "it worked."** The worst outages were runs that finished green and did
  nothing: a sending cap hit, a lead source run dry, a provider outage that halved output.
  That led to the `did:/noop:/missing:` outcome lines in [agent-safety.md](../agent-safety.md)
  and to the fleet doctor's zero-output check, which names the funnel stage that hit zero.
- **Quotas set the pace, not agent count.** Running more agents in parallel only spends the
  credits faster.
- **Measure the signal.** Comparing trigger types against deal outcomes showed the
  staffing-gap trigger clearly beat the others (event-based and competitor-based triggers
  underperformed), so effort moved there.
- **Rate-limited providers belong in the foreground.** A paid loop run in the background hit
  the sandbox's per-command time limit and lost work. Now loops are chunked under ~90 s and
  checkpointed per item.
