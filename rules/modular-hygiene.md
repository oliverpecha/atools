# Modular Hygiene & Stigmergic Length Signals

## Principles
- **Stigmergy over hard gates:** `python3 -m actl.length_audit` (printed automatically after `pytest` and `tests/bash/run_suite_abash.sh`) is strictly informational (`exit 0`). Never block a bugfix or fail a test suite solely because a file appears in the length audit banner.
- **Preserve directory tree structure signals:** When decomposing a monolith `<pkg>/<name>.py` (e.g., `src/sessions/audit.py` or `src/actl/verify.py`), convert it into `<pkg>/<name>/<domain>.py` with an `__init__.py` facade re-exporting all attributes rather than inventing flat sibling names—so the filesystem hierarchy continues to communicate module ownership at a glance.
- **Rotational improvement when context is warm:** Whenever you read or edit a file listed in **ORANGE (`>800L`)**, **YELLOW (`>1000L`)**, or **RED (`>1200L`)**—or a function listed in **Top Production Function Hotspots (`>120L`)**—extract new helpers into a focused submodule rather than growing the monolith.
- **Semantic escalation to the user:** When your current task touches a file in **YELLOW (`>1000L`)** or **RED (`>1200L`)**, or causes a file to cross into **ORANGE (`>800L`)** or higher, briefly inform the user in your response:
  1. Which file/function triggered the signal and its current tier.
  2. Why it creates friction for the area being modified.
  3. A concise, low-risk decomposition split you can perform next if desired.
