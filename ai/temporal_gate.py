"""TemporalGate: fuse transformer action probabilities with FSM geometry.

Contract (mirrors the hybrid-engine plan):

* The transformer votes; the FSM gatekeeper decides. The gate can only return
  ``SUPPORT`` or ``ABSTAIN`` — it never confirms a fall alone, never vetoes,
  never dismisses, never touches FSM state.
* Every supporting vote needs BOTH a temporal fall signature (rapid descent in
  body heights, or an upright→lying aspect flip) AND floor contact (the body is
  actually horizontal now, or the FSM itself already suspects/confirmed).
  A persistent horizontal pose alone is explicitly NOT a fall signature —
  a sleeping person would otherwise confirm forever.
* Occluded frames verify nothing: an invisible person abstains regardless of
  how loudly the transformer screams, matching the engine's rule that missing
  time never contributes to a verification budget.
"""

import math
from dataclasses import dataclass

from ai.fall_engine import CONFIRMED_FALL, NORMAL, SUSPECTED_FALL, UNOBSERVED
from ai.geometry_constants import LYING_ASPECT
from ai.temporal_transformer import LABELS

FALLING, FALLEN, STANDING = LABELS

SUPPORT = "SUPPORT"
ABSTAIN = "ABSTAIN"

SUPPORT_REASON = "support_fall_consensus"


@dataclass(frozen=True)
class GateVerdict:
    verdict: str                              
    reason: str                                 
    score: float = 0.0                                                      


def _finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


class TemporalGate:
    """Stateless consensus evaluator. Safe to call per frame per track."""

    def __init__(self, *, fallen_mass_threshold=0.65, min_motion=0.12,
                 lying_aspect=LYING_ASPECT):
        if not _finite(fallen_mass_threshold) or not 0.0 < fallen_mass_threshold <= 1.0:
            raise ValueError("fallen_mass_threshold must be in (0, 1].")
        if not _finite(min_motion) or min_motion <= 0:
            raise ValueError("min_motion must be finite and positive.")
        if not _finite(lying_aspect) or lying_aspect <= 0:
            raise ValueError("lying_aspect must be finite and positive.")
        self.fallen_mass_threshold = fallen_mass_threshold
        self.min_motion = min_motion
        self.lying_aspect = lying_aspect

    def evaluate(self, *, state, probabilities, motion, aspect,
                 sudden_horizontal, visible):
        """Return the consensus verdict for one track at one frame.

        ``state`` is the FSM state; ``probabilities`` the transformer output
        (or None when the transformer is unavailable); ``motion`` the recent
        center speed in body heights per frame; ``aspect`` the current
        width/height of the box; ``sudden_horizontal`` the upright→lying flip
        flag from SkeletonHistory; ``visible`` whether the person is currently
        actually observed (not an occlusion carry-over).
        """
        if state not in (NORMAL, SUSPECTED_FALL, CONFIRMED_FALL, UNOBSERVED):
            raise ValueError(f"unknown FSM state {state!r}.")
        if not _finite(motion) or motion < 0:
            raise ValueError("motion must be finite and nonnegative.")
        if not _finite(aspect) or aspect <= 0:
            raise ValueError("aspect must be finite and positive.")
        if type(visible) is not bool:
            raise ValueError("visible must be boolean.")
        if not visible:
            return GateVerdict(ABSTAIN, "person_not_visible")
        mass = self._fallen_mass(probabilities)
        if mass is None:
            return GateVerdict(ABSTAIN, "transformer_unavailable")
        if mass < self.fallen_mass_threshold:
            return GateVerdict(ABSTAIN, "insufficient_transformer_mass")
        if state == CONFIRMED_FALL:
            return GateVerdict(ABSTAIN, "already_confirmed")
        signature = motion >= self.min_motion or bool(sudden_horizontal)
        if not signature:
            return GateVerdict(ABSTAIN, "no_geometric_fall_signature")
        contact = state in (SUSPECTED_FALL, CONFIRMED_FALL) or aspect >= self.lying_aspect
        if not contact:
            return GateVerdict(ABSTAIN, "no_floor_contact")
        return GateVerdict(SUPPORT, SUPPORT_REASON, round(mass, 6))

    def _fallen_mass(self, probabilities):
        """Sum of falling+fallen probability, or None when unusable."""
        if not isinstance(probabilities, dict):
            return None
        if set(probabilities) != set(LABELS):
            return None
        values = []
        for label in LABELS:
            value = probabilities[label]
            if not _finite(value) or not 0.0 <= value <= 1.0:
                return None
            values.append(value)
        if abs(sum(values) - 1.0) > 1e-3:
            return None
        return values[0] + values[1]
