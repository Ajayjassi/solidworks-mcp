---
name: solidworks-modeling
description: Build, edit, inspect and export SOLIDWORKS models through the solidworks MCP tools. Use whenever the user asks to make, change, measure, render, save or export a SOLIDWORKS part, assembly or drawing.
---

# Modelling in SOLIDWORKS from Antigravity

The `solidworks` MCP server attaches to the SOLIDWORKS running on this PC over COM. No add-in, port or
bridge is needed. Its server instructions carry the full `cad.*` reference; this skill is the workflow.

## Tools

| Tool | Use |
|---|---|
| `get_status` | Is SOLIDWORKS running, version, open and active documents. Never launches it. |
| `start_solidworks` | Launch and wait until ready (can take 1-3 minutes). |
| `get_document_summary` | Units, global variables, feature tree with errors, size and mass. |
| `get_feature_detail` | One feature's dimensions (mm / deg), parents and children. |
| `execute_solidworks_code` | Run Python with `sw`, `doc`, `cad`, `math`. Scope persists between calls. |
| `set_variables` | Change global variables and rebuild. |
| `capture_views` | PNG images of named views. Look at them. |
| `save_or_export` | `.sldprt/.sldasm/.slddrw/.step/.stl/.igs/.x_t/.pdf/.dxf/.dwg`. |
| `search_api_docs` | Exact SOLIDWORKS API signatures from the installed type library. |

## Workflow

1. `get_status`. If not running, `start_solidworks`.
2. State a short plan: features in order, key dimensions. Pick sensible values for anything left open and say
   what you picked. Then build without waiting.
3. New work goes in a new part: `cad.part()` (or `cad.part("in")` for inch users).
4. Put key dimensions in global variables (`cad.var("OD", 120)`) and name every sketch and feature.
5. Build in small `execute_solidworks_code` steps, a few features per call. On error, fix only that step;
   earlier features remain.
6. `capture_views(["isometric", "front"])`, inspect the images critically, fix what is wrong.
7. `get_document_summary` to confirm no feature errors and the expected size/mass.
8. `save_or_export` (plain names go to `Documents\SolidWorks MCP`). Report the saved path.

To resize an existing model: `get_document_summary`, then `set_variables`.

## Example

```python
cad.part("mm")
cad.var("OD", 120); cad.var("Bore", 50); cad.var("T", 14)
with cad.sketch("Top Plane", "Sk_Flange") as s:
    s.circle(0, 0, 120, var="OD")
    s.circle(0, 0, 50, var="Bore")
cad.extrude(14, "Flange", var="T")
with cad.sketch("Top Plane", "Sk_Bolts") as s:
    for i in range(6):
        a = 2 * math.pi * i / 6
        s.circle(42.5 * math.cos(a), 42.5 * math.sin(a), 11)
cad.cut(14, "Bolt_Holes", through_all=True)
result = cad.mass()
```

## Gotchas

- `cad.*` uses millimetres and degrees; the raw API uses metres and radians.
- +Y is up. Top Plane sketch (x, y) maps to model (X, -Z). To cut into a top face, sketch on a plane at that face
  and use `reverse=True`; if a cut removes nothing, flip `reverse` once.
- Anything beyond the helpers (shell, sweep, loft, patterns, mates, hole wizard): call `search_api_docs` first,
  then use `sw` / `doc` directly. Read no-argument COM members without parentheses (`doc.GetTitle`).
- If SOLIDWORKS does not connect: it must not be run as administrator, and no modal dialog may be open.
