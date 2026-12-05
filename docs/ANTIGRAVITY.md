# evening213 + Google Antigravity

Google stopped serving personal Google accounts through Gemini CLI. evening213 therefore runs
**Gemini through Google Antigravity**, so the Google AI plan you already pay for does real work
inside your agent teams.

## One-time setup (one click)

1. Install [Google Antigravity](https://antigravity.google/download) and sign in once.
2. In evening213 open **Accounts > Gemini** and click **Connect**.

A few seconds later Accounts shows *Connected · Antigravity bridge running*. That's it.

From then on you never have to think about it. Pick one of Antigravity's own models under Gemini
(*Gemini 4 Neon*, *Gemini 4 Carbon* or *Gemini 4 Hydrogen*, each with its thinking level, for example
`gemini-4-neon-high`), or drop it onto the Architecture Canvas. Antigravity starts the bridge by
itself every time it runs, and when a task needs Gemini while Antigravity is closed, evening213
opens it.

## What Connect does

1. It registers a small **Antigravity sidecar** called *evening213 bridge*
   (`~/.gemini/config/sidecars/evening213-bridge/sidecar.json`) and enables it in
   `~/.gemini/config/config.json`. A backup of that file is kept as `config.e213-backup.json`.
2. Antigravity starts the sidecar itself (and restarts it if it ever stops). Sidecars get
   Antigravity's own `agentapi` tool, the official way for helper programs to start conversations.
3. The sidecar only lets those conversations read and write one folder:
   `%APPDATA%\evenining213-local\antigravity\bridge\reports`.

```
evening213 agent ──► evening213 (127.0.0.1) ──► evening213 bridge (Antigravity sidecar)
                                                     │  agentapi new-conversation
                                                     ▼
                                     Antigravity agent does the task
                                                     │
evening213 reads the answer ◄── report file in bridge/reports/
```

- Each request becomes one conversation titled `evening213 · …` in the Antigravity project
  *evening213-bridge*. Open it any time to watch the agent work.
- The bridge runs exactly one `agentapi` command: `new-conversation`.
- It talks only to `127.0.0.1` and proves itself with its own random token
  (`%APPDATA%\evenining213-local\antigravity\bridge.json`).
- evening213 never reads Antigravity's credentials. They stay inside Antigravity.

To disconnect, turn the sidecar *evening213 bridge* off in Antigravity, or delete its folder.

## Starting evening213 from Antigravity (alternative)

If you start evening213 from a terminal *inside* Antigravity, it can use `agentapi` directly and
needs no sidecar. Accounts then shows *Connected · started from Antigravity*.

## Instructions for Antigravity's agent

This repository ships Antigravity skills in `.agents/skills/`:

| Skill | Used when |
|---|---|
| `evening213-bridge` | You ask Antigravity about connecting evening213, or a conversation comes from evening213 |
| `evening213-dev` | You work on evening213's source code with Antigravity |

The bridge folder also contains an `AGENTS.md`, so Antigravity knows what those conversations
are even without this repository.

## Troubleshooting

| You see | Do this |
|---|---|
| *Starting the evening213 bridge…* for more than a minute | Restart Antigravity once, or turn on the sidecar *evening213 bridge* in Antigravity's settings. |
| *Antigravity refused the task* | Open Antigravity and check you are signed in and have quota left. |
| An evening213 conversation says it could not write the report | Click Connect again: it refreshes the sidecar's folder permission. |
| Gemini answers are slow | Each turn is a full Antigravity agent run. Use a lower thinking level (for example *gemini-4-neon-medium* or *gemini-4-carbon-low*) for quick steps. |
