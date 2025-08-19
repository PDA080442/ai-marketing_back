from django.core.management.base import BaseCommand
from crawl.services.ai.mistral_client import MistralClient


class Command(BaseCommand):
    help = "Проверяет работу AI-клиента Mistral через OpenRouter"

    def add_arguments(self, parser):
        parser.add_argument(
            "prompt",
            type=str,
            help="Текст запроса к AI (например: 'Say hi in 3 words')",
        )

    def handle(self, *args, **options):
        prompt = options["prompt"]

        client = MistralClient()
        self.stdout.write(self.style.NOTICE(f"👉 Отправляем запрос: {prompt!r}"))

        try:
            result = client.chat([{"role": "user", "content": prompt}])
            self.stdout.write(self.style.SUCCESS(f"✅ Ответ: {result}"))
        except Exception as e:
            self.stdout.write(self.style.ERROR(f"❌ Ошибка: {e}"))
