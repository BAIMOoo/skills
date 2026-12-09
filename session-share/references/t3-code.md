# T3 Code threads

How Session Share (`session-share`) reads T3 Code, and what to check when a thread fails to load or its page looks wrong.

## Where the data is

- T3 Code keeps its threads in `<T3 home>/userdata/statev2.sqlite`, with attached images in `<T3 home>/userdata/attachments/`. The exporter opens the database read-only.
- The T3 home is `--t3-home <dir>` when given, else `$T3CODE_HOME`, else `~/.t3`. That is `C:\Users\<you>\.t3` on Windows and `/Users/<you>/.t3` on macOS.
- "Database not found" means T3 Code is not installed for this user, or it uses another home: pass `--t3-home`.

## Which thread

- `--session current` reads `T3CODE_THREAD_ID`, which T3 Code sets in every agent shell. Outside T3 Code it is unset: find the thread with `list --host t3 --json` and pass `--session <thread id>`.
- Threads started by `delegate_task` have long IDs (`thread:delegated-task:...`). `list` prints the first 8 characters of the last UUID in such an ID, and `--session` accepts those 8 characters.
- With `--host auto` (the default) an ID that names a T3 Code thread goes to T3 Code, anything else to Orca. Pass `--host t3` or `--host orca` to choose explicitly.
- Remote sources (`--source`) hold Orca sessions only.

## What the page contains

- **Questions**: messages the person typed (web or mobile) and delegate briefs. Notices T3 Code posts as user messages, such as delegate results and resume prompts, are left out.
- **Replies**: every assistant message, from any provider.
- **Activity**, shown from `--mode standard` up: reasoning, shell commands with their output and exit code, tool calls, web and file searches, file changes, and subagents. Answered questions show in every mode.
- **Images** attached to a question.
- With `--session current`, the run still in progress (the request to share) is left out, along with share requests just before it.

## Schema changes

The database layout is internal to T3 Code. "Unrecognized T3 Code database schema" means a T3 Code upgrade changed a table the exporter reads: tell the user the exporter needs updating for their T3 Code version.
