# Sharing Codex threads

Run from the session-share directory with Python 3.10 or later. On Windows use `py -3` in place of `python3`.

```sh
python3 scripts/share_session.py turns --host codex --session current --json
python3 scripts/share_session.py list --host codex --search "关键词" --json
python3 scripts/share_session.py preview --host codex --session current --from 1 --to 1 --mode standard --json
```

Use the chosen range in place of the example. Use a fresh directory for `--out`. Preview replaces the contents of that directory. For an authorized upload, use `publish` with the same range and mode. Use `update <slug>` to refresh the same URL. An existing Codex ledger entry with an open range such as `--all` includes subsequent turns. Pin `--from` and `--to` on update if the user only wants to refresh the original topic.

## Finding the session

- `CODEX_THREAD_ID` identifies the running thread. In a standalone terminal use the full ID or a unique prefix of at least eight characters. If both T3 Code and Codex variables exist, pass `--host codex`.
- The reader looks for rollout JSONL files in `sessions/` and `archived_sessions/` under `CODEX_HOME`. The default is `~/.codex`, with `~/.codex-official` as a desktop fallback. Set `CODEX_HOME` for a different profile. The optional `session_index.jsonl` supplies titles. Cloud-only conversations require a local rollout.
- `turns` shows the normalized prompts. The reader drops runtime context and skill bodies, combines duplicate UI messages, and preserves progress and final replies. As on the other hosts, a trailing share request is excluded for `current` unless `--keep-last-turn` is set.

## Images and activity

- Choose `--mode standard` for the expandable process gallery. Use `--mode full` for the recorded times and status of individual actions. Localized activity names come from event types. Desktop-generated summaries may differ. Use `--mode clean` to omit tool activity and its gallery. Always pass the chosen mode explicitly when the publisher config defaults to clean.
- `stats.processImages` counts recorded process images in the selection. `stats.images` counts distinct files. A map shown as both a tool result and the final answer is stored once. Check the range, gallery and sensitive content before upload. Screenshots, original pixels and image metadata are not automatically scrubbed.
- Supported embedded images are PNG, JPEG, GIF and WebP. For Markdown in assistant replies, the reader can reuse a captured image or load a local file inside the session workspace's `outputs/` folder. Missing local attachments can appear as placeholders. The reader does not search unrelated folders. Remote Markdown images remain links to their original sources.
- All modes omit private reasoning, developer messages, command arguments and raw tool logs. The raw JSONL file never enters the HTML bundle.
