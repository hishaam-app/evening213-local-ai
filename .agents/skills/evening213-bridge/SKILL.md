---
name: evening213-bridge
description: >-
  Use this skill when the user asks to connect, start or link the desktop app "evening213 local"
  with Antigravity, when a conversation was started by evening213 (its title starts with
  "evening213 ·"), or when the user asks why evening213 says Antigravity is not connected.
---

# evening213 bridge

evening213 local AI is a free desktop app that runs AI agent teams on the user's PC.
It uses Antigravity as its Gemini route: each evening213 request becomes an Antigravity
conversation, and the answer goes back through a report file.

## Connect evening213 (user asks "connect evening213")

1. evening213 does this itself: Accounts > Gemini > **Connect** registers and enables the
   Antigravity sidecar **evening213 bridge** (`~/.gemini/config/sidecars/evening213-bridge/`).
2. If evening213 still shows "Starting the evening213 bridge…", tell the user to restart
   Antigravity once or turn the sidecar on in Antigravity's settings.
3. Check: in evening213, Accounts > Gemini shows "Connected · Antigravity bridge running".
   Sidecar logs are in `~/.gemini/antigravity/sidecar_data/evening213-bridge/logs/`.

## Conversations started by evening213 (title "evening213 · …")

- Nobody watches these conversations. Never ask the user questions; decide and finish.
- Follow the "Instructions from evening213 local" section of the prompt exactly, including any
  `<e213_tool_call>` blocks it asks for: evening213 parses them and runs the tools itself.
- When done, write the final answer once into the report file the prompt names. Nothing else goes into that file.

## Rules

- Never print, copy, log or send the values of `ANTIGRAVITY_LS_ADDRESS` or `ANTIGRAVITY_CSRF_TOKEN`.
- Read the task file and write the report file only inside evening213's `bridge/reports/` folder.
