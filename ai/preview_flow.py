"""Bound preview traffic independently of inference and incident delivery."""


class PreviewFlow:
    def __init__(self):
        self.pending = {}
        self.enabled = False
        self.reduced_until = 0.

    def acknowledge(self, receipt, now):
        self.enabled = True
        sent = self.pending.pop(receipt, None)
        if sent is not None and now - sent > .55:
            self.reduced_until = now + 4.

    def sent(self, receipt, now):
        if self.enabled:
            self.pending[receipt] = now

    def allow(self, now):
        if not self.pending:
            return True
        age = now - next(iter(self.pending.values()))
        if age >= 1.2:
                                                                                    
            self.pending.clear()
            self.reduced_until = now + 5.
            return True
        if age > .55:
            self.reduced_until = now + 4.
            return False
        return len(self.pending) < (6 if now < self.reduced_until else 10)
