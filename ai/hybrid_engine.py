"""HybridFallEngine: the bare FSM plus the temporal advisory stack.

Composition (decision authority is unchanged):

* ``FallEngine`` — tracker, Kalman rescue hint and the geometric FSM. Every
  state transition, event and threshold stays exactly as before.
* ``SkeletonHistory`` — per-track 32-frame normalized skeleton buffer.
* ``SkeletonTransformer`` (optional) — action probabilities from that buffer.
* ``TemporalGate`` — consensus evaluator: transformer votes, FSM geometry
  gatekeeps. Output is advisory only (``advisories()``), never an FSM event.

If numpy or the checkpoint is missing the transformer is simply unavailable:
the wrapper behaves like the bare engine and reports why once.
"""

import math

from ai.fall_engine import FallEngine
from ai.temporal_gate import TemporalGate
from ai.temporal_transformer import SEQUENCE_LENGTH, SkeletonHistory


def _finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


class HybridFallEngine:
    """Same update/snapshot surface as FallEngine, plus advisory gate output."""

    def __init__(self, config=None, *, checkpoint=None, transformer=None, gate=None,
                 interval=3, sequence_length=SEQUENCE_LENGTH):
        self.engine = FallEngine(config)
        self.history = SkeletonHistory(sequence_length)
        self.gate = gate if gate is not None else TemporalGate()
        if not isinstance(self.gate, TemporalGate):
            raise TypeError("gate must be a TemporalGate.")
        if type(interval) is not int or interval <= 0:
            raise ValueError("interval must be a positive integer.")
        self.interval = interval
        self._tick = 0
        self._frame_observations = ()
        self._verdicts: dict[int, dict] = {}
        self._probabilities: dict[int, dict] = {}
        self.transformer_error: str | None = None
        self._transformer = transformer
        if self._transformer is None and checkpoint is not None:
            try:
                from ai.temporal_transformer import SkeletonTransformer

                self._transformer = SkeletonTransformer(checkpoint)
            except (RuntimeError, ValueError, OSError) as exc:
                self.transformer_error = str(exc)

    @property
    def transformer_ready(self):
        return self._transformer is not None

    def update(self, observations, timestamp, frame_shape):
        """Consume one processed frame; returns FSM events exactly as before."""
        events = self.engine.update(observations, timestamp, frame_shape)
        self._tick += 1
        self._frame_observations = tuple(observations)
        self._observe_skeletons(timestamp)
                                                                            
                                                    
        self.history.prune({view.track_id for view in
                            self.engine.snapshot(timestamp)})
        return events

    def _observation_for(self, view):
        """The raw observation the engine attached to this track this frame."""
        for observation in self._frame_observations:
            if tuple(observation.xyxy) == tuple(view.xyxy):
                return observation
        return None

    def _observe_skeletons(self, timestamp):
        if self._transformer is None or self._tick % self.interval:
            return
        for view in self.engine.snapshot(timestamp):
            observation = self._observation_for(view)
            if observation is None or not observation.keypoints or not view.visible:
                continue
            self.history.observe(view.track_id, observation.keypoints, view.xyxy)
            try:
                probabilities = self._transformer.predict(self.history, view.track_id)
            except (RuntimeError, ValueError) as exc:
                self.transformer_error = self.transformer_error or str(exc)
                continue
            self._probabilities[view.track_id] = probabilities
            aspect = max((view.xyxy[2] - view.xyxy[0])
                         / max(view.xyxy[3] - view.xyxy[1], 1e-6), 1e-6)
            verdict = self.gate.evaluate(
                state=view.state, probabilities=probabilities,
                motion=self.history.motion(view.track_id), aspect=aspect,
                sudden_horizontal=self.history.sudden_horizontal_transition(view.track_id),
                visible=bool(view.visible))
            self._verdicts[view.track_id] = {
                "verdict": verdict.verdict, "reason": verdict.reason,
                "score": verdict.score, "probabilities": probabilities}

    def mark_unobserved(self, timestamp, reason="source_stale"):
        return self.engine.mark_unobserved(timestamp, reason)

    def snapshot(self, timestamp):
        return self.engine.snapshot(timestamp)

    def advisories(self):
        """Read-only copy of the latest gate verdicts per track."""
        return {track_id: dict(data) for track_id, data in self._verdicts.items()}
