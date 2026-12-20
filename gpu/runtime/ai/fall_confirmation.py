"""Require observed fall time; a short uncertain frame pauses verification."""
class FallConfirmation:
    GAP_LIMIT = .3

    def __init__(self):
        self.reset()

    def reset(self):
        self.since = self.last = self.last_positive = None
        self.observed = 0.
        self.positive = False

    def update(self, timestamp, positive, seconds, *, clear=False):
        if clear:
            self.reset()
            return False
        if self.last_positive is not None and timestamp-self.last_positive > self.GAP_LIMIT:
            self.reset()
        if not positive:
            self.positive = False
            self.last = timestamp
            return False
        if self.since is None:
            self.since = timestamp
        elif self.positive and self.last is not None:
            self.observed += timestamp-self.last
                                                                                
        if timestamp-self.since-self.observed > self.GAP_LIMIT + 1e-9:
            self.reset()
            self.since = timestamp
        self.last = self.last_positive = timestamp
        self.positive = True
        return self.observed + 1e-9 >= seconds
