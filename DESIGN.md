# Design Notes — Broken Links Page

**Prototype:** https://claude.ai/artifact/5gUvxXhqvcPDSKqnBjSWMq#artboard-d2d0c53da70b (handoff files in `design/`)

## Target User Reality
A busy CEO walking into a leadership meeting with zero prep who needs to see what is broken in 10 seconds, sound confident, and back every point with an exact quote. Everything must be readable at a glance.

## What Failed in v1
- **Unreadable gap meter:** The hatched diamond-and-circle number line forced the reader to stop and decode a legend just to understand what the gap was. Nobody in a rushed meeting will read a statistics chart.
- **Vague titles:** Generic labels like "Workload & burnout" did not state the actual contradiction up front.
- **Low contrast / passive layout:** The muted newspaper styling buried the key numbers and hid the "View in source" link until hover, so it wasn't obvious quotes were clickable proof.

## What Changed in v2
- **Deleted the meter graph:** Replaced it with plain side-by-side scores (`Leadership: X/10` vs. `Team: Y/10`) and response count.
- **Actionable headlines:** Each card leads with a one-line statement of the gap ("What you promised" vs. "What the team lives").
- **Obvious proof links & high contrast:** Switched to a crisp executive layout with visible click-to-verify source buttons and clear role/consent badges (`Someone in Product`, `sensitive`).

## What Is Still Not Good Enough
- **No external user test yet:** This pass was critiqued internally against the zero-prep CEO persona, not timed with an outside exec or coach.
- **Long quotes can still crowd cards:** Multi-sentence survey responses need tighter truncation in the card with full text reserved for the Source Drawer.