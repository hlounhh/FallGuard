"""Primary-first inference with temporal, budgeted verification.

Risk scores schedule computation, never confirm a fall. Only fresh pose samples
are passed to the geometric FSM; skipped poses are not synthetic observations.
All models and temporal state have one inference-thread owner.

SAFETY & DESIGN BOUNDARIES:
- Top-down / overhead camera handling:
  Standard 2D COCO pose models suffer from severe vertical foreshortening and have
  no overhead or night-IR training dataset in this repository. We do NOT pretend
  the pose model magically handles overhead/IR. We avoid unvalidated viewpoint
  classifiers and expose uncertainty directly in metadata when measurable.
  Viewpoint defaults to 'unknown' (unverified) when unset, and does not trigger extra
  pose calls on its own.
- Low-light / achromatic monitoring:
  Lightweight sampled quality monitoring runs on a subsampled grid to maintain a
  bounded footprint and avoid default speed regression.
  Uncertainty values are heuristic, uncalibrated scores in [0.0, 1.0].
  Achromatic frames are not labeled definitively confirmed IR.
- Bounded recheck budget:
  Fresh pose rechecks are scheduled when degraded conditions coincide with
  suspicion or risk, strictly capped by the suspect_fps rate budget.
- Never let risk score confirm falls; never fabricate keypoints.
"""

from dataclasses import asdict, replace
import math
import threading
import time

from ai.appearance import embed_crop
from ai.fusion_detector import (FusionDetector, FusionTimings, attach_appearances,
                                box_iou, fuse_people)
from ai.posture_ensemble import merge_detections
from ai.person_gate import PersonGate
from ai.temporal_risk import AdaptiveScheduler, RiskAnalyzer
from ai.scene_quality import SceneQualityMonitor


class AdaptiveDetector:
    def __init__(self, *, confidence=0.4, image_size=416, threads=2,
                 pose_backend="openvino", pose_model_dir=None,
                 posture_model_dir=None, normal_fps=10, suspect_fps=15,
                 pose_interval=0.15, verify_interval=0.2, recovery_fps=6,
                 fusion=None, viewpoint="unknown", scene_monitor=None,
                 degraded_recheck_interval=None, appearance=False, device="cpu"):
        self._fusion = fusion if fusion is not None else FusionDetector(
            confidence=confidence, image_size=image_size, threads=threads,
            pose_backend=pose_backend, pose_model_dir=pose_model_dir,
            posture_backend="ensemble", posture_model_dir=posture_model_dir,
            appearance=appearance, device=device)
                                                                             
                                                                          
        self._appearance = bool(appearance)
        self.pose, self.posture = self._fusion.pose, self._fusion.posture
        self._schedule_values = dict(normal_fps=normal_fps, suspect_fps=suspect_fps,
                                     pose_interval=pose_interval, verify_interval=verify_interval,
                                     recovery_fps=recovery_fps)
        self.viewpoint = viewpoint if viewpoint is not None else "unknown"
        self.scene_monitor = scene_monitor if scene_monitor is not None else SceneQualityMonitor(viewpoint=self.viewpoint)
        if degraded_recheck_interval is not None:
            if not isinstance(degraded_recheck_interval, (int, float)) or isinstance(degraded_recheck_interval, bool):
                raise ValueError("degraded_recheck_interval must be a finite positive number.")
            if not math.isfinite(degraded_recheck_interval) or degraded_recheck_interval <= 0:
                raise ValueError("degraded_recheck_interval must be a finite positive number.")
            self._degraded_recheck_interval = float(degraded_recheck_interval)
        else:
            self._degraded_recheck_interval = None
        self._lock = threading.Lock()
        self._feedback = None
        self.reset()

    def reset(self):
        self.analyzer = RiskAnalyzer()
        self.scheduler = AdaptiveScheduler(**self._schedule_values)
        self._fusion.reset()
        self.risks = ()
        self.target_fps = self._schedule_values["normal_fps"]
        self._timestamp = None
        self._last_pose_at = None
        self.timings = FusionTimings(0.0, 0.0)
        self._shape = None
        self.last_metadata = {}
        self.counts = {"primary": 0, "pose": 0, "v1": 0, "v2": 0}
        self.crop_calls = 0
        self.person_gate = PersonGate()
        if hasattr(self, "scene_monitor") and self.scene_monitor is not None:
            self.scene_monitor.reset()
        with self._lock:
            self._feedback = None

    def feedback(self, tracks, timestamp):
        with self._lock:
            self._feedback = (tuple(tracks), timestamp)

    def predict(self, image):
        return self.predict_at(image, time.perf_counter())

    def predict_at(self, image, timestamp):
        if isinstance(timestamp, bool) or not math.isfinite(timestamp) or timestamp < 0:
            raise ValueError("Source timestamp must be finite and nonnegative.")
        if ((self._timestamp is not None
             and (timestamp < self._timestamp or timestamp - self._timestamp > .3))
                or (self._shape is not None and self._shape != tuple(image.shape))):
            self.reset()
        self._timestamp, self._shape = timestamp, tuple(image.shape)
        started = time.perf_counter()
        quality = self.scene_monitor.analyze(image, timestamp)
        prepared = self.posture.prepare(image)
        primary = self.posture.predict_prepared(prepared, members=("baseline",))
        self.counts["primary"] += 1
        primary_done = time.perf_counter()
        with self._lock:
            feedback, self._feedback = self._feedback, None
        if feedback is not None and 0 <= timestamp - feedback[1] <= 0.3:
            self.analyzer.observe_tracks(feedback[0], timestamp)
        self.risks = self.analyzer.update(fuse_people((), primary), timestamp, image.shape)
        plan = self.scheduler.plan(self.risks, timestamp, has_people=bool(primary))
        verifier = plan.verifier
        self.target_fps = plan.fps
        primary_risk_score = max((r.score for r in self.risks), default=0.0)
        poses, auxiliary = (), ()

                                
                                                                                                      
                                                       
                                                                                                    
                                                                             
                                                                                                          
                                                                                
                                                                        
        elapsed = (timestamp - self._last_pose_at) if self._last_pose_at is not None else float("inf")
        min_recheck_spacing = 1.0 / self._schedule_values["suspect_fps"] - 1e-9
        recheck_interval = max(
            min_recheck_spacing,
            self._degraded_recheck_interval if self._degraded_recheck_interval is not None else min_recheck_spacing
        )
        has_suspicion = plan.level in ("suspected", "high") or primary_risk_score >= 0.40
        degraded_recheck = quality.degraded and has_suspicion and elapsed >= recheck_interval

        run_pose = (plan.run_pose or self._last_pose_at is None
                    or timestamp - self._last_pose_at >= self._schedule_values["pose_interval"] - 1e-9
                    or (self._last_pose_at is not None
                        and timestamp - self._last_pose_at + 1 / plan.fps > .25)
                    or degraded_recheck)
        if run_pose:
            if hasattr(self.pose, "predict_prepared"):
                poses = self.pose.predict_prepared(prepared)
            else:
                poses = self.pose.predict(image)
            poses = self._fusion._recover(image, poses)
            self.crop_calls += getattr(self._fusion, "last_recovery_calls", 0)
            self.counts["pose"] += 1
            self._last_pose_at = timestamp
            pose_observations = fuse_people(poses, primary)
            refined = self.analyzer.refine(pose_observations, timestamp, image.shape)
            if refined:
                by_id = {risk.track_id: risk for risk in self.risks}
                by_id.update({risk.track_id: risk for risk in refined})
                self.risks = tuple(by_id.values())
                                                                              
                                                                             
                plan = self.scheduler.plan(self.risks, timestamp, has_people=bool(pose_observations))
                verifier = verifier or plan.verifier
                self.target_fps = plan.fps
                primary_risk_score = max((r.score for r in self.risks), default=0.0)
        pose_done = time.perf_counter()
        if verifier is not None:
            auxiliary = self.posture.predict_prepared(prepared, members=(verifier,))
            self.counts["v1" if verifier.endswith("v1") else "v2"] += 1
        postures = merge_detections((*primary, *auxiliary))
        completed = time.perf_counter()
        if hasattr(self._fusion, "_sample"):
            self._fusion._sample += 1
        self.timings = FusionTimings((pose_done - primary_done) * 1000,
                                    ((primary_done - started) + (completed - pose_done)) * 1000)
        quality_dict = quality.asdict()
        self.last_metadata = {
            "pose_observed": run_pose, "risk_level": plan.level,
            "risk_score": primary_risk_score,
            "target_fps": plan.fps, "verifier": verifier,
            "model_calls": dict(self.counts),
            "pose_crop_calls": self.crop_calls,
            "timings": asdict(self.timings),
            "risk_tracks": [asdict(r) for r in self.risks],
            "scene_quality": quality_dict,
            "scene_uncertainty": quality.uncertainty,
            "scene_status": quality.status,
            "viewpoint": quality.viewpoint,
            "degraded_scene": quality.degraded,
            "uncertainty_flags": list(quality.uncertainty_flags),
        }
        if run_pose:
            all_pts = [pt for p in poses for pt in getattr(p, "keypoints", ()) if len(pt) >= 3]
            mean_kpt_conf = float(sum(pt[2] for pt in all_pts) / len(all_pts)) if all_pts else 0.0
            vis_count = sum(1 for pt in all_pts if pt[2] >= 0.5)
            self.last_metadata["keypoint_mean_confidence"] = round(mean_kpt_conf, 3)
            self.last_metadata["keypoint_visible_count"] = vis_count
            self.last_metadata["weak_keypoint_evidence"] = bool(quality.degraded and (mean_kpt_conf < 0.5 or vis_count < 8))

        observations = fuse_people(poses, postures)
                                                                              
                                                                            
                                                                                
                                                                               
                                                                            
                                                                         
        def _fallen_support(person):
            fallen_boxes = [d for d in (*primary, *auxiliary)
                            if d.label.lower() == "fallen"
                            and box_iou(person.xyxy, d.xyxy) >= .3]
            fallen = max([person.fallen_confidence, *(d.confidence for d in fallen_boxes)])
            votes = sum(1 for group in (primary, auxiliary)
                        if any(d in fallen_boxes for d in group))
            return fallen, votes

        supported = [(person, *_fallen_support(person)) for person in observations]
        observations = tuple(
            replace(person, fallen_confidence=fallen, fallen_member_count=votes)
            for person, fallen, votes in supported)
        if run_pose:
            raw_count = len(observations)
            observations = self.person_gate.filter(observations, timestamp, image.shape)
            self.last_metadata["person_gate_rejected"] = raw_count - len(observations)
            self.last_metadata["person_gate_accepted"] = len(observations)
                                                                                 
                                                           
        if getattr(self, "_appearance", False):
            observations = attach_appearances(observations, image, embed_crop)
        return observations
