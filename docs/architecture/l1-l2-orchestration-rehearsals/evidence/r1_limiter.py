from collections import deque

class RateLimiter:
    """Sliding-window rate limiter: max `limit` requests per `window_sec`."""
    def __init__(self, limit: int, window_sec: float):
        self.limit = limit
        self.window_sec = window_sec
        self._hits = {}

    def allow(self, key: str, now: float) -> bool:
        q = self._hits.setdefault(key, deque())
        while q and (now - q[0]) >= self.window_sec:
            q.popleft()
        if len(q) >= self.limit:
            return False
        q.append(now)
        return True

    def remaining(self, key: str, now: float) -> int:
        q = self._hits.setdefault(key, deque())
        while q and (now - q[0]) >= self.window_sec:
            q.popleft()
        return max(0, self.limit - len(q))

    def reset(self, key: str) -> None:
        self._hits.pop(key, None)
