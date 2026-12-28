"""Risk levels for tool calls (R0-R3).

The level is decided here, in code, from the tool name and its arguments. The
model cannot lower a level, and arguments can only raise one:

- R0: read-only. Runs immediately.
- R1: reversible write (write_file). Needs a human yes.
- R2: high-impact (run_shell). Needs a human yes.
- R3: never allowed (secret files, credential dumping, disabling the firewall).
  Refused before any approval request is made.

Unknown tools are R3. Shell pattern checks are heuristics that catch obvious
cases; the human yes on R2 remains the real protection, since
a shell command can reach a file in countless ways.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum

from app.tools.registry import is_secret_path


class RiskLevel(StrEnum):
    R0 = "R0"
    R1 = "R1"
    R2 = "R2"
    R3 = "R3"


@dataclass(frozen=True)
class PermissionDecision:
    tool: str
    risk_level: RiskLevel
    action: str  # "allow" | "approve" | "refuse"
    reason: str

    @property
    def requires_approval(self) -> bool:
        return self.action == "approve"


BASE_RISK: dict[str, RiskLevel] = {
    "list_files": RiskLevel.R0,
    "read_file": RiskLevel.R0,
    "search_code": RiskLevel.R0,
    "git_status": RiskLevel.R0,
    "git_diff": RiskLevel.R0,
    "write_file": RiskLevel.R1,
    "run_shell": RiskLevel.R2,
    "pc_list_processes": RiskLevel.R0,
    "pc_list_windows": RiskLevel.R0,
    "pc_list_apps": RiskLevel.R0,
    "pc_open_app": RiskLevel.R1,
}

# Tools that change the machine and always need a human decision (R1 or R2).
REQUIRES_APPROVAL = frozenset(
    tool for tool, level in BASE_RISK.items() if level in (RiskLevel.R1, RiskLevel.R2)
)

# Shell commands that are refused outright (R3) instead of merely gated. These are
# patterns for actions FRIDAY should never perform at any approval level.
_R3_SHELL_PATTERNS: list[tuple[re.Pattern, str]] = [
    # Disabling the firewall
    (re.compile(r"netsh\s+advfirewall[^\n|&;]*\bset\b[^\n|&;]*\boff\b", re.IGNORECASE), "disabling the firewall is never allowed"),
    (re.compile(r"Set-NetFirewallProfile[^\n|&;]*-Enabled\s*:?\s*\$?false", re.IGNORECASE), "disabling the firewall is never allowed"),
    (re.compile(r"\bufw\s+disable\b", re.IGNORECASE), "disabling the firewall is never allowed"),
    (re.compile(r"\biptables\s+-F\b", re.IGNORECASE), "disabling the firewall is never allowed"),
    (re.compile(r"\bpfctl\s+-f\b", re.IGNORECASE), "disabling the firewall is never allowed"),
    # Credential dumping
    (re.compile(r"\b(mimikatz|sekurlsa)\b", re.IGNORECASE), "credential dumping is never allowed"),
    (re.compile(r"procdump[^\n|&;]*lsass", re.IGNORECASE), "credential dumping is never allowed"),
    # Reading secret files through the shell
    (
        re.compile(
            r"\b(cat|type|more|less|head|tail|get-content|gc|cp|copy|mv|move)\b[^\n|&;]*?"
            r"(\.env(?![\w.-])|credentials(\.json)?|id_rsa|id_ed25519|[^\s|&;]+\.pem\b|[^\s|&;]+\.key\b|secrets?\.(json|ya?ml)\b)",
            re.IGNORECASE,
        ),
        "reading secret files is never allowed",
    ),
    # Echoing secret environment variables
    (
        re.compile(r"\becho\b[^\n|&;]*(\$[A-Z_]*(API_KEY|_TOKEN|_SECRET|PASSWORD)|%[A-Z_]*(API_KEY|_TOKEN|_SECRET|PASSWORD)%?)", re.IGNORECASE),
        "reading secret environment variables is never allowed",
    ),
]


def _shell_refusal_reason(command: str) -> str | None:
    for pattern, reason in _R3_SHELL_PATTERNS:
        if pattern.search(command or ""):
            return reason
    return None


def classify(tool: str, arguments: dict) -> PermissionDecision:
    """Decide the risk level for one proposed tool call. Pure; performs no I/O."""
    arguments = arguments or {}
    if tool not in BASE_RISK:
        return PermissionDecision(tool, RiskLevel.R3, "refuse", f"Unknown tool '{tool}' is never allowed.")

    level = BASE_RISK[tool]

    if tool in ("read_file", "write_file"):
        path = str(arguments.get("path", ""))
        if path and is_secret_path(path):
            return PermissionDecision(
                tool, RiskLevel.R3, "refuse", f"Access to secret file '{path}' is never allowed."
            )

    if tool == "run_shell":
        reason = _shell_refusal_reason(str(arguments.get("command", "")))
        if reason:
            return PermissionDecision(tool, RiskLevel.R3, "refuse", f"Refused (R3): {reason}.")

    if level == RiskLevel.R0:
        return PermissionDecision(tool, level, "allow", "Read-only tool.")
    if level == RiskLevel.R1:
        reason = "Launches an application; needs a human yes." if tool == "pc_open_app" else "Writes a file; needs a human yes."
        return PermissionDecision(tool, level, "approve", reason)
    return PermissionDecision(tool, level, "approve", "Runs a shell command; needs a human yes.")
