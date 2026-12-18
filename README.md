# redline

**Read what Hermes writes — and fight back in the margins.**

Hermes writes a lot of Markdown and source code for you: reports, plans, docs, analyses, scripts. Reading it in chat is fine. *Reviewing* it in chat is painful — you copy a paragraph or line, paste it, explain which part, hope the agent gets it.

Redline turns Markdown documents and supported source files into a review surface inside Hermes Desktop. Select a sentence or line span. Drop a **comment**, a **question**, or a **change request** right on top of it. Queue as many as you like — or fire one immediately. The whole batch lands back in the chat as a structured message the agent acts on, and the pane live-refreshes as it edits the file.

![redline](docs/banner.png)

## What it looks like

![the review pane](docs/screenshot.png)

- When the agent writes a reviewable Markdown document or supported source file with Hermes file tools, Redline automatically adds its card to the final response; agents can still emit a card manually when needed.
- Clicking a card in the focused chat opens its file in a pane docked beside that chat (rendering an unclicked card performs no passive session write). Card reviews stay strictly bound to their owning chat and gateway profile — switching away hides the card workspace and restores your selected document on return, while manual close disarms that chat until clicked again. The standalone `/redline` workspace and status-bar chip follow the active chat independently through verified session records and click-armed bundles.
- Markdown uses the app's own renderer; source files use numbered lines with optional syntax highlighting and your theme's colors.
- Select any passage → a pill offers ◆ comment · ◇ question · ✎ change request. Drafts stay local (isolated by connection, profile, chat, and file) until you explicitly click **Add to list** or **Send now**.
- Each annotation becomes a floating card over the text. The passage it was made on carries a coloured wash and its marker sits beside those words in the margin, so a thread always shows which passage it belongs to. Threads that land on the same line stack.
- Annotations persist in a sidecar — close the pane, come back tomorrow, your review is still there. With the default `auto` mode a file inside a Git repo or worktree keeps its annotations under `<hermes_home>/redline/annotations/` (so the working tree stays clean); an existing `<file><ext>.redline.json` beside the file keeps being used, and files outside Git use `<file><ext>.redline.json`. Set `REDLINE_SIDECAR_MODE` (`auto` | `central` | `adjacent`) or `plugins.entries.redline.settings.sidecar_mode` to force one.

## The loop

```text
agent writes doc.md
   → ::redline{file="doc.md"} card in the chat
      → you read, select, annotate
         → batch (or single) back into the composer
            → agent edits the file
               → the pane refreshes under you
```

Two ways to send, your call per annotation:

- **Add to list** — accumulate a review, send it as one batch (`Send 4 to Hermes`). The agent answers point by point, numbered to match your boxes.
- **Send now** — one hot take, fired immediately, without touching the rest of the list.

## Why it helps day to day

- **Reviews stop being copy-paste archaeology.** The quote travels with the note; the agent always knows exactly which passage you mean.
- **You review at reading speed.** Comment while you read, decide later whether to send.
- **Long documents become tractable.** A 10-page report reviewed in place beats a 10-message chat thread about it.
- **Nothing is lost.** The sidecar keeps open threads, resolved threads, and what was already sent — across restarts.

## Install

Copy this directory to `~/.hermes/plugins/redline` (or the equivalent plugins directory for your Hermes profile), enable it in **Capabilities → Plugins**, and restart the gateway so the backend routes mount. From the plugin catalog:

```bash
hermes plugins install redline
```

## How it works

Three pieces, no core patches — everything through the Desktop plugin SDK:

| piece | role |
|---|---|
| `desktop/plugin.js` | transcript directive, chat-scoped review workspace, standalone `/redline` route, selection pill, floating cards, margin markers, batch composer |
| `dashboard/plugin_api.py` | tiny FastAPI backend: reads Markdown/source files, persists annotations, and serves cached session-scoped `/recent` |
| `redline_common.py` | stdlib-only shared module: extension sets, fenced-code stripping, skip rules, sidecar resolution |
| `<file><ext>.redline.json` / `<hermes_home>/redline/annotations/*.redline.json` | the annotation list (adjacent or centralized sidecar), yours to keep |

Agent-side hooks remember eligible Markdown/source files written via `write_file` or `patch` and append the card directive automatically at the end of the response. The agent side is otherwise just a message format: a batch arrives as `⁂ redline — review of <path> (N notes):` with numbered `selection:` entries; code selections include `L<n>:` line anchors, which any Hermes agent can act on.

## Workspace roots (gateway host)

The backend allows access through **workspace roots** and exact-file grants on the gateway machine:

1. **`REDLINE_WORKSPACE_ROOTS`** — comma- or `PATH`-separated absolute directories you configure explicitly.
2. **Hermes workspace env** (when set by the gateway): `HERMES_WORKSPACE`, `HERMES_AGENT_CWD`, `HERMES_PROJECT_ROOT`, or `WORKSPACE`.
3. **Agent-written files** — successful `write_file` and supported `patch` operations can grant access to **that exact file** and its `<file><ext>.redline.json` sidecar. V4A patches do not auto-grant access. Grants persist across turns of the originating session and are visible across active sessions on the same trusted gateway, not isolated by session. When the originating session ends, finalizes, resets, or is deleted, its grant is revoked; access remains only if another grant or a configured root covers the file. Writing `Desktop/project/report.md` never grants access to `Desktop/project/unrelated.md`.
4. **Gateway `cwd`** — included only when no explicit/Hermes roots are configured, or when `REDLINE_INCLUDE_GATEWAY_CWD=1`.

If none of the above apply to a path, set `REDLINE_WORKSPACE_ROOTS` (for example to your project checkout on remote gateways).

**`plugins.isolation: host`:** the hook that records agent-written files and the dashboard API then run in different processes, so an in-memory grant cannot cross that boundary. In that mode the backend relies on the configured/Hermes roots (items 1, 2 and 4); the agent-written-file path only works with `plugins.isolation: in_process` (the default).

Paths under `HERMES_HOME` (from `HERMES_HOME` or `~/.hermes`) and well-known sensitive filenames (for example `auth.json`, `.env`, private keys) are blocked unless you explicitly opt in with `REDLINE_ALLOW_HERMES_HOME=1` or `REDLINE_ALLOW_SENSITIVE_PATHS=1`.

Sidecar writes validate the source through its open directory, and use that same directory for adjacent storage. Central storage opens the profile’s annotations directory separately. Operations are relative to directory handles (POSIX `dir_fd` or native Windows local-drive handles); the storage walk rejects symbolic links and reparse points. The guarantee is directory identity, not ongoing path containment. If secure operations are unavailable, writes fail rather than falling back to path-only replacement. This is not a sandbox.

## Disclosure

- Reads local `.md`/`.markdown` or supported source files allowed by workspace roots or exact-file grants (max 1 MB per file) and stores annotations centrally or beside the reviewed file according to the storage mode. Missing files surface a dedicated missing-file notice, while policy or read rejections display structured backend error detail instead of hanging on a loading state. Reviewed paths and sidecars live on the gateway host, not the Desktop client machine (relevant when using a remote gateway). It is a local review tool, not a sandboxed document service.
- No network calls beyond the local Hermes gateway. No credentials touched. No telemetry.
- The pane polls the backend every 3 s while open so agent edits show up live.
- The `transform_llm_output` hook modifies the final agent response by appending a `::redline{file="..."}` directive after an eligible Markdown or source file is delivered. Hermes renders that trailing directive as the review card, using the same directive mechanism as core previews.

## Supported files

Markdown: `.md`, `.markdown`. Source/config: `.py`, `.sh`, `.ps1`, `.psm1`, `.js`, `.mjs`, `.cjs`, `.jsx`, `.ts`, `.tsx`, `.html`, `.svg`, `.css`, `.scss`, `.c`, `.h`, `.cpp`, `.go`, `.rs`, `.rb`, `.yaml`, `.yml`, `.json`, `.toml`, `.xml`, `.ini`, `.cfg`, `.sql`. Source files render as numbered lines; batch selections carry `L<n>:` (or `L<start>-L<end>:` for a multi-line selection) anchors.

A turn that writes several reviewable files appends one multi-file directive: `::redline{file="a.md", file_1="b.md", file_2="c.md"}` (up to 8, in write order); the pane shows a folder-grouped file browser entry per file. A `::redline{` quoted inside a fenced code block does not suppress the automatic card.

## Known limits

- One annotation card open at a time (click a margin marker to switch).
- A thread that has been sent but not closed keeps a faded wash, so what is still in flight stays visible while you read.
- Anchors are matched against the rendered text, so a passage edited beyond recognition loses its wash and its marker falls back to the block margin. Selections are stored with their offsets, so a repeated phrase anchors to the occurrence you selected; where only the quote is available (older sidecars, or offsets that no longer fit the text) matching takes the first occurrence.
- Markdown renders through the chat's own renderer — tables, lists, code blocks yes; syntax highlighting depends on the chat provider.
- Block anchors are paragraph indices captured at annotation time, so the pane looks for the passage in that block first and then outward from it. If the words themselves are gone, the thread keeps its quote and falls back to a margin slot.

MIT licensed. Feedback and forks welcome.
