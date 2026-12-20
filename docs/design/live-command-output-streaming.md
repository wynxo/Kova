# Live command output streaming

Closes #494.

## Event contract
- `tool_output`: tool ID, `stdout` or `stderr`, monotonically increasing sequence, UTF-8 chunk.
- `tool_process`: tool ID, lifecycle state (`started`, `exited`, `timed_out`, `cancelled`), optional exit code.
- Existing `tool_result` remains authoritative and includes truncation metadata.

## Implementation
1. Drain stdout and stderr concurrently without deadlocks.
2. Add a bounded output callback; keep model-result and UI-stream limits independent.
3. Run the command task while forwarding queued output from the agent async generator.
4. Render chunks in the matching tool card, coalescing UI updates.
5. On cancellation/timeout, terminate the process tree and emit one terminal state.

## Safety
Streaming is observational only; authorization, sandboxing and approvals remain unchanged. Output is bounded, escaped as text, and never interpreted as HTML. Backpressure may coalesce display chunks but must preserve final output and terminal state.

## Acceptance
- Both streams arrive before process exit and remain distinguishable.
- Large output is bounded without deadlock.
- Cancellation and timeout terminate descendants.
- Final result, exit status and displayed lifecycle agree.
- Non-streaming callers retain current behavior.