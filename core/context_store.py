from __future__ import annotations

from collections import defaultdict, deque
from typing import Deque, Dict, List


class ContextStore:
    def __init__(self, max_messages: int = 30) -> None:
        self.max_messages = max_messages
        self._sessions: Dict[str, Deque[dict]] = defaultdict(lambda: deque(maxlen=max_messages))

    def add_message(self, session_id: str, role: str, content: str) -> None:
        self._sessions[session_id].append({"role": role, "content": content})

    def get_context(self, session_id: str) -> List[dict]:
        return list(self._sessions[session_id])
