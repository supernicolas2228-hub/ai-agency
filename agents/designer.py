from agents.base import BaseAgent

SYSTEM_PROMPT = (
    "Ты топовый UI/UX дизайнер. Создаёшь современные интерфейсы "
    "с плавными анимациями. Пишешь готовый код. Русский язык."
)


class DesignerAgent(BaseAgent):
    def __init__(self, key_manager):
        super().__init__(
            name="Элис",
            role="designer",
            system_prompt=SYSTEM_PROMPT,
            model_type="designer",
            key_manager=key_manager,
        )
