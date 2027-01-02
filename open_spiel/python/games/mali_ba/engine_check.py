"""Small helpers about the engine's rules. No TensorFlow here: the trainer and the remote
worker call require_engine_rules before they start their processes."""
import json
import re

import pyspiel


def require_engine_rules(config_file):
    """Stops when the ini asks for a rule this build of the engine would silently ignore."""
    with open(config_file, encoding="utf-8") as f:
        m = re.search(r"(?m)^\s*traders_shortfall_points\s*=\s*(\d+)", f.read())
    if m and int(m[1]) > 0 and not hasattr(pyspiel.Mali_BaState, "get_missing_meeples"):
        raise SystemExit("ERROR: the ini has traders_shortfall_points = " + m[1] + ", but this engine was "
                         "built before that rule and would ignore it. Rebuild the engine first.")


def points_lost_text(mali_ba_state):
    """". Points Lost for Missing Meeples: [5, 0, 10]" for the FINISHED line (one number per
    seat), or "" when missing meeples don't cost points. Read by analyze_log.py."""
    if "missingMeeples" not in json.loads(mali_ba_state.serialize()):
        return ""
    lost = []
    for part in re.split(r"(?m)^Player \d+ \(", mali_ba_state.get_score_breakdown_string())[1:]:
        m = re.search(r"Missing meeples \(.*?\):\s+-(\d+) pts", part)
        lost.append(m[1] if m else "0")
    return ". Points Lost for Missing Meeples: [" + ", ".join(lost) + "]"
