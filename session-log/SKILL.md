---
name: session-log
description: Save the current Codex thread as a recoverable Markdown checkpoint under docs/sessions/YYYY-MM when explicitly invoked or when the user asks to persist or archive this work session to disk. A conversational recap, draft handoff, mention, review, test or edit of the Skill alone does not request saving.
---

# Session Log

Save only when asked to persist the current session. Respect requests for a chat-only answer. Finish other requested work first unless the user wants an immediate checkpoint.

## Choose the boundary

Interpret an initial `full` as a forced full checkpoint, `incremental` as a preference subject to a usable baseline, otherwise use `auto`. Remaining text is task or logging guidance. Use the active project root, even when working in a subdirectory. Resolve the script relative to this Skill's own directory.

```bash
python3 "<skill-dir>/scripts/create_session_log.py" --workspace "<project-root>" \
  --inspect --mode "<auto|full|incremental>"
```

Use the returned thread identity, fingerprint, predecessor and recommended mode. The default rotation is full, incremental, incremental, full. For a delta, read the predecessor completely and consult earlier chain members for unresolved constraints. If the change boundary is unclear, inspect again with `--mode full`. A full checkpoint must stand on its own. Do not invent unavailable transcript content or claim unverified work.

## Compress for the next conversation

Write in the conversation language. Use a single H1 with a specific topic, then one plain result line for the month index. Lead with the outcome and its limits. Use short H2 sections below it. Omit empty sections and repeated narrative.

- **Full** — preserve the actual goal, acceptance criteria, current progress, binding user corrections and constraints, consequential decisions and reasons, completed work, validation gaps and the next actionable step or explicit completion. Include identifiers and paths needed to resume. Aim for 400–1000 Chinese characters or comparable detail when useful.
- **Incremental** — start with the current state. Record only changes, superseded decisions, closed tasks, new evidence, blockers and the updated resume point. Aim for 150–500 Chinese characters. The writer links the full anchor and predecessor.
- Preserve why a tempting approach failed when this prevents repeat work. Distinguish work done here from pre-existing or parallel changes. Never convert an intended action into a result or treat submission as completion.
- Keep the compact part sufficient for resumption. Put optional evidence after a standalone `<!-- session:details -->` line. Reference bulky outputs by location. Keep necessary constraints and verification status above the boundary. Redact secrets, cookies, credentials, tokens, private keys and signed URLs throughout, including the title and result.

## Publish

Choose a specific 3–7 word lowercase ASCII slug joined by hyphens. Supply the exact inspected values. Send the Markdown via stdin, using a quoted here-document or a private temporary file.

```bash
python3 "<skill-dir>/scripts/create_session_log.py" --workspace "<project-root>" \
  --slug "<topic-slug>" --mode "<recommended_mode>" \
  --expected-previous "<previous>" --expected-fingerprint "<fingerprint>" \
  --json < "<body-file>"
```

On a state conflict, inspect and regenerate once. Stop on another conflict. If an interrupted transaction is reported during an authorized save, run the same writer with `--workspace "<project-root>" --recover`, inspect again and verify whether the intended record already exists before retrying. Do not overwrite a damaged index or independently edited file.

Report the log, month index, root index, actual mode, sequence and predecessor. Saving does not authorize Git operations or historical migration. For explicitly requested archive maintenance only, see [migration](references/migration.md).
