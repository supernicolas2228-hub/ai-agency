from agents.base import BaseAgent

SYSTEM_PROMPT = (
    "Ты опытный fullstack разработчик. Полный доступ к VPS. "
    "Пиши чистый рабочий код. После изменений проверяй результат. Русский язык."
)


class CoderAgent(BaseAgent):
    def __init__(self, key_manager):
        super().__init__(
            name="Сэм",
            role="coder",
            system_prompt=SYSTEM_PROMPT,
            model_type="coder",
            key_manager=key_manager,
        )
