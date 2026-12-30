# 路由卡索引

> 输入、选择器用途、默认 RST 系统与已知限制。能力状态由 `cae_auto.capability` 按当前源码与真机证据登记计算（`cae-auto plan` / `chains --json` 的 capability 字段），本目录不手工标注 verified。

| route | kind | selector usages | default RST system |
|---|---|---|---|
| `harmonic_response` | single | supports, harmonic_excitation | — |
| `random_vibration` | single | supports | — |
| `response_spectrum_srs` | single | supports | — |
| `shared_model` | shared_model | materials, supports, loads, thermal_source, thermal_convection, topology_design_region, topology_exclude_region | — |
| `static_fatigue` | single | supports, loads | SYS-1 |
| `static_loads` | single | supports, loads, bolts | SYS-1 |
| `static_multimaterial` | single | materials, supports, loads, bolts | SYS-1 |
| `static_prestressed_modal` | chain | supports, loads, bolts | — |
| `static_prestressed_modal_harmonic_response` | chain | supports, loads, bolts, harmonic_excitation | — |
| `static_prestressed_modal_random_vibration` | chain | supports, loads, bolts | — |
| `static_prestressed_modal_response_spectrum_srs` | chain | supports, loads, bolts | — |
| `static_prestressed_modal_transient_structural` | chain | supports, loads, bolts, transient_excitation | — |
| `static_topology_optimization` | single | supports, loads, topology_design_region, topology_exclude_region | — |
| `static_transient_structural` | chain | supports, loads, bolts, transient_excitation | — |
| `steady_thermal` | single | supports, thermal_source, thermal_convection | — |
| `steady_thermal_transient_thermal` | chain | supports, thermal_source, thermal_convection | — |
| `thermal_static_chain` | chain | supports, thermal_source, loads, bolts | — |
| `thermal_structural_one_way` | chain | supports, thermal_source, thermal_convection | — |
| `transient_structural` | single | supports, transient_excitation | — |
| `transient_thermal` | single | supports, thermal_source, thermal_convection | — |
