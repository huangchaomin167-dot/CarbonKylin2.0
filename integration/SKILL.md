---
name: monomer-screening
description: Review a CarbonKylin2.0 simulation, or create a bounded local screening run in a clean RhinoAI thread.
---

# Scope

Only an explicit first-line marker in the latest human turn selects this workflow.
`[CK2:NEW]` requests a local demonstration. `[CK2:ck-…]` selects a stored run
from the same authenticated thread. Never infer an account from a prompt,
use a path supplied in a message, or submit work to an actual scheduler.

1. Call `commit_plan(workflow="monomer-screening", profile="ck2_demo")`.
2. Follow the ledger. Delegate `[plan_node=ck_screen]` to `monomer`.
   Its only tool is `ck_screen_monomers`. The server binds the request to
   the authenticated owner and thread. Existing records are read only.
3. Delegate `[plan_node=ck_analysis]` to `analyst` once the first node passes.
   Use `ck_analyze_screen` to compare the source receipt to the screen.
4. Report simulation, counts, observed range, rejected jobs, right censoring,
   whether any target was actually reached and why the loop stopped.
   Recommendations for a future batch are predictions. No fracture is confirmed.

A correctly rejected curve does not constitute a positive material result.
Never use this workflow to overwrite an existing formulation plan.
