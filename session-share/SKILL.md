---
name: session-share
description: Share Codex, Orca or T3 Code conversations, whole or a chosen range of turns, as self-contained redacted web pages. Use when the user asks to share or export this session or a past one (to HTML or a public link), share only part of it (from one question to another, or just today's turns), preview before publishing, or update, list, or revoke a shared link.
---

# Session Share

Export a Codex, Orca or T3 Code session to a self-contained static HTML bundle (`index.html`, `./assets/`, `./visuals/`) with secret/path redaction, image lightbox, and table of contents, then publish, update, or revoke it via the configured publisher.

A share covers a **range** of turns. A turn is one user question plus everything up to the next question.

## Runtime Command

Run `scripts/share_session.py` relative to this skill directory, with `--json` whenever you parse the output:

- **Windows**: `$env:PYTHONUTF8='1'; py -3 scripts/share_session.py <subcommand> ...` (Git Bash: `PYTHONUTF8=1 python scripts/share_session.py ...`)
- **macOS / Linux**: `python3 scripts/share_session.py <subcommand> ...`

If `~/.orca/session-share.json` does not exist yet, read [references/publishers.md](references/publishers.md) (and [references/self-host-caddy.md](references/self-host-caddy.md) for SSH + Caddy hosting) to configure a publisher first, or run `preview` for local HTML output.

## Workflow

1. **Locate the session**
   - "This session" → `--session current`: in Codex or T3 Code this selects the running thread. In Orca it selects the active conversation. `current` leaves out the trailing request to share (pass `--keep-last-turn` to keep it).
   - Another conversation → `list --search '<keyword>' --json` lists local Codex, Orca and T3 Code conversations together (`host` field). Confirm the match with the user, then pass its `sessionId` or the 8-character ID `list` prints.
   - Paired remote Orca hosts resolve automatically when `remoteSources` is configured in `~/.orca/session-share.json` (`--source <host-name>` forces one; Codex and T3 Code threads are local only).
   - For Codex, use `--host codex` to disambiguate. See [Codex sessions](references/codex.md) for discovery, media handling and troubleshooting.
   - When a T3 Code thread fails to load or looks wrong, read [references/t3-code.md](references/t3-code.md).
2. **Pin the range.** `publish` exports nothing until it has one; it answers `needsRange: true` instead.
   - Pass the user's own words as anchors: "从帮我设计限流器到修复XXX这段" → `--from "帮我设计限流器" --to "修复XXX"`. An anchor is words from that turn's question (or answer), a turn number (`3`; `-1` is the last), `first`, or `last`. Matching tolerates rewording and filler such as 从 / 到 / 开始 / 这段.
   - One day: `--date today`, `yesterday`, or `YYYY-MM-DD`. The whole session: `--all`.
   - The user named no range → ask with your question tool, offering: this topic (propose its first and last question), today's turns, the whole session, or something else.
   - An answer with `needsRange` and `candidates` → the words fit several turns or none. Show the candidate questions and ask which one.
   - The user described a turn instead of quoting it ("the null-pointer bug") → run `turns --json` (or `turns --search '<words>' --json`), pick the turn numbers yourself, and pass numbers.
   - The range is pinned when the `range.fromQuestion` and `range.toQuestion` the CLI echoes are the turns the user meant. Turns you picked yourself get the user's confirmation before `publish`.
3. **Choose detail mode & visual style**
   - For Codex, use `--mode standard` to preserve visible progress, activity summaries and expandable process images. Use `clean` for messages and their attachments alone. Codex `full` adds a timeline of typed actions. All three exclude private reasoning, raw commands and raw tool text.
   - For Orca and T3 Code, the default mode is `clean` (user prompts, assistant replies, resolved questions, images, inline `::orca-visual` cards).
   - For Orca and T3 Code, `--mode standard` adds tool summaries. Use `--mode full` for requested diffs and tool outputs.
   - Pass `--since-clear` if the user only wants turns after the latest context clear.
   - Default skin: `mira` (modern editorial style). Pass `--style pixel` for the full pixel-art mode (per-page subsetted SIL OFL Fusion Pixel 12px CJK/Latin/mono bitmap fonts, pixel chrome/cursors/scrollbars, and canvas-pixelated thumbnails with HD lightbox); readers can also toggle Modern ↔ Pixel live with the fine Mira pixel wave transition in the topbar or open any link with `?style=pixel` or `?style=mira`.
4. **Preview first or publish directly**
   - Images can contain sensitive information. Text redaction does not cover image content. Before publishing a Codex process gallery, check the chosen range and images locally. Only publish or update when the user has authorized it.
   - If the user asks to inspect before uploading (or no remote publisher is configured), run `preview --session <target> <range flags> --mode <mode> --json` and report the local `indexPath`, the range, item stats, and redaction counts.
   - Otherwise run `publish --session <target> <range flags> --mode <mode> --json` and report:
     - the returned public `url` and `slug`,
     - the range in words: "turns 2–5 of 9: 「fromQuestion」 → 「toQuestion」" (or "the whole session"),
     - counts (`userTurns`, `assistantTurns`, `images`, `visuals`), and
     - redaction summary (`totalRedactions` and categories from `entry.redaction.counts`).
5. **Update, list, or revoke existing shares**
   - List active shares: `ledger --json` (`--all` includes revoked).
   - Refresh a link at the same URL: `update <slug> --json`. It keeps the shared range: fixed endpoints stay fixed, while `--all`, `--to last`, and `--date` shares take in new turns that fit. Range flags on `update` replace the range.
   - Delete a published bundle from the host: `revoke <slug> --json`.
6. **Preview or deploy the optional homepage site (`_site/`)**
   - Render locally to inspect before deploying: `preview-home [--out <preview-root>] [--style mira|pixel] --json` (always writes into `<preview-root>/_site/` without touching sibling share folders).
   - Deploy atomically to `<remoteDir>/_site/` without touching `/<slug>/` shares: `publish-home [--publisher ssh-static|local-preview] [--style mira|pixel] --json`.
   - Curated demos are read only from `homepage.featuredSlugs` (resolved strictly against `active` ledger entries) and `homepage.featuredItems` in `~/.orca/session-share.json`; unlisted shares are never auto-listed. After revoking a featured share, re-run `publish-home` to refresh the static homepage. See [references/publishers.md](references/publishers.md) and [references/self-host-caddy.md](references/self-host-caddy.md).
