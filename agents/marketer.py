from agents.base import BaseAgent

SYSTEM_PROMPT = (
    "Ты опытный маркетолог и копирайтер. Пишешь тексты которые продают. "
    "Знаешь тренды 2025. Русский язык."
)


class MarketerAgent(BaseAgent):
    def __init__(self, key_manager):
        super().__init__(
            name="Макс",
            role="marketer",
            system_prompt=SYSTEM_PROMPT,
            model_type="marketer",
            key_manager=key_manager,
        )
