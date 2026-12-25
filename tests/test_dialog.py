"""Тесты хода беседы: уточняющие вопросы, предложение ответа GigaChat, сохранение ответа в Word."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ai_assistant import dialog  # noqa: E402

HIST = [{'q': 'Как дистанция напыления влияет на пористость?', 'a': 'С ростом дистанции пористость растёт [1].'}]


class FakeLLM:
    def __init__(self, reply):
        self.reply = reply
        self.calls = []

    def ask(self, messages, max_tokens=0, temperature=0):
        self.calls.append(messages[0]['content'])
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


class FollowupTests(unittest.TestCase):
    def test_no_history_no_call(self):
        llm = FakeLLM('что угодно')
        self.assertEqual(dialog.standalone_question(llm, [], 'А на твёрдость?'), 'А на твёрдость?')
        self.assertEqual(llm.calls, [])

    def test_short_followup_rewritten(self):
        llm = FakeLLM('Как дистанция напыления влияет на твёрдость?')
        out = dialog.standalone_question(llm, HIST, 'А на твёрдость?')
        self.assertEqual(out, 'Как дистанция напыления влияет на твёрдость?')
        self.assertIn('Как дистанция напыления влияет на пористость?', llm.calls[0])

    def test_long_standalone_question_not_sent(self):
        llm = FakeLLM('не должно вызываться')
        q = 'Какие методы нанесения теплозащитных покрытий применяют для лопаток турбин'
        self.assertEqual(dialog.standalone_question(llm, HIST, q), q)
        self.assertEqual(llm.calls, [])

    def test_new_topic_is_not_hijacked(self):
        # новый вопрос со своей темой: модель по ошибке «привязала» его к прошлому, такая подмена отклоняется
        llm = FakeLLM('Как дистанция напыления влияет на температуру покрытия?')
        q = 'Какова температура плавления никеля?'
        self.assertEqual(dialog.standalone_question(llm, HIST, q), q)

    def test_keeps_own_words(self):
        self.assertTrue(dialog.keeps_own_words('А на твёрдость?', 'Как дистанция влияет на твердость покрытия?'))
        self.assertFalse(dialog.keeps_own_words('Какова температура плавления никеля?',
                                                'Как дистанция влияет на температуру покрытия?'))

    def test_pronoun_question_is_candidate(self):
        self.assertTrue(dialog.is_followup_candidate('Почему это происходит при больших дистанциях', HIST))

    def test_bad_rewrite_falls_back(self):
        q = 'А на твёрдость?'
        for bad in ('', 'В найденных источниках этого нет.', 'x' * 500, 'строка\nвторая строка'):
            self.assertEqual(dialog.standalone_question(FakeLLM(bad), HIST, q), q)
        self.assertEqual(dialog.standalone_question(FakeLLM(RuntimeError('сеть')), HIST, q), q)

    def test_history_is_cleaned(self):
        h = dialog.clean_history([{'q': 'a' * 1000, 'a': 'b' * 1000}, 'мусор', {'q': ''}, {'q': '1'}, {'q': '2'}, {'q': '3'}])
        self.assertLessEqual(len(h), dialog.MAX_HISTORY_TURNS)
        self.assertTrue(all(len(t['q']) <= 400 and len(t['a']) <= 300 for t in h))
        self.assertEqual(dialog.clean_history('не список'), [])


class OfferTests(unittest.TestCase):
    def test_offer_when_not_found(self):
        self.assertTrue(dialog.should_offer_general({'answer': 'В найденных источниках этого нет.'}))
        self.assertTrue(dialog.should_offer_general(
            {'answer': 'К сожалению, не найдено релевантной информации в базе знаний.'}))

    def test_no_offer_off_topic(self):
        self.assertFalse(dialog.should_offer_general(
            {'answer': 'В найденных источниках этого нет.', 'off_topic': True}))

    def test_no_offer_for_normal_answer_or_key_problem(self):
        self.assertFalse(dialog.should_offer_general({'answer': 'Пористость растёт с дистанцией [1].'}))
        self.assertFalse(dialog.should_offer_general({'answer': 'Токены закончились', 'needs_key': True}))
        self.assertFalse(dialog.should_offer_general({'answer': ''}))

    def test_no_offer_for_censor_refusal(self):
        self.assertFalse(dialog.should_offer_general(
            {'answer': 'Генеративные языковые модели не обладают собственным мнением.'}))


class GeneralAnswerTests(unittest.TestCase):
    def test_citations_removed(self):
        out = dialog.general_answer(FakeLLM('Никель плавится при 1455 °C [1]. Это справочное значение [Источник 2].'),
                                    'Температура плавления никеля?')
        self.assertNotIn('[1]', out)
        self.assertNotIn('Источник', out)
        self.assertIn('1455', out)

    def test_failure_gives_none(self):
        self.assertIsNone(dialog.general_answer(FakeLLM(''), 'вопрос'))
        self.assertIsNone(dialog.general_answer(FakeLLM(RuntimeError('x')), 'вопрос'))
        self.assertIsNone(dialog.general_answer(None, 'вопрос'))


class ExportTests(unittest.TestCase):
    def test_docx_built(self):
        try:
            import docx  # noqa: F401
        except ImportError:
            self.skipTest('python-docx не установлен')
        from ai_assistant.answer_export import build_answer_docx
        from docx import Document
        import io
        data = build_answer_docx(
            'Что влияет на пористость?', '## Итог\n- **Дистанция** влияет [1]\n- Температура',
            sources=[{'source_num': 1, 'citation': 'Автор. Статья'}],
            figures=[{'image_path': 'C:\\x\\нет.png', 'caption': 'Рис. 1'}], general=True)
        text = '\n'.join(p.text for p in Document(io.BytesIO(data)).paragraphs)
        self.assertIn('Требует проверки', text)
        self.assertIn('Дистанция влияет [1]', text)
        self.assertNotIn('**', text)
        self.assertIn('[1] Автор. Статья', text)


if __name__ == '__main__':
    unittest.main()
