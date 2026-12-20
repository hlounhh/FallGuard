"""Constant-velocity Kalman prediction for person boxes (pure Python).

State is the SORT 8-vector ``[cx, cy, a, h, vcx, vcy, va, vh]`` where ``a`` is
the width/height aspect ratio. Time is measured in frames (SORT semantics:
``dt=1.0`` between consecutive frames), so velocities are in pixels per frame
and every noise constant below is the classical SORT one exactly. Callers that
know the real inter-frame interval in seconds convert to frame units themselves
(``dt_frames = seconds * fps``); that keeps the filter's dynamics independent
of the camera frame rate.

Because the initial covariance, the process noise and the measurement noise are
all diagonal, and every observation dimension is independent, the 8x8 filter
decomposes exactly into four independent 2-state (position, velocity) filters.
That keeps the maths identical to SORT while staying dependency-free and cheap
enough to run per track per frame.

This module never decides anything about falls. It only answers "where would
this box be if the person kept moving at the observed velocity", which the
fall engine may use as a last-resort association hint during a fast fall.
"""

import math

_STD_WEIGHT_POSITION = 1.0 / 20.0
_STD_WEIGHT_VELOCITY = 1.0 / 160.0
                                                                               
                                                                              
                                                                               
                                                      
                                                                           
                                                        
                                                                          
                                                                             
                                                                      
                                                                              
                                                                          
                                                        
_Q_POS_MULT = 2.0
_Q_VEL_MULT = 4.0
_P_POS_STD_MULT = 2.0
_P_VEL_STD_MULT = 50.0
                                                                
_ASPECT_STD = 1e-2


def _finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


_MIN_HEIGHT = 1.0
_MIN_ASPECT = 1e-2
_MAX_ASPECT = 1e2


def to_xyah(xyxy):
    """Convert ``(x1, y1, x2, y2)`` to ``(cx, cy, aspect, height)``.

    Degenerate boxes are clamped rather than rejected: a detector can emit a
    one-pixel-high box for a person sliding along the floor, and an unbounded
    aspect ratio would poison the filter for every subsequent frame.
    """
    x1, y1, x2, y2 = (float(v) for v in xyxy)
    width = abs(x2 - x1)
    height = max(abs(y2 - y1), _MIN_HEIGHT)
    aspect = min(max(width / height, _MIN_ASPECT), _MAX_ASPECT)
    return ((x1 + x2) / 2.0, (y1 + y2) / 2.0, aspect, height)


def to_xyxy(measurement):
    """Convert ``(cx, cy, aspect, height)`` back to a ``(x1, y1, x2, y2)`` box."""
    cx, cy, aspect, height = measurement
    height = max(float(height), 1e-6)
    width = max(float(aspect), 1e-6) * height
    return (cx - width / 2.0, cy - height / 2.0, cx + width / 2.0, cy + height / 2.0)


class _AxisFilter:
    """Two-state (position, velocity) constant-velocity Kalman filter."""

    __slots__ = ("pos", "vel", "pp", "pv", "vv", "q_pos", "q_vel", "r")

    def __init__(self, position, q_pos, q_vel, r, p_pos, p_vel):
        self.pos = float(position)
        self.vel = 0.0
        self.pp = float(p_pos) ** 2
                                                                           
                                                                               
                                                                        
                                                              
        self.pv = float(p_pos) * float(p_vel)
        self.vv = float(p_vel) ** 2
        self.q_pos = float(q_pos) ** 2
        self.q_vel = float(q_vel) ** 2
        self.r = float(r) ** 2

    def predict(self, dt):
        self.pos += self.vel * dt
                                                     
        pp = self.pp + 2.0 * dt * self.pv + dt * dt * self.vv
        pv = self.pv + dt * self.vv
        self.pp, self.pv = pp + self.q_pos, pv
        self.vv = self.vv + self.q_vel

    def update(self, measurement):
                                                          
        gain_pos = self.pp / (self.pp + self.r)
        gain_vel = self.pv / (self.pp + self.r)
        residual = measurement - self.pos
        self.pos += gain_pos * residual
        self.vel += gain_vel * residual
        pp, pv, vv = self.pp, self.pv, self.vv
        self.pp = (1.0 - gain_pos) * pp
        self.pv = (1.0 - gain_pos) * pv
        self.vv = vv - gain_vel * pv


class BoxKalman:
    """Per-track constant-velocity predictor over an ``xyah`` box."""

    def __init__(self, *, dt_default=1.0, max_velocity=None):
        if not _finite(dt_default) or dt_default <= 0:
            raise ValueError("dt_default must be finite and positive.")
        if max_velocity is not None and (not _finite(max_velocity) or max_velocity <= 0):
            raise ValueError("max_velocity must be finite and positive.")
        self.dt_default = dt_default
                                                                              
                                                                           
        self.max_velocity = max_velocity
        self._axes = None
        self.hits = 0

    @property
    def initialised(self):
        return self._axes is not None

    def initiate(self, xyxy):
        cx, cy, aspect, height = to_xyah(xyxy)
        position_std = _STD_WEIGHT_POSITION * height
        velocity_std = _STD_WEIGHT_VELOCITY * height
        q_pos_std = _Q_POS_MULT * position_std
        q_vel_std = _Q_VEL_MULT * velocity_std
        p_pos_std = _P_POS_STD_MULT * position_std
        p_vel_std = _P_VEL_STD_MULT * velocity_std
        self._axes = [
            _AxisFilter(cx, q_pos_std, q_vel_std, position_std,
                        p_pos_std, p_vel_std),
            _AxisFilter(cy, q_pos_std, q_vel_std, position_std,
                        p_pos_std, p_vel_std),
                                                                               
                                                                
            _AxisFilter(aspect, _ASPECT_STD * q_pos_std / position_std,
                        _ASPECT_STD * q_vel_std / position_std, _ASPECT_STD,
                        _ASPECT_STD * p_pos_std / position_std,
                        _ASPECT_STD * p_vel_std / position_std),
            _AxisFilter(height, q_pos_std, q_vel_std, position_std,
                        p_pos_std, p_vel_std),
        ]
        self.hits = 1
        return self

    def predict(self, dt=None):
        """Advance the estimate by ``dt`` frames and return an ``xyxy`` box."""
        if self._axes is None:
            return None
        step = self.dt_default if dt is None else dt
        if not _finite(step) or step <= 0:
            step = self.dt_default
        for axis in self._axes:
            axis.predict(step)
        return self.box

    def update(self, xyxy):
        """Fold a real observation into the estimate."""
        measurement = to_xyah(xyxy)
        if self._axes is None:
            self.initiate(xyxy)
            return
        for axis, value in zip(self._axes, measurement):
            axis.update(value)
                                                                            
                                                                             
                                                                 
        aspect_axis, height_axis = self._axes[2], self._axes[3]
        aspect_axis.pos = min(max(aspect_axis.pos, _MIN_ASPECT), _MAX_ASPECT)
        height_axis.pos = max(height_axis.pos, _MIN_HEIGHT)
        self.hits += 1

    @property
    def measurement(self):
        if self._axes is None:
            return None
        return tuple(axis.pos for axis in self._axes)

    @property
    def velocity(self):
        """``(vcx, vcy, vh)`` in pixels per frame, for diagnostics only."""
        if self._axes is None:
            return None
        return (self._axes[0].vel, self._axes[1].vel, self._axes[3].vel)

    @property
    def box(self):
        measurement = self.measurement
        if measurement is None:
            return None
        cx, cy, aspect, height = measurement
        if height <= 0:
            return None
        if self.max_velocity is not None:
            vx, vy, vh = self.velocity
            cap = self.max_velocity * max(height, 1.0)
            if abs(vx) > cap or abs(vy) > cap or abs(vh) > cap:
                return None
        return to_xyxy(measurement)
