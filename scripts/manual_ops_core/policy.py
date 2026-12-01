"""Pure, fail-closed action authorization against a validated scope."""

from dataclasses import asdict, dataclass
from typing import Any

from manual_ops_core import EXIT_OK, EXIT_POLICY
from manual_ops_core.contracts import WRITE_ACTIONS


@dataclass(frozen=True)
class PolicyDecision:
    allowed: bool
    exit_code: int
    reason: str
    gap_suggestion: str | None
    blocker_suggestion: dict[str, Any] | None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def evaluate_action(
    scope: dict[str, Any],
    *,
    action_category: str,
    requires_write: bool,
    action_known: bool = True,
    may_trigger_autosave: bool = False,
) -> PolicyDecision:
    """Apply authorization checks in order; never perform the proposed action."""
    if not action_known:
        reason = f"Unknown action {action_category!r}; its authorization boundary is unconfirmed."
        resume = "Identify the action and confirm its effects and scope authorization before resuming."
    elif action_category in scope["forbidden_actions"]:
        reason = f"Action {action_category!r} is explicitly forbidden by this scope."
        resume = "Obtain a revised scope that explicitly authorizes this action and removes the prohibition."
    elif scope["access_mode"] == "read_only" and (
        requires_write or action_category in WRITE_ACTIONS or may_trigger_autosave
    ):
        reason = (
            f"Action {action_category!r} crosses the read_only boundary: writes and possible "
            "autosave effects are not authorized."
        )
        resume = "Confirm that no write or autosave can occur, or obtain explicit controlled_write authorization."
    elif action_category not in scope["allowed_actions"]:
        reason = f"Action {action_category!r} is not in this scope's allowed_actions."
        resume = "Obtain a revised scope explicitly allowing this action before resuming."
    else:
        return PolicyDecision(True, EXIT_OK, f"Action {action_category!r} is authorized by the scope.", None, None)

    return PolicyDecision(
        False, EXIT_POLICY, reason, reason,
        {"type": "authorization", "reason": reason, "attempts": [], "resume_when": resume},
    )
