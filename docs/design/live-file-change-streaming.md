# Live file edit and diff streaming

Closes #495.

## Event lifecycle
- `file_edit_started`: tool ID and authorized relative path.
- `file_edit_staged`: staged version/checkpoint and bounded preview metadata.
- `file_edit_completed`: final diff from the existing change tracker.
- `file_edit_failed` / `file_edit_rolled_back`: failure and restoration outcome.

The completed `tool_result.file_change` remains authoritative.

## Implementation
1. Extend file sessions/checkpoints to expose staged changes without treating them as applied.
2. Publish lifecycle events from existing write/edit execution.
3. Render a live file activity card and reconcile it with the final tracker diff.
4. Support multiple files and calls in one turn.
5. Discard or mark previews after failure/rollback.

## Safety
Existing authorization and path-confinement checks remain authoritative. Never publish paths or contents outside the authorized working folder. Bound previews, handle binary files safely, and distinguish staged, applied, failed and rolled-back states.

## Acceptance
- Multiple edits stream independently and reconcile to final diffs.
- Failed writes and rollbacks clear or mark previews.
- Traversal/out-of-workspace paths remain rejected.
- Large/binary files are bounded.
- Undo/review behavior remains unchanged.