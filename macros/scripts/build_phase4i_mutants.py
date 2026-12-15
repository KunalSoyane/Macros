import re
from pathlib import Path

content = Path("scripts/run_phase4h_mutants.py").read_text(encoding="utf-8")
survivors = {
    "G2", "G3", "G7", "G8",
    "K2", "K4", "K6", "K7", "K8",
    "M2", "M3", "M5", "M6", "M7", "M8", "M9",
    "P1", "P3", "P5", "P7", "P8", "P9",
    "C1", "C3", "C4", "C5", "C8", "C9",
}

new_content = content.replace(
    "scripts/run_phase4h_mutants.py — Phase 4h Item 7:",
    "scripts/run_phase4i_mutants.py — Phase 4i Item 13:",
)

lines = new_content.splitlines()
out = []
current_id = None
for line in lines:
    m = re.search(r'"id":\s*"([A-Z0-9]+)"', line)
    if m:
        current_id = m.group(1)
    if '"tests": [' in line and current_id in survivors:
        line = line.replace('"tests": [', '"tests": ["tests/test_phase4i_mutant_killers.py", ')
    out.append(line)

Path("scripts/run_phase4i_mutants.py").write_text("\n".join(out), encoding="utf-8")
print("Generated scripts/run_phase4i_mutants.py successfully.")
