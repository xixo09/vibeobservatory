# Known issues

Issues known in `0.2.0`. Reports and fixes are welcome on [GitHub](https://github.com/xixo09/vibeobservatory/issues).

## Setup and discovery

- **The first-run setup may not list Claude Code** although Fleet shows its sessions afterwards. The cause is still being investigated; the homes can be checked with `vibeobservatory agents` and managed later in Settings.
- **One T3 backend at a time.** When T3 Desktop has both a Windows and a WSL backend, only one database is read (the native one when it exists).
- **macOS has not been tested.** Orca and Herdr have been checked running in WSL, not natively on Windows or macOS. Herdr socket polling and Windows named pipes are not implemented.

## Sessions and attribution

- **Codex subagents from before multi-agent v2** (rollouts without `ordinal`, such as Codex CLI 0.126) are recognised as subagents but still count the token usage copied from their parent's history, because those files do not mark where the child's own lines begin.
- **Herdr can attach a session to the wrong pane.** Herdr 0.9.5 has been seen recording a session id under a pane of another workspace, replacing the previous one. Observatory shows what Herdr recorded, as `observed`.
- **Herdr workspaces without a worktree** can show two sessions of the same workspace as two groups with the same title.
- **Orca automations and bots are not identified as such.** Each automation run creates its own worktree, so every run appears as a separate Orca group.
- **Terminals that change directory on start** (for example a shell profile that runs `cd ~`) report their home folder as the working directory; they are still grouped by their Orca or Herdr context.

## Actions and map

- **Commands are stored truncated to 400 characters** (`max_target_chars`), so actions that appear only later in a long command or inside a script do not light up their activity icon.
- **Older Codex sessions** (for example from the VS Code extension, without `item_completed` events) show tokens but few recorded actions.
- **Codex and Antigravity subagent launches** carry no `parent_tool_use_id`, so the map's agent group cannot deduplicate them against the subagents themselves.
- **Without T3 Code**, the Map's thread selector can report 0 threads while it lists sessions, and the detail page of a Codex terminal session can show an empty title.

## Quota

- **Codex quota** comes from rollouts only; the `codex app-server` fallback is not used.
- **Antigravity command queries** support its default local home only.
- **On Windows, Linux home paths** (such as WSL homes) are shown with backslashes in the quota account detail.
