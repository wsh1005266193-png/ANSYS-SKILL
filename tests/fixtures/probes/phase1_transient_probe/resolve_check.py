import json
import sys
from pathlib import Path

sys.path.insert(0, r"G:\GitHub\MAVIS\ANSYS-SKILL\src")

from cae_auto.contract import load_case_file
from cae_auto.planning.transient_resolver import build_transient_structural_setup_from_case
from cae_auto.ansys.transient_structural import (
    render_transient_structural_setup,
    render_transient_structural_readback,
)

b = load_case_file(r"G:\测试文件\phase1_transient_probe\case\case.yaml")
inv = json.loads(
    Path(r"G:\测试文件\phase1_transient_probe\case\observed_inventory.json").read_text(encoding="utf-8")
)
r = build_transient_structural_setup_from_case(b.case, inv, element_size_mm=2.0)
print("active", r.setup.active_body_indices, "fixed", r.setup.fixed_face_ids,
      "excitation", r.setup.excitation.face_ids, "type", r.setup.excitation.type)
print("prefix", r.setup.result_prefix)
print("model", b.model_path)
s = render_transient_structural_setup(r.setup)
rb = render_transient_structural_readback()
compile(s, "<setup>", "exec")
compile(rb, "<readback>", "exec")
print("script chars", len(s), len(rb), "ascii", s.isascii(), rb.isascii())
print(json.dumps(r.to_dict()["assumptions"], ensure_ascii=False, indent=1))
