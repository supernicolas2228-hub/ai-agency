from __future__ import annotations

from typing import Literal

RouteName = Literal["coder", "designer", "marketer", "council"]


class Router:
    CODER_HINTS = ("код", "сайт", "деплой", "баг", "файл", "git", "server", "bash", "python")
    DESIGNER_HINTS = ("дизайн", "анимация", "картинка", "цвет", "макет", "ui", "ux", "референс")
    MARKETER_HINTS = ("текст", "пост", "маркетинг", "клиент", "продажи", "контент", "реклама")

    def route(self, text: str) -> RouteName:
        t = text.lower()
        score = {"coder": 0, "designer": 0, "marketer": 0}
        for hint in self.CODER_HINTS:
            if hint in t:
                score["coder"] += 1
        for hint in self.DESIGNER_HINTS:
            if hint in t:
                score["designer"] += 1
        for hint in self.MARKETER_HINTS:
            if hint in t:
                score["marketer"] += 1

        top = max(score.values()) if score else 0
        if top == 0:
            return "council"
        winners = [k for k, v in score.items() if v == top]
        if len(winners) > 1:
            return "council"
        return winners[0]  # type: ignore[return-value]
