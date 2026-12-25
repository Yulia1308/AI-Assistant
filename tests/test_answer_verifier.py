# -*- coding: utf-8 -*-
"""Запуск из корня проекта:  python tests/test_answer_verifier.py"""
import os
import subprocess
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
from ai_assistant import answer_verifier as av  # noqa: E402


def _pdf_text(path):
    """Текст PDF: pdftotext, если нет — pypdf / PyPDF2 / PyMuPDF; иначе None."""
    try:
        return subprocess.run(['pdftotext', '-layout', path, '-'], capture_output=True,
                              text=True).stdout
    except FileNotFoundError:
        pass
    for mod in ('pypdf', 'PyPDF2'):
        try:
            lib = __import__(mod)
            return '\n'.join((pg.extract_text() or '') for pg in lib.PdfReader(path).pages)
        except Exception:
            continue
    try:
        import fitz
        return '\n'.join(pg.get_text() for pg in fitz.open(path))
    except Exception:
        return None


def test_supported_numbers_pass():
    ctx = {1: 'Наименьшее значение 1,64% открытой пористости при I=280-300A, U=35В, L=130мм. '
              'Для вольфрама от ≈4,9% до ≈8,7%.'}
    ans = ('Минимальная пористость составила 1,64 % [1]. Режим: 280–300 А, 35 В, 130 мм [1]. '
           'У вольфрама 4,9–8,7 % [1].')
    rep = av.verify_answer_numbers(ans, 'какая пористость', ctx)
    assert rep['issues'] == [], rep


def test_unsupported_number_flagged():
    ctx = {1: 'Пористость составила 1,64%.'}
    rep = av.verify_answer_numbers('Пористость составила 12 % [1].', 'q', ctx)
    assert [i['status'] for i in rep['issues']] == ['unsupported'], rep


def test_misattributed_number_flagged():
    ctx = {1: 'Пористость 1,64%.', 2: 'Пористость 7,5%.'}
    rep = av.verify_answer_numbers('Пористость 7,5 % [1].', 'q', ctx)
    assert rep['issues'][0]['status'] == 'misattributed'
    assert rep['issues'][0]['found_in'] == [2]


def test_latex_and_list_markers_ignored():
    ctx = {1: 'Пористость 1,64%.'}
    ans = '1. **Корунд** — $1{,}64\\%$ [1]\n2. Формула $$P = 100 \\cdot 37$$'
    rep = av.verify_answer_numbers(ans, 'q', ctx)
    assert rep['issues'] == [], rep


def test_chemical_formulas_not_numbers():
    ctx = {1: 'Добавки CoAl2O4 и CuAl2O4.'}
    rep = av.verify_answer_numbers('Использовали CoAl2O4 и Al2O3 [1].', 'q', ctx)
    assert rep['issues'] == [], rep


def test_renumber_and_drop_invalid():
    ans, mapping = av.renumber_citations('А [4]. Б [5, 4]. В [9].', {4, 5})
    assert ans == 'А [1]. Б [1, 2]. В .', ans
    assert mapping == {4: 1, 5: 2}


def test_strip_unsupported():
    ctx = {1: 'Пористость 1,64%.'}
    ans = 'Верно: 1,64 % [1]. Выдумка: 99 % [1].'
    rep = av.verify_answer_numbers(ans, 'q', ctx)
    out = av.strip_unsupported(ans, rep)
    assert '99' not in out and '1,64' in out, out


def test_real_pdf():
    """Ответ на вопрос про пористость (из вашего теста) против текста реальной статьи."""
    pdf = None
    for root, _, files in os.walk(os.path.join('ai_assistant', 'raw_documents')):
        for f in files:
            if f.startswith('issledovanie-otkrytoy') and f.endswith('.pdf'):
                pdf = os.path.join(root, f)
    if not pdf:
        print('  (PDF не найден, тест пропущен)')
        return
    text = _pdf_text(pdf)
    if not text:
        print('  (нет pdftotext/pypdf/PyPDF2/fitz, тест пропущен)')
        return
    ans = ('Наименьшая пористость (~1,64%) при режиме №6 (ток 280-300 А, напряжение 35 В, '
           'дистанция 130 мм) [1]. Вольфрам: от 4,9 до 8,7 % [1]. Тантал: от 5,9 до 7,8 % [1]. '
           'Погрешность метода 0,4 % [1]. Пористость 25 % [1].')
    rep = av.verify_answer_numbers(ans, 'q', {1: text})
    bad = [i['number'] for i in rep['issues']]
    assert bad == ['25'], bad


if __name__ == '__main__':
    tests = [v for k, v in sorted(globals().items()) if k.startswith('test_')]
    for t in tests:
        t()
        print('OK ', t.__name__)
    print(f'Все тесты пройдены: {len(tests)}')
