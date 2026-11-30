# Agent and skill conventions

The fleet lives in one monorepo. Agents and skills are **declarative folders** at the repo
root; a dashboard discovers them from GitHub and a worker runs them, with no per-agent
registration step. These are the folder contracts.

## Agents

An agent folder is a runtime-neutral declaration: instructions, a tool allow-list, and
input/output schemas. The runner executes it with no per-agent code.

```
agents/<agent-id>/
  config.json          # id, name, description, status (+ optional model, limits)
  prompts/
    instructions.md    # the system prompt (editable from the dashboard)
  tools/
    manifest.json      # the tool allow-list (required)
    <name>.ts          # optional: tools specific to this agent
  schema/
    input.ts           # exports `inputSchema` (zod, required)
    output.ts          # exports `outputSchema` (zod, required)
  index.ts             # optional: beforeRun / afterRun hooks only
```

- **`<agent-id>`** is kebab-case, permanent, and equals `config.json`'s `id`. It is the
  registry's primary key, so a rename retires the old agent and registers a new one.
- **`config.json`**: `status` is `active`, `draft` or `paused`; the runner refuses to queue a
  paused agent. `model` and `limits` (`maxToolCalls`, `maxTurns`, `timeoutSeconds`) are
  optional, with runner defaults.
- **`tools/manifest.json`** is an allow-list. Anything not listed has no path to being called.

  ```json
  {
    "mcp": { "web": ["scrape", "search"] },
    "integrations": ["crm"],
    "local": ["eventLogin"]
  }
  ```

  `mcp` maps an MCP server to allowed tool names; the runner connects only those servers.
  `integrations` names shared tool modules (one per external system); their handlers read
  API keys from the worker environment, never from the manifest. `local` names tools from
  this agent's own `tools/*.ts`.
- **Schemas**: the runner validates input against `inputSchema` before any work (invalid
  input fails the run immediately, no retry). It builds a `submit_result` tool whose input
  schema *is* `outputSchema`; the run succeeds only when the agent calls it. A loop that ends
  without `submit_result` fails, so "done" is structural, not a claim in prose.
- **Where files are read from**: `instructions.md` is fetched live from GitHub at run time,
  because dashboard edits commit straight to `main`. Everything else is imported from the
  worker's checkout and changes only through PR + merge.

### Agents backed by a cloud routine

Some automations run as Claude Code cloud routines (scheduled, billed to the subscription)
rather than through the worker. Their folder exists so they show on the dashboard with the
rest. Two variants:

- **Repo-sourced (preferred).** The routine's own prompt is a short bootstrap that reads
  `agents/<id>/prompts/instructions.md` from its clone of `main` and follows everything below
  a marker. A merge changes the next run with no routine update. Hard safety rules (allowed
  channels, secret handling) stay in the bootstrap so the file can't loosen them.
- **Routine-sourced (mirror).** The prompt lives only in the routine config, and
  `instructions.md` is a mirror. Whenever the live prompt changes, the mirror is updated and
  committed in the same change; there is no automatic sync, and a stale mirror fails silently.

## Skills

A skill is a set of instructions Claude reads to do one job, plus any scripts it needs.

```
skills/<skill-id>/
  config.json     # { id, name, description }
  SKILL.md        # the real instructions (editable from the dashboard)
  reference/      # optional supporting files
  scripts/        # optional helper scripts (deterministic steps live here, with tests)
```

Same id rules as agents. No `status` field. Adding one is: create the folder, write
`config.json` and `SKILL.md`, push to `main`. A GitHub webhook syncs the registry and the
card appears on the dashboard.

## The split that runs through everything

Wherever possible a skill's **deterministic steps live in a tested script**, and the model
does only what needs judgment. The fleet doctor is the extreme case: the model only copies
logs into files, and all judging happens in Python with 150+ unit tests. That split is what
makes an agent's behavior reviewable, testable, and safe to point at untrusted input.
