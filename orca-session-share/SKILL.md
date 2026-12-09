---
name: orca-session-share
description: Export and share Orca conversations (Native Chat, Bot chats, or CLI sessions) as self-contained public web links with screenshots and inline visuals. Use when the user asks to share the current session, export a past Orca conversation to HTML or a public URL, preview redacted output, update an existing share link, or list/revoke shared sessions.
---

# Orca Session Share

Export any local Orca session to a self-contained static HTML bundle (`index.html`, `./assets/`, `./visuals/`) with secret/path redaction, light/dark Orca styling, image lightbox, and table of contents, then publish or revoke via the configured publisher.

## Runtime Command

Run `scripts/share_session.py` relative to this skill directory (always pass `--json` when parsing output):

- **Windows**: `$env:PYTHONUTF8='1'; py -3 scripts/share_session.py <subcommand> ...`
- **macOS / Linux**: `python3 scripts/share_session.py <subcommand> ...`

If `~/.orca/session-share.json` does not exist yet, read [references/publishers.md](references/publishers.md) (and [references/self-host-caddy.md](references/self-host-caddy.md) for SSH + Caddy hosting) to configure a publisher first, or run `preview` for local HTML output.

## Workflow

1. **Locate target session**
   - Default to `--session current` when the user says "this session" / "分享当前会话" (`current` automatically strips the trailing share-trigger turn unless `--keep-last-turn` is passed).
   - When the user asks for another conversation or runs outside Orca, run `list --limit 20 --search '<keyword>' --json` (or `--source <remote-host-name>` for a paired host) and confirm the matching `sessionId` (or unique prefix).
   - Paired remote-host sessions resolve automatically when `remoteSources` is configured in `~/.orca/session-share.json` (pass `--source <host-name>` to force one).
2. **Choose detail mode & visual style**
   - Default mode: `clean` (user prompts, assistant replies, resolved questions, images, inline `::orca-visual` cards).
   - Pass `--mode standard` when the user wants collapsible thinking and tool-call summaries, or `--mode full` to include diffs and full tool outputs.
   - Pass `--since-clear` if the user only wants turns after the latest context clear.
   - Default skin: `mira` (modern editorial style). Pass `--style pixel` for the full pixel-art mode (per-page subsetted SIL OFL Fusion Pixel 12px CJK/Latin/mono bitmap fonts, pixel chrome/cursors/scrollbars, and canvas-pixelated thumbnails with HD lightbox); readers can also toggle Modern ↔ Pixel live with the fine Mira pixel wave transition in the topbar or open any link with `?style=pixel` or `?style=mira`.
3. **Preview first or publish directly**
   - If the user asks to inspect before uploading (or no remote publisher is configured), run `preview --session <target> --mode <mode> --json` and report the local `indexPath`, item stats, and redaction counts.
   - Otherwise run `publish --session <target> --mode <mode> --json` and report:
     - the returned public `url` and `slug`,
     - counts (`userTurns`, `assistantTurns`, `images`, `visuals`), and
     - redaction summary (`totalRedactions` and categories from `entry.redaction.counts`).
4. **Update, list, or revoke existing shares**
   - List active shares: `ledger --json` (`--all` includes revoked).
   - Refresh an existing link at the same URL: `update <slug> --json`.
   - Delete a published bundle from the host: `revoke <slug> --json`.
