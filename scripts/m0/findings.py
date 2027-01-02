"""Only allowlisted labels, counters and controlled answers can reach Markdown."""
from __future__ import annotations

from collections import Counter
from datetime import datetime
from pathlib import Path
from statistics import median

TARGETS = {
    "speaker": "Caption speaker name (point to the synthetic name only)",
    "caption": "Caption words (keep synthetic speech changing for 8 seconds)",
    "first": "First synthetic namesake in the open roster",
    "second": "Second simultaneous namesake, without scrolling or moving the first",
    "roster": "Roster container or scrollbar (structure only)",
    "self": "Your synthetic self marker, e.g. You",
    "indicator": "Speaking indicator (alternate speaking and silence for 8 seconds)",
}
QUESTIONS = {
    "scope": "Was the entire run confined to this dedicated synthetic meeting with no chat or sharing?",
    "binding": "Did independent switch/rejoin tests prove the binding rejects other contexts?",
    "separation": "Does the platform consistently expose the speaker separately from caption words?",
    "history": "Can paused or old caption history be distinguished from new updates?",
    "complete": "Was the complete roster verified across scrolling, hidden guests, collapsed panels and late joins?",
    "twins": "Were both same-name test accounts simultaneously visible in distinct rows?",
    "stable": "Did stable participant identifiers survive reorder, scrolling and pinning?",
    "virtual": "Did you observe virtualization, lazy loading or pagination?",
    "self": "Was the local participant unambiguously marked?",
    "speaking": "Did an accessible property reliably track speech rather than a visual border alone?",
    "occluded": "Did the same selected context survive occlusion and restoration?",
    "responsive": "Was the meeting responsive throughout sampling?",
}
ROLES = dict(enumerate(("Button Calendar CheckBox ComboBox Edit Hyperlink Image ListItem List Menu MenuBar MenuItem "
                        "ProgressBar RadioButton ScrollBar Slider Spinner StatusBar Tab TabItem Text ToolBar ToolTip "
                        "Tree TreeItem Custom Group Thumb DataGrid DataItem Document SplitButton Window Pane Header "
                        "HeaderItem Table TitleBar Separator SemanticZoom AppBar").split(), 50000))
FLAGS = {"scroll", "virtualizeditem", "itemcontainer", "toggle", "selectionitem"}
SHAPES = {"missing", "numeric", "letters", "mixed-digits", "other"}
ANSWERS = {"y": "Yes", "n": "No", "u": "Unverified", "x": "Unavailable"}
REASONS = {
    "changed": "Window instance, anchor or meeting context changed.",
    "identity": "No usable UIA runtime identity.",
    "hidden": "Window or document hidden.",
    "closed": "Selected window closed or owner no longer accessible.",
    "minimized": "Minimized outside the window-state check.",
    "inaccessible": "Window metadata unavailable.",
    "scope": "Point outside selected scope, protected, offscreen or moved.",
    "document": "Required document ancestor unavailable.",
    "window": "Different window encountered before the selected root.",
    "owner": "Process identity mismatch.",
    "depth": "Ancestor limit reached.",
    "deadline": "Worker timed out or exited.",
    "shutdown": "Worker shutdown unconfirmed. Check Task Manager.",
    "worker": "Worker or selection check failed.",
}
LIMIT = 500


class Findings:
    def __init__(self) -> None:
        self.answers: dict[str, str] = {}
        self.counts: Counter[str] = Counter()
        self.paths: dict[str, set[str]] = {k: set() for k in TARGETS}
        self.shapes: dict[str, set[str]] = {k: set() for k in TARGETS}
        self.flags: dict[str, set[str]] = {k: set() for k in TARGETS}
        self.cost: list[int] = []
        self.cpu = self.memory = 0
        self.bound = self.value_present = self.failed = False
        self.minimized = self.restored = False
        self.reason = "worker"
        self.app = "Unknown"

    def sample(self, kind: str, row: dict) -> None:
        if kind not in TARGETS or len(self.cost) >= LIMIT:
            raise ValueError
        roles, shape, flags = row["roles"], row["shape"], row["flags"]
        if (not isinstance(roles, list) or not 0 < len(roles) <= 32 or any(type(i) is not int for i in roles)
                or shape not in SHAPES or not isinstance(flags, list) or not set(flags) <= FLAGS):
            raise ValueError
        for field in ("ms", "cpu", "mib"):
            if type(row[field]) is not int or not 0 <= row[field] <= 100000:
                raise ValueError
        self.cost.append(row["ms"])
        self.cpu += row["cpu"]
        self.memory = max(self.memory, row["mib"])
        self.counts[kind] += 1
        self.flags[kind].update(flags)
        self.paths[kind].add(" > ".join(ROLES.get(i, "Other") for i in reversed(roles[:5])))
        self.shapes[kind].add(shape)
        c = self.counts
        if row.get("hasText") is True:
            c[kind + "_text"] += 1
        if kind == "caption":
            if row.get("separate") is True and row.get("sameParent") is True and row.get("pairedText") is True:
                c["siblings"] += 1
            if row.get("replaced") is True:
                c["new_node"] += 1
            elif row.get("changed") is True:
                c["updated"] += 1
        if kind == "second" and row.get("sameText") is True and row.get("separate") is True:
            c["matches"] += 1
            if row.get("distinctIds") is True:
                c["distinct_ids"] += 1
        if kind == "indicator" and row.get("statusChanged") is True:
            c["status"] += 1
        if kind == "self" and row.get("selfMarker") is True:
            c["self_hint"] += 1

    def verdict(self) -> tuple[str, str]:
        yes = {key for key in QUESTIONS if self.answers.get(key) == "y"}
        c = self.counts
        if self.failed or not self.bound or "scope" not in yes or self.answers.get("binding") in ("n", "x"):
            return "NO-GO", "Scope, identity or authorization was lost or remains unconfirmed."
        if not (c["caption_text"] or c["status"] or c["matches"]):
            return "NO-GO", "No usable caption, indicator change or namesake evidence measured."
        required = {"binding", "separation", "complete", "twins", "stable", "history", "responsive"}
        if (required <= yes and c["first_text"] and c["second_text"] and c["matches"] and c["distinct_ids"] and c["siblings"]
                and (c["updated"] or c["new_node"]) and self.restored and max(self.cost) <= 1000):
            return "GO", "Candidate for a controlled prototype only. Independent verification is still required."
        return "PARTIAL", "Useful evidence exists. Identity, timing, structure or coverage checks remain open."

    def markdown(self) -> str:
        c = self.counts
        verdict, reason = self.verdict()
        app = self.app if self.app in ("Chrome", "Edge", "Teams", "Zoom") else "Unknown"
        lines = ["# Vinxa M0 | supervised point inspection", "", f"**{verdict}**  {reason}", "",
                 f"Selected application family: {app}. This does not identify the meeting platform.",
                 "Duplicate reporting: UNKNOWN (duplicates=None). Never infer uniqueness from visible rows.",
                 "No production reader or capability is approved by this report.", "",
                 "## Automatically measured", "",
                 f"- Context binding established: {self.bound}. Document value available for equality checks: {self.value_present}.",
                 f"- Minimized observed: {self.minimized}. Restored and rechecked: {self.restored}.",
                 "- Stop condition: " + (REASONS.get(self.reason, REASONS["worker"]) if self.failed else "No failed check recorded."),
                 "", "| Directed sample | Count | Role path near target | Automation ID shapes | Observed patterns |",
                 "|---|---:|---|---|---|"]
        for key in TARGETS:
            paths = " / ".join(sorted(self.paths[key])[:3]) or "Unmeasured"
            shapes = ", ".join(sorted(self.shapes[key])) or "Unmeasured"
            patterns = ", ".join(sorted(self.flags[key])) or "Unverified"
            lines.append(f"| {key} | {c[key]} | {paths} | {shapes} | {patterns} |")
        lines += ["", f"- Readable speaker and caption text samples: {c['speaker_text']} and {c['caption_text']}.",
                  f"- Separate sibling hits: {c['siblings']}. In-place text changes: {c['updated']}. Node changes: {c['new_node']}.",
                  f"- Matching labels on distinct targets: {c['matches']}. With different nonempty automation IDs: {c['distinct_ids']}.",
                  f"- English self-marker hints: {c['self_hint']}. Indicator ItemStatus changes: {c['status']}."]
        if self.cost:
            lines.append(f"- Worker point traversal median / max: {median(self.cost):g} / {max(self.cost)} ms. "
                         f"Sample CPU time total: {self.cpu} ms. Peak sampled working set: {self.memory} MiB.")
        else:
            lines.append("- Performance unavailable. No completed point samples.")
        lines += ["", "## Owner observations and remaining checks", ""]
        for key, question in QUESTIONS.items():
            answer = ANSWERS.get(self.answers.get(key, "u"), "Unverified")
            lines.append(f"- {answer} | {question}")
        lines += ["", "## Limits and unverified assumptions", "",
                  "- Point samples only. Missing signals and zero counts do not establish absence.",
                  "- Role paths show at most five levels. A changed hit can reflect movement. A label match can be stale.",
                  "- Automation IDs do not establish participant identity. Scrolling support does not prove virtualization.",
                  "- Confirm roster completeness independently. Validate tab changes, replacement, self markers and speaking correlation.",
                  "- Document and anchor continuity are proxies. Reused identifiers can hide a navigation.",
                  "- Manually time speech-to-caption delay, check language coverage and record app versions separately.",
                  "- Worker measurements exclude browser CPU, audio, process startup and full-subtree cost."]
        return "\n".join(lines) + "\n"


def save(root: Path, findings: Findings) -> Path:
    directory = root / "test-results" / "m0"
    if directory.resolve() != root.resolve() / "test-results" / "m0":
        raise ValueError
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / datetime.now().strftime("inspection-%Y%m%d-%H%M%S-%f.md")
    with path.open("x", encoding="utf8") as report:
        report.write(findings.markdown())
    return path
