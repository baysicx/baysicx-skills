# Migrating flat archives

A normal first save keeps old files in place and links the old table as `legacy-index.md`. Use this separate procedure only when the user requests moving history.

1. Run `python3 "<skill-dir>/scripts/migrate_sessions.py" --workspace "<root>"` to preview. Save the returned `needs_review` object in a private JSON file. Each key is an original filename. Keep the source SHA-256, read each record and supply a short title and one evidence-based result in `title` and `summary`. Preserve uncertainty and redact sensitive values. Summary-only entries retain their original text.
2. Preview again with `--labels "<review.json>"`. Resolve missing reviews, changed inputs, duplicate or orphaned entries before applying. Check inbound links outside the archive separately. The migrator handles ordinary inline Markdown links inside moved files and preserves the root index URL.
3. Add `--apply "<new-private-backup.json>"` for the explicit switch. Keep the backup outside the archive and out of Git. It contains original text. An optional `--intro` adds project navigation above the table.
4. Compare monthly counts and thread selection, verify local link targets, preserve unrelated edits and run preview again. For an authorized rollback use `--rollback "<backup.json>"`. A changed destination blocks rollback. For a pending transaction use the writer's `--recover` first.

The v2 month table owns publication order and validity. The root provides navigation. Only marked v2 bodies split compact handoff from optional evidence. Legacy logs keep their original ten-line opening and marker. Keep the two bundled copies of `scripts/session_archive.py` identical so either Skill can be installed independently.
