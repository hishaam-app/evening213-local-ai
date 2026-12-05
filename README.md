<p align="center">
  <img src="docs/logo.png" width="560" alt="evening213 local">
</p>

<h1 align="center">evening213 local AI</h1>

<p align="center">
  <b>A place for your AI to live.</b><br>
  Free local models, the AI subscriptions you already pay for, and agents that ask before they act,<br>
  all working together as one team on your own PC.
</p>

<p align="center">
  <a href="#install-with-claude"><b>Install with Claude</b></a> ·
  <a href="../../releases/latest/download/evening213-local-setup.exe">Download for Windows</a> ·
  <a href="docs/ANTIGRAVITY.md">Gemini via Antigravity</a>
</p>

<p align="center">
  <a href="docs/tutorial.mp4"><img src="docs/tutorial-poster.png" width="860" alt="Watch the 50-second tutorial"></a><br>
  <a href="docs/tutorial.mp4"><b>▶ Watch the 50-second tutorial</b></a>
</p>

---

## Install with Claude

The easiest way: just give it to Claude. Open **Claude Code** (in the Claude desktop app, the
Code tab, or in a terminal) and paste this:

```text
Install evening213 local AI for me from https://github.com/hishaam-app/evening213-local-ai
Follow the "Install steps for Claude" section in its README. Ask me before anything that needs admin rights.
```

Claude downloads the latest release, sets up Ollama if you want free local models, picks a model
that fits your graphics card, creates a shortcut and starts the app.

<details>
<summary><b>Install steps for Claude</b> (what Claude does, so you can check)</summary>

1. Download the latest release asset `evening213-local-windows.zip` from
   `https://api.github.com/repos/hishaam-app/evening213-local-ai/releases/latest`.
2. Extract **all** of it to `%LOCALAPPDATA%\Programs\evening213 local AI` (the folder that
   contains `evening213 local.exe` and `_internal`; the exe does not run without `_internal`).
3. Create a Start menu shortcut `evening213 local AI` pointing to `evening213 local.exe`.
   (Alternative to steps 1–3: download and run `evening213-local-setup.exe` from the same release.
   Tell the user Windows SmartScreen may warn because the app is not code-signed:
   *More info > Run anyway*.)
4. Ask the user whether they want free local models. If yes and `ollama` is missing, install it
   (`winget install Ollama.Ollama`, or the installer from ollama.com). Check VRAM with
   `nvidia-smi` and suggest a tool-capable model that fits (for example `qwen3:8b` for 6–8 GB,
   `qwen3:30b-a3b` for 16 GB or more RAM with offloading), then `ollama pull` it after the user agrees.
5. Start `evening213 local.exe`. The app shows a short intro and tour on first start.
6. Optional: if Claude Code, Codex or Google Antigravity are installed, tell the user they can
   connect them under **Accounts** in the app.

The app updates itself from GitHub releases afterwards. Nothing else needs to be installed.
</details>

## Why this exists

You pay for Claude. Maybe for ChatGPT too, or a Google AI plan. And there is a graphics card in
your PC that sits idle most of the day.

evening213 local puts all of it to work **together**: one chat, one team. A smart cloud model
plans, your local models do the heavy lifting for free, and you watch every step. Nothing runs
on your machine without your OK, and nothing leaves it that you didn't send.

It started as an evening project (hence the name). It is free for everyone, people and
companies alike, so that anyone with a PC can have their own AI team, not only the people with a big budget.

## What it feels like

- **Just say what you want.** "Build me a landing page", "clean up this folder", "find the bug".
  The agent runs commands, reads and writes files in its workspace and keeps going until it's done.
- **You stay in charge.** Every command and file change waits for your OK: allow once, allow
  always, or say what to do instead. *Full auto* is there for the tasks you trust.
- **Your subscriptions, finally useful.** Sign in with Claude (Claude Code) or ChatGPT (Codex)
  in the browser, one click each. Gemini runs through [Google Antigravity](docs/ANTIGRAVITY.md).
  API keys work too.
- **Teams that check on each other.** Claude, ChatGPT and Gemini can lead each other and any
  number of local models. If a worker gets stuck, its orchestrator rides in as a little cowboy
  (with its provider's logo as a head), cracks the whip, and gets it moving again. Workers that
  stay stuck get retired, with a bang. Orchestrators never get whipped.
- **Ask for new models in plain words.** "Install a fast coding model and tune it for my PC."
  It looks at your GPU, RAM and disk, asks how you want it (context size, GPU offloading,
  how many workers), downloads it and wires it into your team.
- **See everything live.** Tokens per second and per minute, whether the model is loaded, the
  chain of thought of every agent, and a Swarm Board where agents post, mention and hand off.
- **Architecture Canvas.** Drag models onto paper and connect them into your own agent tree.
- **Emergency brakes.** **Stop** (`Esc`) ends the task. **KILL** (`Ctrl+Shift+K`) kills running
  commands *and* unloads the model.
- **Always up to date.** The app quietly downloads new releases and installs them when you close it.

<p align="center"><img src="docs/team.png" width="860" alt="Team mode with local agents"></p>

## Get started (Windows)

1. Install [Ollama](https://ollama.com/download) for free local models (optional, but that's
   where the free power is).
2. [Download **evening213-local-setup.exe**](../../releases/latest/download/evening213-local-setup.exe)
   and run it. It installs the app for your user (no admin rights), adds a Start menu and a
   desktop shortcut, and starts it.
3. A short intro and tour show you around. Then just type.

> **Windows will warn you.** The app is not code-signed yet (a signing certificate costs money
> every year), so Windows SmartScreen shows *"Windows protected your PC"*. Click
> **More info**, then **Run anyway**. Your browser may also ask whether to keep the download:
> choose **Keep**. The full source is public in this repository if you want to check what it does.

Prefer the zip? Download `evening213-local-windows.zip` from the
[latest release](../../releases/latest), **extract all of it** (right-click > *Extract All*) and
start `evening213 local.exe` inside the extracted folder. Starting the exe directly from inside
the zip, or without its `_internal` folder next to it, fails with *"Failed to load Python DLL"*.

No local model yet? Ask the app: *"Install a good local model for my PC"*.

### Run from source

Needs [Python 3.10+](https://www.python.org/downloads/).

```powershell
start.bat
```

macOS / Linux: `./start.sh`. The app opens at <http://127.0.0.1:7213>.

## Accounts

| Provider | Subscription (sign in in the browser) | Or an API key |
|---|---|---|
| Claude | Claude Pro / Max via Claude Code | [console.anthropic.com](https://console.anthropic.com/settings/keys) |
| ChatGPT | Plus / Pro via Codex | [platform.openai.com](https://platform.openai.com/api-keys) |
| Gemini | Your Google AI plan via [Antigravity](docs/ANTIGRAVITY.md) | [aistudio.google.com](https://aistudio.google.com/apikey) |

Everything is stored only on your PC (`%APPDATA%\evenining213-local\`). Keys are sent only to
the provider they belong to.

## Privacy and safety

- The app listens on `127.0.0.1` only, and every call needs a random per-start token, so no
  website can drive your agents.
- Agents run commands only after your OK, unless you choose *Full auto*.
- The only thing the app fetches on its own is the latest-release info from GitHub (for updates).
  Turn it off in Settings > *Update automatically*.

## For developers

```
app/
  server.py            HTTP server, API, live events (Server-Sent Events)
  core.py              agents, tools, permissions, team orchestration, sessions
  model_tools.py       hardware inventory, Ollama pulls, optimized model variants
  subscription_server.py  Claude Code / Codex / Gemini sign-in and streaming
  antigravity.py       Gemini through Google Antigravity (bridge + relay)
  updater.py           auto-update from GitHub releases
  architecture.py      Architecture Canvas storage and hierarchy rules
  swarm.py, swarm_watchdog.py   Swarm Board, leases, zero-token watchdog
web/                   the interface: plain HTML, CSS and JavaScript, no build step
.agents/skills/        instructions for Antigravity's agent
.github/workflows/     every push to main builds and publishes a release
```

Tests: `.venv\Scripts\python.exe -m unittest discover -s tests -v`
Build: `.venv\Scripts\python.exe build_app.py`

Found a bug or have an idea? Open an issue. The source is public so you can see how it works
and check it for safety; changes to the code are made by evening213.

## What's next

evening213 local AI stays free. Something bigger is on its way: a hosted
evening213 service with its own models that you can plug straight into this app and orchestrate
from here, next to your local team. When it launches, this app learns about it through a normal
update.

If evening213 local AI made your day a little easier, star the repo. It genuinely helps.

## License

Free to use for everyone: private persons, companies, schools and organizations, at home and at
work. Share unmodified copies freely. Not allowed: changing the code, publishing modified
versions, or selling it. What you create with it is yours. Full text: [LICENSE](LICENSE).
