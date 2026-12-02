import copy
import io
import json
import logging
import re
import urllib.error
from pathlib import Path
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from .models import Flashcard, Source
from .services import (
    COMPARISON_LABEL_MAX_LENGTH,
    COMPARISON_VALUE_MAX_LENGTH,
    DESCRIPTION_MAX_LENGTH,
    GenerationError,
    PROCESS_STEP_MAX_LENGTH,
    SORTING_ITEM_MAX_LENGTH,
    TITLE_MAX_LENGTH,
    VISUALIZATION_CONFIG_FIELDS,
    VISUALIZATION_EXAMPLES,
    VISUALIZATION_PROMPT,
    VISUALIZATION_TYPES,
    WAVE_AMPLITUDE_RANGE,
    WAVE_FREQUENCY_RANGE,
    empty_visualization,
    generate_lesson,
    normalize_visualization,
    visualization_response_schema,
)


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
        self.assertContains(response, 'aria-label="Связи ключевых понятий конспекта"')
        self.assertContains(response, 'class="lesson-diagram-label"')
        self.assertContains(response, 'class="lesson-diagram-node"')
        self.assertContains(response, 'data-diagram-detail')
        self.assertContains(response, "Первый шаг.")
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
        self.assertIn("2–4 связанных понятия именно из конспекта", parts[0]["text"])
        self.assertEqual(parts[1]["text"], "Точный текст выбранного набора для урока.")
        self.assertIn('"minItems": 2', json.dumps(sent["generationConfig"]["responseSchema"]))
        self.assertIn(
            "visualization",
            sent["generationConfig"]["responseSchema"]["required"],
        )
        visualization_schema = sent["generationConfig"]["responseSchema"]["properties"]["visualization"]
        self.assertEqual(visualization_schema, visualization_response_schema())
        self.assertIn("anyOf", visualization_schema)
        self.assertIn(VISUALIZATION_PROMPT, parts[0]["text"])
        self.assertIn("Поля steps, items, points и comparisons для wave запрещены", parts[0]["text"])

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
            visualization_payload("wave", {"frequency": 2}),
            visualization_payload("wave", {"frequency": 2, "amplitude": 6}),
            visualization_payload("wave", {"frequency": "2", "amplitude": 1}),
            visualization_payload("wave", {"frequency": True, "amplitude": 1}),
            visualization_payload("sorting", {"items": ["only one"]}),
            visualization_payload("graph", {"points": [{"x": "bad", "y": 1}]}),
            visualization_payload("process", {"steps": ["only one"]}),
            visualization_payload("comparison", {"comparisons": []}),
        ]
        for value in invalid_values:
            with self.subTest(value=value):
                self.assertEqual(normalize_visualization(value), empty_visualization())

    def test_wave_renderer_ranges_match_server_validation(self):
        renderer = Path("study/static/study/js/visualizations.js").read_text(encoding="utf-8")
        self.assertIn('frequency.min = "0.1"', renderer)
        self.assertIn('frequency.max = "10"', renderer)
        self.assertIn('amplitude.min = "0.1"', renderer)
        self.assertIn('amplitude.max = "5"', renderer)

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


# ---------------------------------------------------------------------------
# Интерактивная визуализация: схема Gemini, prompt, normalize_visualization(),
# JS-рендерер и передача данных на страницу урока.
# ---------------------------------------------------------------------------

LESSON_TEXT = "Точный текст выбранного набора для урока."
RENDERER_PATH = Path(__file__).resolve().parent / "static" / "study" / "js" / "visualizations.js"

VALID_CONFIGS = {
    "wave": {"frequency": 3, "amplitude": 1.25},
    "sorting": {"items": ["3", "1", "2"]},
    "graph": {"points": [{"x": 0, "y": 1}, {"x": 1, "y": 2}]},
    "process": {"steps": ["Начало", "Конец"]},
    "comparison": {"comparisons": [
        {"label": "A", "value": "Первое"},
        {"label": "B", "value": "Второе"},
    ]},
}


def gemini_response(payload):
    return io.BytesIO(json.dumps({
        "candidates": [{"content": {"parts": [
            {"text": json.dumps(payload, ensure_ascii=False)}
        ]}}]
    }).encode("utf-8"))


class QuietLessonLogsMixin:
    """Не засорять вывод тестов сообщениями study.lesson в больших матрицах проверок."""

    def setUp(self):
        super().setUp()
        logger = logging.getLogger("study.lesson")
        previous = logger.disabled
        logger.disabled = True
        self.addCleanup(setattr, logger, "disabled", previous)


class VisualizationSchemaTests(SimpleTestCase):
    def branches(self):
        return visualization_response_schema()["anyOf"]

    def branch(self, kind):
        return next(b for b in self.branches() if b["properties"]["type"]["enum"] == [kind])

    def test_has_a_separate_branch_for_every_type(self):
        kinds = [branch["properties"]["type"]["enum"] for branch in self.branches()]
        self.assertEqual(kinds, [[kind] for kind in (*VISUALIZATION_TYPES, "none")])

    def test_each_branch_requires_exactly_the_fields_of_its_own_type(self):
        for kind in VISUALIZATION_TYPES:
            with self.subTest(kind=kind):
                branch = self.branch(kind)
                config = branch["properties"]["config"]
                expected = set(VISUALIZATION_CONFIG_FIELDS[kind])
                self.assertEqual(set(config["properties"]), expected)
                self.assertEqual(set(config["required"]), expected)
                self.assertEqual(set(branch["required"]), {"type", "title", "description", "config"})

    def test_config_fields_of_different_types_never_overlap(self):
        owners = {}
        for kind in VISUALIZATION_TYPES:
            for field in self.branch(kind)["properties"]["config"]["properties"]:
                self.assertNotIn(field, owners, f"{field} встречается в {owners.get(field)} и в {kind}")
                owners[field] = kind

    def test_wave_branch_requires_frequency_and_amplitude_and_has_no_steps(self):
        config = self.branch("wave")["properties"]["config"]
        self.assertEqual(config["required"], ["frequency", "amplitude"])
        self.assertNotIn("steps", config["properties"])
        frequency, amplitude = config["properties"]["frequency"], config["properties"]["amplitude"]
        self.assertEqual((frequency["minimum"], frequency["maximum"]), WAVE_FREQUENCY_RANGE)
        self.assertEqual((amplitude["minimum"], amplitude["maximum"]), WAVE_AMPLITUDE_RANGE)

    def test_none_branch_describes_only_the_type(self):
        none_branch = self.branch("none")
        self.assertEqual(list(none_branch["properties"]), ["type"])
        self.assertEqual(none_branch["required"], ["type"])

    def test_schema_declares_only_known_data_fields(self):
        def property_names(node):
            names = set()
            if isinstance(node, dict):
                names |= set(node.get("properties", {}))
                for value in node.values():
                    names |= property_names(value)
            elif isinstance(node, list):
                for value in node:
                    names |= property_names(value)
            return names

        allowed = {"type", "title", "description", "config", "frequency", "amplitude",
                   "items", "points", "x", "y", "steps", "comparisons", "label", "value"}
        self.assertEqual(property_names(visualization_response_schema()) - allowed, set())


class VisualizationPromptTests(SimpleTestCase):
    def test_prompt_describes_config_of_every_type(self):
        lines = VISUALIZATION_PROMPT.splitlines()
        for kind, fields in VISUALIZATION_CONFIG_FIELDS.items():
            with self.subTest(kind=kind):
                line = next(line for line in lines if line.startswith(f"- {kind}:"))
                for field in fields:
                    self.assertIn(field, line)

    def test_prompt_forbids_mixing_fields_and_steps_for_wave(self):
        self.assertIn("Поля steps, items, points и comparisons для wave запрещены", VISUALIZATION_PROMPT)
        self.assertIn("поля разных типов смешивать нельзя", VISUALIZATION_PROMPT)
        self.assertIn("frequency", VISUALIZATION_PROMPT)
        self.assertIn("amplitude", VISUALIZATION_PROMPT)

    def test_prompt_forbids_html_and_javascript(self):
        self.assertIn("Не возвращай HTML, JavaScript", VISUALIZATION_PROMPT)

    def test_every_prompt_example_is_accepted_unchanged_by_the_normalizer(self):
        logging.getLogger("study.lesson").disabled = True
        self.addCleanup(setattr, logging.getLogger("study.lesson"), "disabled", False)
        for kind, example in VISUALIZATION_EXAMPLES.items():
            with self.subTest(kind=kind):
                self.assertIn(json.dumps(example, ensure_ascii=False), VISUALIZATION_PROMPT)
                normalized = normalize_visualization(example)
                if kind == "none":
                    self.assertEqual(normalized, empty_visualization())
                else:
                    self.assertEqual(normalized, example)


class VisualizationNormalizerTests(QuietLessonLogsMixin, SimpleTestCase):
    def assertRejected(self, value):
        self.assertEqual(normalize_visualization(value), empty_visualization())

    def test_accepts_correct_config_for_every_type(self):
        for kind, config in VALID_CONFIGS.items():
            with self.subTest(kind=kind):
                value = visualization_payload(kind, copy.deepcopy(config))
                normalized = normalize_visualization(value)
                self.assertEqual(normalized["type"], kind)
                self.assertEqual(normalized["config"], config)
                self.assertEqual(normalized["title"], value["title"])

    def test_reported_gemini_mistake_is_rejected(self):
        value = visualization_payload("wave", {"frequency": 2, "steps": ["Частота", "Амплитуда", "Длина волны"]})
        self.assertRejected(value)

    def test_config_of_another_type_is_rejected_for_every_type(self):
        for kind in VALID_CONFIGS:
            for other, config in VALID_CONFIGS.items():
                if other == kind:
                    continue
                with self.subTest(kind=kind, config_of=other):
                    self.assertRejected(visualization_payload(kind, copy.deepcopy(config)))

    def test_valid_config_with_a_field_of_another_type_is_rejected(self):
        for kind, config in VALID_CONFIGS.items():
            for other, foreign in VALID_CONFIGS.items():
                if other == kind:
                    continue
                mixed = {**copy.deepcopy(config), **copy.deepcopy(foreign)}
                with self.subTest(kind=kind, extra_from=other):
                    self.assertRejected(visualization_payload(kind, mixed))

    def test_missing_required_field_is_rejected(self):
        for kind, config in VALID_CONFIGS.items():
            for field in config:
                partial = {key: value for key, value in copy.deepcopy(config).items() if key != field}
                with self.subTest(kind=kind, missing=field):
                    self.assertRejected(visualization_payload(kind, partial))

    def test_empty_or_wrong_config_container_is_rejected(self):
        for kind in VALID_CONFIGS:
            for config in ({}, [], "text", 5, None):
                with self.subTest(kind=kind, config=config):
                    value = visualization_payload(kind)
                    value["config"] = config
                    self.assertRejected(value)

    def test_none_is_always_empty_visualization(self):
        for value in (
            {"type": "none"},
            {"type": "none", "title": "", "description": "", "config": {}},
            {"type": "none", "title": "X", "description": "Y", "config": {"frequency": 1}},
        ):
            with self.subTest(value=value):
                self.assertEqual(normalize_visualization(value), empty_visualization())

    def test_wrong_shapes_and_types_never_raise(self):
        values = [None, "text", 5, 1.5, True, [], [{"type": "wave"}], {}]
        values += [visualization_payload(kind) for kind in ("", "WAVE", "unknown", "constructor")]
        for bad_type in (None, 5, True, ["wave"], {"a": 1}):
            value = visualization_payload("wave")
            value["type"] = bad_type
            values.append(value)
        for value in values:
            with self.subTest(value=value):
                self.assertRejected(value)

    def test_extra_top_level_fields_are_rejected(self):
        for extra in ({"html": "<b>x</b>"}, {"script": "alert(1)"}, {"id": 1}):
            with self.subTest(extra=extra):
                self.assertRejected({**visualization_payload("wave"), **extra})

    def test_title_and_description_are_validated(self):
        for field, limit in (("title", TITLE_MAX_LENGTH), ("description", DESCRIPTION_MAX_LENGTH)):
            with self.subTest(field=field):
                ok = visualization_payload("wave")
                ok[field] = "а" * limit
                self.assertEqual(normalize_visualization(ok)["type"], "wave")
                for bad in ("а" * (limit + 1), "", "   ", None, 5, ["x"]):
                    value = visualization_payload("wave")
                    value[field] = bad
                    self.assertRejected(value)
                missing = visualization_payload("wave")
                del missing[field]
                self.assertRejected(missing)

    def test_text_is_stripped(self):
        value = visualization_payload("sorting", {"items": [" b ", "a ", " c"]})
        value["title"] = "  Заголовок  "
        normalized = normalize_visualization(value)
        self.assertEqual(normalized["config"]["items"], ["b", "a", "c"])
        self.assertEqual(normalized["title"], "Заголовок")

    def test_wave_number_boundaries(self):
        low_f, high_f = WAVE_FREQUENCY_RANGE
        low_a, high_a = WAVE_AMPLITUDE_RANGE
        for frequency, amplitude in ((low_f, low_a), (high_f, high_a)):
            with self.subTest(frequency=frequency, amplitude=amplitude):
                result = normalize_visualization(visualization_payload("wave", {"frequency": frequency, "amplitude": amplitude}))
                self.assertEqual(result["config"], {"frequency": float(frequency), "amplitude": float(amplitude)})
        for frequency, amplitude in ((low_f - 0.01, 1), (high_f + 0.01, 1), (1, low_a - 0.01), (1, high_a + 0.01), (0, 1), (-1, 1)):
            with self.subTest(frequency=frequency, amplitude=amplitude):
                self.assertRejected(visualization_payload("wave", {"frequency": frequency, "amplitude": amplitude}))

    def test_non_numbers_are_rejected_for_numeric_fields(self):
        bad_numbers = ["2", "", None, True, False, [2], {"v": 2}, float("nan"), float("inf"), -float("inf"), 10 ** 400]
        for bad in bad_numbers:
            with self.subTest(wave_frequency=bad):
                self.assertRejected(visualization_payload("wave", {"frequency": bad, "amplitude": 1}))
            with self.subTest(wave_amplitude=bad):
                self.assertRejected(visualization_payload("wave", {"frequency": 1, "amplitude": bad}))
            with self.subTest(graph_x=bad):
                self.assertRejected(visualization_payload("graph", {"points": [{"x": bad, "y": 1}, {"x": 1, "y": 2}]}))

    def test_list_size_boundaries(self):
        def sorting(n): return visualization_payload("sorting", {"items": [str(i) for i in range(n)]})
        def graph(n): return visualization_payload("graph", {"points": [{"x": i, "y": i} for i in range(n)]})
        def process(n): return visualization_payload("process", {"steps": [str(i) for i in range(n)]})
        def comparison(n): return visualization_payload("comparison", {"comparisons": [{"label": str(i), "value": "v"} for i in range(n)]})
        for name, build, accepted, rejected in (
            ("sorting", sorting, (3, 12), (0, 2, 13)),
            ("graph", graph, (2, 20), (0, 1, 21)),
            ("process", process, (2, 10), (0, 1, 11)),
            ("comparison", comparison, (2, 4), (0, 1, 5)),
        ):
            for n in accepted:
                with self.subTest(kind=name, count=n, expected="accepted"):
                    self.assertEqual(normalize_visualization(build(n))["type"], name)
            for n in rejected:
                with self.subTest(kind=name, count=n, expected="rejected"):
                    self.assertRejected(build(n))

    def test_text_length_boundaries(self):
        cases = (
            ("sorting", lambda text: {"items": [text, "b", "c"]}, SORTING_ITEM_MAX_LENGTH),
            ("process", lambda text: {"steps": [text, "b"]}, PROCESS_STEP_MAX_LENGTH),
            ("comparison", lambda text: {"comparisons": [{"label": text, "value": "v"}, {"label": "b", "value": "v"}]}, COMPARISON_LABEL_MAX_LENGTH),
            ("comparison", lambda text: {"comparisons": [{"label": "a", "value": text}, {"label": "b", "value": "v"}]}, COMPARISON_VALUE_MAX_LENGTH),
        )
        for kind, build, limit in cases:
            with self.subTest(kind=kind, limit=limit, expected="accepted"):
                self.assertEqual(normalize_visualization(visualization_payload(kind, build("я" * limit)))["type"], kind)
            for bad in ("я" * (limit + 1), "", "   ", None, 5):
                with self.subTest(kind=kind, limit=limit, bad=bad):
                    self.assertRejected(visualization_payload(kind, build(bad)))

    def test_graph_coordinate_limit(self):
        ok = visualization_payload("graph", {"points": [{"x": -1000, "y": 1000}, {"x": 1000, "y": -1000}]})
        self.assertEqual(normalize_visualization(ok)["type"], "graph")
        for x, y in ((1000.1, 0), (-1000.1, 0), (0, 1001), (0, -1001)):
            with self.subTest(x=x, y=y):
                self.assertRejected(visualization_payload("graph", {"points": [{"x": x, "y": y}, {"x": 0, "y": 0}]}))

    def test_items_inside_lists_must_have_exact_shape(self):
        bad_points = (["x", "y"], [1, 2], {"x": 1}, {"x": 1, "y": 2, "z": 3}, {"y": 2}, None)
        for point in bad_points:
            with self.subTest(point=point):
                self.assertRejected(visualization_payload("graph", {"points": [point, {"x": 1, "y": 2}]}))
        bad_comparisons = ("text", ["a", "b"], {"label": "a"}, {"value": "v"}, {"label": "a", "value": "v", "extra": 1}, None)
        for item in bad_comparisons:
            with self.subTest(comparison=item):
                self.assertRejected(visualization_payload("comparison", {"comparisons": [item, {"label": "b", "value": "v"}]}))
        for kind, key in (("sorting", "items"), ("process", "steps")):
            for container in ("text", {"a": 1}, None, 5):
                with self.subTest(kind=kind, container=container):
                    self.assertRejected(visualization_payload(kind, {key: container}))

    def test_input_is_not_modified_and_result_is_independent_and_idempotent(self):
        for kind, config in VALID_CONFIGS.items():
            with self.subTest(kind=kind):
                value = visualization_payload(kind, copy.deepcopy(config))
                snapshot = copy.deepcopy(value)
                normalized = normalize_visualization(value)
                self.assertEqual(value, snapshot)
                self.assertIsNot(normalized["config"], value["config"])
                self.assertEqual(normalize_visualization(normalized), normalized)


class VisualizationRejectionLoggingTests(SimpleTestCase):
    def test_rejection_is_logged_as_warning_with_reason_and_without_values(self):
        value = visualization_payload("wave", {"frequency": 2, "steps": ["Секретный текст"]})
        with self.assertLogs("study.lesson", level="WARNING") as captured:
            result = normalize_visualization(value)
        self.assertEqual(result, empty_visualization())
        text = "\n".join(captured.output)
        self.assertIn("outcome=rejected", text)
        self.assertIn("missing fields ['amplitude']", text)
        self.assertIn("config_keys=['frequency', 'steps']", text)
        self.assertNotIn("Секретный текст", text)

    def test_unexpected_fields_are_named_in_the_reason(self):
        value = visualization_payload("wave", {"frequency": 2, "amplitude": 1, "steps": ["a"]})
        with self.assertLogs("study.lesson", level="WARNING") as captured:
            normalize_visualization(value)
        self.assertIn("unexpected fields ['steps']", "\n".join(captured.output))

    def test_accepted_visualization_does_not_log_warnings(self):
        with self.assertNoLogs("study.lesson", level="WARNING"):
            normalize_visualization(visualization_payload("wave"))


class GenerateLessonVisualizationTests(QuietLessonLogsMixin, SimpleTestCase):
    def generate(self, visualization):
        payload = lesson_payload()
        if visualization is not None:
            payload["visualization"] = visualization
        with patch("study.services.urllib.request.urlopen", return_value=gemini_response(payload)) as provider:
            result = generate_lesson(LESSON_TEXT)
        return result, provider

    @override_settings(TEACHME_MODE="live", GEMINI_API_KEY="test-key", GEMINI_MODEL="gemini-test")
    def test_every_visualization_type_survives_generate_lesson(self):
        for kind, example in VISUALIZATION_EXAMPLES.items():
            if kind == "none":
                continue
            with self.subTest(kind=kind):
                result, _ = self.generate(copy.deepcopy(example))
                self.assertEqual(result["visualization"], example)
                for field in ("explanation", "diagram", "cards", "questions", "case"):
                    self.assertIn(field, result)

    @override_settings(TEACHME_MODE="live", GEMINI_API_KEY="test-key", GEMINI_MODEL="gemini-test")
    def test_reported_wave_with_steps_is_rejected_but_lesson_is_kept(self):
        bad = visualization_payload("wave", {"frequency": 2, "steps": ["Частота", "Амплитуда", "Длина волны"]})
        result, _ = self.generate(bad)
        self.assertEqual(result["visualization"], empty_visualization())
        self.assertEqual(result["explanation"], "Короткое объяснение.")
        self.assertEqual(len(result["cards"]), 3)
        self.assertEqual(len(result["questions"]), 2)

    @override_settings(TEACHME_MODE="live", GEMINI_API_KEY="test-key", GEMINI_MODEL="gemini-test")
    def test_none_from_gemini_gives_empty_visualization(self):
        result, _ = self.generate({"type": "none"})
        self.assertEqual(result["visualization"], empty_visualization())

    @override_settings(TEACHME_MODE="live", GEMINI_API_KEY="test-key", GEMINI_MODEL="gemini-test")
    def test_request_contains_per_type_schema_and_visualization_prompt(self):
        _, provider = self.generate(visualization_payload("wave"))
        sent = json.loads(provider.call_args.args[0].data.decode("utf-8"))
        generation_config = sent["generationConfig"]
        self.assertEqual(generation_config["responseSchema"]["properties"]["visualization"], visualization_response_schema())
        self.assertIn("visualization", generation_config["responseSchema"]["required"])
        self.assertIn(VISUALIZATION_PROMPT, sent["contents"][0]["parts"][0]["text"])

    @override_settings(TEACHME_MODE="live", GEMINI_API_KEY="test-key", GEMINI_MODEL="gemini-test")
    def test_http_error_from_gemini_is_a_generation_error(self):
        error = urllib.error.HTTPError(
            "https://example.test", 400, "Bad Request", {}, io.BytesIO(b'{"error": {"message": "bad schema"}}')
        )
        with patch("study.services.urllib.request.urlopen", side_effect=error):
            with self.assertRaises(GenerationError) as caught:
                generate_lesson(LESSON_TEXT)
        self.assertIn("400", str(caught.exception))
        self.assertIn("bad schema", str(caught.exception))


class LessonPageVisualizationTests(QuietLessonLogsMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.source = Source.objects.create(title="Набор", text=LESSON_TEXT, generation_mode="demo")
        self.url = reverse("source_lesson", kwargs={"pk": self.source.pk})

    @staticmethod
    def embedded(response):
        match = re.search(
            r'<script id="lesson-visualization-data" type="application/json">(.*?)</script>',
            response.content.decode("utf-8"),
            re.S,
        )
        assert match, "json_script с визуализацией не найден на странице"
        return json.loads(match.group(1))

    def post_with(self, visualization):
        payload = lesson_payload()
        payload["visualization"] = visualization
        with patch("study.views.generate_lesson", return_value=payload):
            return self.client.post(self.url)

    def test_every_type_is_embedded_between_explanation_and_scheme(self):
        for kind in VISUALIZATION_TYPES:
            with self.subTest(kind=kind):
                visualization = normalize_visualization(copy.deepcopy(VISUALIZATION_EXAMPLES[kind]))
                response = self.post_with(visualization)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(self.embedded(response), visualization)
                body = response.content.decode("utf-8")
                explanation = body.index("<h2>Объяснение</h2>")
                section = body.index('<section class="lesson-visualization"')
                scheme = body.index("<h2>Схема</h2>")
                self.assertLess(explanation, section)
                self.assertLess(section, scheme)
                self.assertLess(body.index('id="lesson-visualization-data"'), section)
                self.assertIn('id="lesson-visualization" hidden', body)
                self.assertContains(response, "study/js/visualizations.js")

    def test_none_keeps_the_block_hidden_and_the_rest_of_the_lesson(self):
        response = self.post_with(empty_visualization())
        self.assertEqual(self.embedded(response), empty_visualization())
        self.assertContains(response, 'id="lesson-visualization" hidden')
        for text in ("<h2>Схема</h2>", "Карточки для повторения", "Проверьте себя", "Практический кейс"):
            self.assertContains(response, text)

    @override_settings(TEACHME_MODE="live", GEMINI_API_KEY="test-key", GEMINI_MODEL="gemini-test")
    def test_live_wave_reaches_the_page_through_the_real_service(self):
        payload = lesson_payload()
        payload["visualization"] = visualization_payload("wave", {"frequency": 4, "amplitude": 2})
        with patch("study.services.urllib.request.urlopen", return_value=gemini_response(payload)):
            response = self.client.post(self.url)
        embedded = self.embedded(response)
        self.assertEqual(embedded["type"], "wave")
        self.assertEqual(embedded["config"], {"frequency": 4, "amplitude": 2})

    @override_settings(TEACHME_MODE="live", GEMINI_API_KEY="test-key", GEMINI_MODEL="gemini-test")
    def test_live_wave_with_steps_gives_none_but_the_lesson_still_renders(self):
        payload = lesson_payload()
        payload["visualization"] = visualization_payload(
            "wave", {"frequency": 2, "steps": ["Частота", "Амплитуда", "Длина волны"]}
        )
        with patch("study.services.urllib.request.urlopen", return_value=gemini_response(payload)):
            response = self.client.post(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.embedded(response), empty_visualization())
        self.assertContains(response, "Короткое объяснение.")
        self.assertContains(response, "<h2>Схема</h2>")


class VisualizationRendererSourceTests(SimpleTestCase):
    def setUp(self):
        self.renderer = RENDERER_PATH.read_text(encoding="utf-8")

    def test_every_visualization_type_has_a_renderer(self):
        match = re.search(r"const renderers = \{(.*?)\};", self.renderer, re.S)
        self.assertIsNotNone(match)
        registered = set(re.findall(r"(\w+): render\w+", match.group(1)))
        self.assertEqual(registered, set(VISUALIZATION_TYPES))

    def test_renderer_builds_dom_without_html_injection_or_code_execution(self):
        for forbidden in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function", "setTimeout(\"", "importScripts"):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, self.renderer)

    def test_renderer_validates_config_and_reveals_block_only_after_rendering(self):
        self.assertIn("validators[kind](config)", self.renderer)
        self.assertLess(self.renderer.index("render(config);"), self.renderer.index("section.hidden = false;"))
        self.assertEqual(self.renderer.count("section.hidden = false;"), 1)