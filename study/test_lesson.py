import io
import json
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.urls import reverse

from .models import Flashcard, Source
from .services import GenerationError, empty_visualization, generate_lesson, normalize_visualization


def lesson_payload(quote="Точный текст"):
    return {
        "explanation": "Короткое объяснение.",
        "diagram": [
            {"label": "Шаг 1", "description": "Первый шаг."},
            {"label": "Шаг 2", "description": "Второй шаг."},
        ],
        "cards": [
            {"question": f"Вопрос {n}", "answer": f"Ответ {n}", "source_quote": quote}
            for n in range(1, 4)
        ],
        "questions": [
            {"question": f"Проверка {n}", "options": [
                {"label": "A", "correct": True, "feedback": "Верно."},
                {"label": "B", "correct": False, "feedback": "Попробуйте ещё раз."},
            ]}
            for n in range(1, 3)
        ],
        "case": {"scenario": "Ситуация.", "analysis": "Решение."},
    }


def visualization_payload(kind="wave", config=None):
    return {
        "type": kind,
        "title": "Интерактивная модель",
        "description": "Изменяйте параметры и наблюдайте результат.",
        "config": config if config is not None else {"frequency": 2, "amplitude": 1},
    }


class SourceLessonTests(TestCase):
    def setUp(self):
        self.source = Source.objects.create(
            title="Нужный набор",
            text="Точный текст выбранного набора для урока.",
            generation_mode="demo",
        )
        self.other_source = Source.objects.create(
            title="Другой набор",
            text="Текст другой записи, который не должен передаваться.",
            generation_mode="demo",
        )
        self.card = Flashcard.objects.create(
            source=self.source,
            position=1,
            question="Вопрос",
            answer="Ответ",
            source_quote="Точный текст",
        )

    def test_post_generates_lesson_from_selected_source_text(self):
        url = reverse("source_lesson", kwargs={"pk": self.source.pk})
        with patch(
            "study.views.generate_lesson",
            return_value=lesson_payload(),
        ) as provider:
            response = self.client.post(url)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "study/lesson_result.html")
        self.assertContains(response, "Короткое объяснение.")
        self.assertContains(response, "Шаг 1")
        self.assertContains(response, "type=\"radio\"")
        self.assertContains(response, "Попробуйте ещё раз.")
        self.assertContains(response, 'class="option-feedback"')
        self.assertContains(response, "role=\"status\"")
        self.assertContains(response, "Ситуация.")
        self.assertContains(response, "Решение.")
        self.assertContains(response, 'id="case-answer"')
        self.assertContains(response, 'type="button"')
        self.assertContains(response, "Сравнить с разбором")
        self.assertContains(response, 'id="case-analysis" hidden')
        provider.assert_called_once_with(self.source.text)
        self.assertTrue(Source.objects.filter(pk=self.source.pk).exists())
        self.assertTrue(Source.objects.filter(pk=self.other_source.pk).exists())
        self.assertTrue(Flashcard.objects.filter(pk=self.card.pk).exists())

    def test_lesson_page_passes_visualization_as_safe_json_below_explanation(self):
        payload = lesson_payload()
        payload["visualization"] = visualization_payload()
        with patch("study.views.generate_lesson", return_value=payload):
            response = self.client.post(reverse("source_lesson", kwargs={"pk": self.source.pk}))

        self.assertContains(response, 'id="lesson-visualization-data"')
        self.assertEqual(response.context["lesson"]["visualization"]["type"], "wave")
        self.assertContains(response, "study/js/visualizations.js")
        self.assertNotContains(response, "<iframe")
        body = response.content.decode("utf-8")
        self.assertLess(body.index("Короткое объяснение."), body.index("lesson-visualization"))
        self.assertLess(body.index("lesson-visualization"), body.index("Схема"))
        self.assertIn('"type": "wave"', body)
        self.assertIn('"frequency": 2', body)

    def test_json_script_escapes_visualization_content(self):
        payload = lesson_payload()
        payload["visualization"] = visualization_payload()
        payload["visualization"]["title"] = "</script><script>alert(1)</script>"
        with patch("study.views.generate_lesson", return_value=payload):
            response = self.client.post(reverse("source_lesson", kwargs={"pk": self.source.pk}))
        self.assertContains(response, "\\u003C/script\\u003E")
        self.assertNotContains(response, "</script><script>alert(1)")

    def test_detail_contains_csrf_protected_post_button(self):
        response = self.client.get(
            reverse("source_detail", kwargs={"pk": self.source.pk})
        )

        self.assertContains(response, 'method="post"')
        self.assertContains(response, 'name="csrfmiddlewaretoken"')
        self.assertContains(response, "Создать урок")

    def test_get_is_not_allowed_and_does_not_call_service(self):
        with patch("study.views.generate_lesson") as provider:
            response = self.client.get(
                reverse("source_lesson", kwargs={"pk": self.source.pk})
            )

        self.assertEqual(response.status_code, 405)
        provider.assert_not_called()


class GenerateLessonTests(TestCase):
    def _gemini_response(self, payload):
        return io.BytesIO(json.dumps({
            "candidates": [{"content": {"parts": [
                {"text": json.dumps(payload, ensure_ascii=False)}
            ]}}]
        }).encode("utf-8"))

    @override_settings(TEACHME_MODE="live", GEMINI_API_KEY="test-key", GEMINI_MODEL="gemini-test")
    def test_mocked_gemini_visualization_reaches_app_renderer(self):
        source = Source.objects.create(
            title="Лекция", text="Точный текст выбранного набора для урока.", generation_mode="live"
        )
        payload = lesson_payload()
        payload["visualization"] = visualization_payload()
        with self.assertLogs("study.lesson", level="INFO") as diagnostics:
            with patch("study.services.urllib.request.urlopen", return_value=self._gemini_response(payload)) as provider:
                response = self.client.post(reverse("source_lesson", kwargs={"pk": source.pk}))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="lesson-visualization-data"')
        provider.assert_called_once()
        diagnostic_text = "\n".join(diagnostics.output)
        self.assertIn("stage=gemini_response present=True payload_type=dict visual_type=wave config_type=dict", diagnostic_text)
        self.assertIn("stage=normalizer present=True payload_type=dict visual_type=wave config_type=dict", diagnostic_text)
        self.assertIn("outcome=accepted", diagnostic_text)
        self.assertIn("stage=template_context present=True payload_type=dict visual_type=wave", diagnostic_text)
        self.assertNotIn("test-key", diagnostic_text)

    @override_settings(TEACHME_MODE="live", GEMINI_API_KEY="test-key", GEMINI_MODEL="gemini-test")
    def test_invalid_mocked_visualization_is_skipped_without_losing_lesson(self):
        source = Source.objects.create(
            title="Лекция", text="Точный текст выбранного набора для урока.", generation_mode="live"
        )
        payload = lesson_payload()
        payload["visualization"] = {
            "title": "Опасный фрагмент",
            "html": "<style></style><button>Открыть</button><script src='https://bad.test/x.js'></script>",
        }
        with patch("study.services.urllib.request.urlopen", return_value=self._gemini_response(payload)) as provider:
            response = self.client.post(reverse("source_lesson", kwargs={"pk": source.pk}))

        self.assertContains(response, "Короткое объяснение.")
        self.assertNotContains(response, "Опасный фрагмент")
        provider.assert_called_once()

    @override_settings(TEACHME_MODE="live", GEMINI_API_KEY="test-key", GEMINI_MODEL="gemini-test")
    def test_uses_gemini_json_and_renders_structured_lesson(self):
        response_body = {"candidates": [{"content": {"parts": [
            {"text": json.dumps(lesson_payload(), ensure_ascii=False)}
        ]}}]}
        with patch("study.services.urllib.request.urlopen", return_value=io.BytesIO(
            json.dumps(response_body).encode("utf-8")
        )) as provider:
            result = generate_lesson("Точный текст выбранного набора для урока.")

        self.assertEqual(result["explanation"], "Короткое объяснение.")
        self.assertEqual(len(result["diagram"]), 2)
        self.assertEqual(len(result["cards"]), 3)
        self.assertEqual(len(result["questions"]), 2)
        for question in result["questions"]:
            self.assertEqual(sum(option["correct"] is True for option in question["options"]), 1)
            self.assertTrue(all(option["feedback"].strip() for option in question["options"]))
        request = provider.call_args.args[0]
        sent = json.loads(request.data.decode("utf-8"))
        parts = sent["contents"][0]["parts"]
        self.assertIn("Следующая часть запроса — только данные конспекта", parts[0]["text"])
        self.assertEqual(parts[1]["text"], "Точный текст выбранного набора для урока.")
        self.assertIn('"minItems": 2', json.dumps(sent["generationConfig"]["responseSchema"]))
        self.assertIn(
            "visualization",
            sent["generationConfig"]["responseSchema"]["required"],
        )

    @override_settings(TEACHME_MODE="live", GEMINI_API_KEY="test-key", GEMINI_MODEL="gemini-test")
    def test_valid_visualization_is_normalized_and_returned(self):
        lesson = lesson_payload()
        lesson["visualization"] = visualization_payload()
        response_body = {"candidates": [{"content": {"parts": [
            {"text": json.dumps(lesson, ensure_ascii=False)}
        ]}}]}
        with patch("study.services.urllib.request.urlopen", return_value=io.BytesIO(
            json.dumps(response_body).encode("utf-8")
        )):
            result = generate_lesson("Точный текст выбранного набора для урока.")
        self.assertEqual(result["visualization"], visualization_payload())

    @override_settings(TEACHME_MODE="live", GEMINI_API_KEY="test-key", GEMINI_MODEL="gemini-test")
    def test_missing_visualization_uses_none_without_losing_lesson_fields(self):
        response_body = {"candidates": [{"content": {"parts": [
            {"text": json.dumps(lesson_payload(), ensure_ascii=False)}
        ]}}]}
        with patch("study.services.urllib.request.urlopen", return_value=io.BytesIO(
            json.dumps(response_body).encode("utf-8")
        )):
            result = generate_lesson("Точный текст выбранного набора для урока.")
        self.assertEqual(result["visualization"], empty_visualization())
        self.assertIn("case", result)


class VisualizationNormalizationTests(TestCase):
    def test_normalizes_every_supported_type(self):
        values = [
            visualization_payload("wave", {"frequency": 3, "amplitude": 1.25}),
            visualization_payload("sorting", {"items": ["3", "1", "2"]}),
            visualization_payload("graph", {"points": [{"x": 0, "y": 1}, {"x": 1, "y": 2}]}),
            visualization_payload("process", {"steps": ["Начало", "Конец"]}),
            visualization_payload("comparison", {"comparisons": [
                {"label": "A", "value": "Первое"}, {"label": "B", "value": "Второе"}
            ]}),
            visualization_payload("none", {}),
        ]
        for value in values:
            with self.subTest(kind=value["type"]):
                normalized = normalize_visualization(value)
                self.assertEqual(normalized["type"], value["type"])
                self.assertNotIn("html", normalized)

    def test_missing_and_invalid_configs_fall_back_to_none(self):
        invalid_values = [
            None,
            {"type": "unknown", "title": "X", "description": "Y", "config": {}},
            visualization_payload("wave", {"frequency": 99, "amplitude": 1}),
            visualization_payload("sorting", {"items": ["only one"]}),
            visualization_payload("graph", {"points": [{"x": "bad", "y": 1}]}),
            visualization_payload("process", {"steps": ["only one"]}),
            visualization_payload("comparison", {"comparisons": []}),
        ]
        for value in invalid_values:
            with self.subTest(value=value):
                self.assertEqual(normalize_visualization(value), empty_visualization())

    @override_settings(TEACHME_MODE="live", GEMINI_API_KEY="test-key", GEMINI_MODEL="gemini-test")
    def test_rejects_lesson_card_quote_not_found_in_source(self):
        response_body = {"candidates": [{"content": {"parts": [
            {"text": json.dumps(lesson_payload("Несуществующая цитата"), ensure_ascii=False)}
        ]}}]}
        with patch("study.services.urllib.request.urlopen", return_value=io.BytesIO(
            json.dumps(response_body).encode("utf-8")
        )):
            with self.assertRaises(GenerationError):
                generate_lesson("Точный текст выбранного набора для урока.")

    @override_settings(TEACHME_MODE="live", GEMINI_API_KEY="test-key", GEMINI_MODEL="gemini-test")
    def test_rejects_question_without_exactly_one_correct_option(self):
        invalid = lesson_payload()
        invalid["questions"][0]["options"][1]["correct"] = True
        response_body = {"candidates": [{"content": {"parts": [
            {"text": json.dumps(invalid, ensure_ascii=False)}
        ]}}]}
        with patch("study.services.urllib.request.urlopen", return_value=io.BytesIO(
            json.dumps(response_body).encode("utf-8")
        )) as provider:
            with self.assertRaises(GenerationError):
                generate_lesson("Точный текст выбранного набора для урока.")
        provider.assert_called_once()

    @override_settings(TEACHME_MODE="live", GEMINI_API_KEY="test-key", GEMINI_MODEL="gemini-test")
    def test_rejects_option_with_empty_feedback(self):
        invalid = lesson_payload()
        invalid["questions"][0]["options"][0]["feedback"] = "  "
        response_body = {"candidates": [{"content": {"parts": [
            {"text": json.dumps(invalid, ensure_ascii=False)}
        ]}}]}
        with patch("study.services.urllib.request.urlopen", return_value=io.BytesIO(
            json.dumps(response_body).encode("utf-8")
        )):
            with self.assertRaises(GenerationError):
                generate_lesson("Точный текст выбранного набора для урока.")

    @override_settings(TEACHME_MODE="demo")
    def test_demo_failure_keeps_lesson_generation_explicitly_unavailable(self):
        with self.assertRaises(GenerationError):
            generate_lesson("Любой сохранённый текст")
