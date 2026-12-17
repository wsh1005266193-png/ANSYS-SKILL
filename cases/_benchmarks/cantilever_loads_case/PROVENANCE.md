# cantilever_loads_case — fixture provenance

This benchmark fixture is a self-contained copy of the already-observed
Cantilever geometry and its real Mechanical inventory. No new geometry or
inventory numbers were invented for it.

| File | Origin | SHA-256 |
|---|---|---|
| `input/Cantilever.stp` | `cases/_benchmarks/cantilever_static/input/Cantilever.stp` | `a32cb89c9f9f7acc4895689a5c2d253bfa2882d2d331ed9005c57fefea675c80` |
| `observed_inventory.json` | `cases/_benchmarks/cantilever_static/observed_inventory.json` | `5520eac07ae86612aaf74476476699b35ccc82b0baa3afbdd01babe9c0fb512c` |
| `mechanical_readback.py` | `cases/_benchmarks/cantilever_static/mechanical_readback.py` | `bb3f2a2ebde3631aad5c0e08272a9e642c7ffcb1318bc399ebfb98cb07f06dc9` |

`case.yaml` is new. It binds gravity, two force loads and one pressure load to
the observed inventory selectors (`body:beam` → body 1, `face:F_fixed` → face
368, `face:F_tip` → face 362, `face:F_pressure` → face 361). The explicit
material is a steel-like linear elastic card (E = 200 GPa, ν = 0.3,
ρ = 7850 kg/m³) matching the model-default Structural Steel used by the g05
prototype evidence so deformation/stress can be cross-checked.
