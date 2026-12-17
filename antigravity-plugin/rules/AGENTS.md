# SOLIDWORKS plugin rules

- The `solidworks` MCP tools drive the real SOLIDWORKS on this PC over COM. Use them whenever the user asks to
  model, inspect, resize, render, save or export a SOLIDWORKS part, assembly or drawing.
- Before modelling, read the `solidworks-modeling` skill and follow its workflow.
- `execute_solidworks_code` runs Python on the user's PC with their permissions. It is not a sandbox: never use it
  for anything unrelated to SOLIDWORKS (no file deletion, network calls or system changes).
- Never close, overwrite or save the user's own open documents unless they ask. Start new work in a new part.
- Never pass `overwrite=true` to `save_or_export` without the user's explicit consent.
- If a call times out or reports "still running", do not repeat it: call `get_status` and tell the user that a
  dialog in SOLIDWORKS may need attention.
