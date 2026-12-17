from collections import deque


class RestartLimiter:
    def __init__(self, max_restarts: int = 3, window_sec: float = 600.0) -> None:
        self.max_restarts = max_restarts
        self.window_sec = window_sec
        self._history = deque()

    def allow(self, now: float) -> bool:
        while self._history and now - self._history[0] >= self.window_sec:
            self._history.popleft()
        if len(self._history) >= self.max_restarts:
            return False
        self._history.append(now)
        return True
