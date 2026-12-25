import os
import re
import uuid
import threading
from tempfile import TemporaryDirectory
from datetime import date
from flask import Blueprint, request, jsonify, render_template, send_file, session
from werkzeug.utils import secure_filename

from ai_assistant.rag_pipeline import RAGPipeline
from ai_assistant import gigachat_client as gc
from ai_assistant import dialog
from ai_assistant import material_extract
from ai_assistant.answer_export import build_answer_docx

assistant_bp = Blueprint('assistant', __name__, url_prefix='/assistant')

_pipeline = None
_pipeline_lock = threading.Lock()

ALLOWED_EXTENSIONS = {'.pdf'}

# Ключ GigaChat: по умолчанию используется серверный (GIGACHAT_AUTHORIZATION_KEY в .env).
# Пользователь может ввести свой ключ: он хранится только в памяти сервера, привязан
# к сессии браузера, в базу и в логи не пишется.
_user_keys = {}          # id сессии -> ключ пользователя
_question_counts = {}    # id сессии -> (дата, число вопросов за этот день, оплаченных серверным ключом)
_state_lock = threading.Lock()

# Лимит вопросов на пользователя за счёт серверного ключа (0 = без лимита).
# После лимита сайт просит ввести свой ключ. Задаётся в .env: ASSISTANT_QUESTION_LIMIT=30
try:
    QUESTION_LIMIT = int(os.environ.get('ASSISTANT_QUESTION_LIMIT', '20') or 0)
except ValueError:
    QUESTION_LIMIT = 20


def _used_today(sid):
    """Сколько вопросов пользователь задал сегодня за счёт сервера. Счётчик сбрасывается каждый день."""
    day, n = _question_counts.get(sid, (None, 0))
    return n if day == date.today() else 0

def _over_limit(sid):
    return bool(QUESTION_LIMIT) and _used_today(sid) >= QUESTION_LIMIT


def _limit_reply():
    return {
        'answer': (f'На сегодня бесплатные вопросы закончились (лимит {QUESTION_LIMIT} в день). '
                   'Завтра лимит обновится. Если хотите продолжить сегодня, введите свой ключ GigaChat '
                   'в блоке «Ключ GigaChat» ниже: вопросы будут идти за счёт вашего ключа.'),
        'needs_key': True, 'sources': [], 'figures': []
    }


_KEY_PATTERN = re.compile(r'[A-Za-z0-9+/=_\-]{20,}')


def _sid():
    sid = session.get('assistant_sid')
    if not sid:
        sid = uuid.uuid4().hex
        session['assistant_sid'] = sid
    return sid


def _prepare_llm():
    """Начать запрос: сбросить контекст GigaChat и подставить ключ пользователя, если он есть.
    Возвращает True, если запрос пойдёт по ключу пользователя."""
    gc.reset_request_context()
    own = _user_keys.get(_sid())
    if own:
        gc.set_request_key(own)
    return bool(own)


def _llm_error(using_own):
    """Сообщение пользователю, если GigaChat отказал из-за ключа или токенов.
    Возвращает (текст, нужно_ввести_ключ) или None."""
    err = gc.get_last_error()
    if not err:
        return None
    kind = err.get('kind')
    if kind in ('model','forbidden','tls','other'):
        return ('Проверьте доступ к модели AI Studio, сеть и сертификат. Ошибка: '+str(err.get('status') or kind),False)
    if kind == 'quota':
        if using_own:
            return ('На вашем ключе GigaChat закончились токены. Введите другой ключ '
                    'в блоке «Ключ GigaChat» или пополните баланс.', True)
        return ('Токены сервера закончились. Введите свой ключ GigaChat в блоке '
                '«Ключ GigaChat» ниже, и запросы пойдут за его счёт.', True)
    if kind == 'auth':
        if using_own:
            return ('GigaChat не принял ваш ключ. Проверьте ключ в блоке «Ключ GigaChat».', True)
        return ('Ключ сервера не принят GigaChat. Введите свой ключ в блоке «Ключ GigaChat».', True)
    if kind == 'nokey':
        return ('Ключ GigaChat не задан. Введите свой ключ в блоке «Ключ GigaChat».', True)
    if kind == 'rate':
        return ('GigaChat получил слишком много запросов. Подождите минуту и повторите.', False)
    return None


def _answer_failed(result):
    text = (result.get('answer') or '')
    return text.startswith('GigaChat не вернул ответ') or text.startswith('Ошибка генерации ответа GigaChat')


def get_pipeline():
    """Ленивая инициализация — пайплайн создаётся один раз при первом запросе."""
    global _pipeline
    if _pipeline is not None:
        return _pipeline
    # Страница режимов делает несколько запросов одновременно; без блокировки
    # два потока создавали пайплайн параллельно, и ChromaDB падала.
    with _pipeline_lock:
        if _pipeline is None:
            project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
            chroma_path = os.path.join(project_root, "ai_assistant", "chroma_db")

            _pipeline = RAGPipeline(
                collection_name="thermal_spray_rag",
                persist_directory=chroma_path,
                extract_metadata_via_llm=True,
                gigachat_model="GigaChat-Pro"
            )
    return _pipeline


@assistant_bp.route('/', methods=['GET'])
def assistant_page():
    return render_template('assistant.html')


@assistant_bp.route('/documents', methods=['GET'])
def documents_page():
    return render_template('documents.html')


@assistant_bp.route('/documents/list', methods=['GET'])
def documents_list():
    """Список документов базы знаний с числом рисунков и режимов напыления."""
    db = get_pipeline().db
    cur = db.connection.cursor()
    cur.execute("""
        SELECT d.doc_id, d.filename, d.title, d.authors, d.language, d.pages,
               (SELECT COUNT(*) FROM figures f WHERE f.doc_id = d.doc_id) AS figures,
               (SELECT COUNT(*) FROM spray_regimes r WHERE r.doc_id = d.doc_id) AS regimes
        FROM documents d
        ORDER BY d.title
    """)
    items = [dict(row) for row in cur.fetchall()]
    return jsonify({'total': len(items), 'items': items})


@assistant_bp.route('/ask', methods=['POST'])
def ask():
    data = request.get_json(silent=True) or {}
    question = data.get('question', '').strip()

    if not question:
        return jsonify({'error': 'Вопрос не может быть пустым'}), 400

    sid = _sid()
    using_own = _prepare_llm()

    # лимит вопросов за счёт серверного ключа
    if not using_own and _over_limit(sid):
        return jsonify(_limit_reply())

    pipeline = get_pipeline()
    llm = pipeline.llm_client
    if not using_own and (llm is None or
                          isinstance(llm, gc.GigaChatClient) and not llm.authorization_key):
        return jsonify({'answer': 'Ключ GigaChat не задан. Введите свой ключ в настройках ассистента.',
                        'needs_key': True, 'sources': [], 'figures': [], 'offer_general': False})
    con = pipeline.db.connection
    settings = conversation_store.get_settings(con)
    conv_id = _int_or_none(data.get('conv_id'))
    history = []
    if conv_id is not None:
        try:
            history = conversation_store.history_turns(con, conv_id, settings['history_turns'])
        except conversation_store.ConversationError:
            conv_id = None
    elif data.get('history'):
        history = dialog.clean_history(data.get('history'), settings['history_turns'])
    # уточняющий вопрос («а на твёрдость?») превращается в самостоятельный по ходу беседы
    effective = dialog.standalone_question(pipeline.llm_client, history, question)
    result = pipeline.ask(effective, n_context_chunks=10)
    if effective != question:
        result['standalone_question'] = effective

    problem = _llm_error(using_own)
    if problem and _answer_failed(result):
        result['answer'], result['needs_key'] = problem
        result['sources'], result['figures'] = [], []

    result['offer_general'] = dialog.should_offer_general(result) and settings['general_enabled']
    if not result.get('needs_key'):
        result['conv_id'] = _save_exchange(con, conv_id, question, result.get('standalone_question'), result, 'articles')
    tokens = gc.get_tokens_used()
    result['tokens_used'] = tokens
    result['key_source'] = 'own' if using_own else 'server'
    if tokens and not using_own and not _answer_failed(result):
        with _state_lock:
            _question_counts[sid] = (date.today(), _used_today(sid) + 1)
    return jsonify(result)


@assistant_bp.route('/ask_general', methods=['POST'])
def ask_general():
    """Ответ GigaChat из общих знаний - только после согласия пользователя, когда в статьях ответа нет."""
    data = request.get_json(silent=True) or {}
    question = (data.get('question') or '').strip()
    if not question:
        return jsonify({'error': 'Вопрос не может быть пустым'}), 400

    con = get_pipeline().db.connection
    settings = conversation_store.get_settings(con)
    if not settings['general_enabled']:
        return jsonify({'error': 'Ответы GigaChat из общих знаний отключены в настройках ассистента'}), 403
    sid = _sid()
    using_own = _prepare_llm()
    if not using_own and _over_limit(sid):
        reply = _limit_reply()
        reply['general'] = True
        return jsonify(reply)

    conv_id = _int_or_none(data.get('conv_id'))
    history = data.get('history')
    if conv_id is not None:
        try:
            history = conversation_store.history_turns(con, conv_id, settings['history_turns'])
        except conversation_store.ConversationError:
            conv_id = None
    text = dialog.general_answer(get_pipeline().llm_client, question, history)
    problem = _llm_error(using_own)
    if not text:
        if problem:
            return jsonify({'answer': problem[0], 'needs_key': problem[1], 'general': True,
                            'sources': [], 'figures': []})
        return jsonify({'answer': 'GigaChat сейчас недоступен, попробуйте позже.', 'general': True,
                        'sources': [], 'figures': []})

    tokens = gc.get_tokens_used()
    if tokens and not using_own:
        with _state_lock:
            _question_counts[sid] = (date.today(), _used_today(sid) + 1)
    if conv_id is not None:
        try:
            conversation_store.add_message(con, conv_id, 'assistant', text, origin='gigachat')
        except conversation_store.ConversationError:
            pass
    return jsonify({'answer': text, 'general': True, 'question': question, 'sources': [], 'figures': [],
                    'conv_id': conv_id, 'tokens_used': tokens, 'key_source': 'own' if using_own else 'server'})


@assistant_bp.route('/export_answer', methods=['POST'])
def export_answer():
    """Сохранить ответ ассистента в Word (вопрос, ответ, рисунки, источники)."""
    data = request.get_json(silent=True) or {}
    answer = (data.get('answer') or '').strip()
    if not answer:
        return jsonify({'error': 'Нет ответа для сохранения'}), 400
    project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    images_dir = os.path.join(project_root, "ai_assistant", "chroma_db", "extracted_images")
    try:
        content = build_answer_docx(
            data.get('question') or '', answer,
            sources=data.get('sources') if isinstance(data.get('sources'), list) else [],
            figures=data.get('figures') if isinstance(data.get('figures'), list) else [],
            general=bool(data.get('general')), images_dir=images_dir)
    except Exception as e:
        return jsonify({'error': f'Не удалось сформировать документ: {e}'}), 500
    import io as _io
    return send_file(_io.BytesIO(content), as_attachment=True, download_name='Ответ_ассистента.docx',
                     mimetype='application/vnd.openxmlformats-officedocument.wordprocessingml.document')


@assistant_bp.route('/key', methods=['POST'])
def set_key():
    """Сохранить ключ пользователя (в памяти сервера, на время сессии)."""
    data = request.get_json(silent=True) or {}
    key = (data.get('key') or '').strip()
    if not gc.valid_key(key):
        return jsonify(error="Введите полный ключ AI Studio без Bearer и без маскирующих точек."),400
    gc.reset_request_context()
    model=gc.select_model(key)
    if not model:
        err=gc.get_last_error() or {}
        msg={'auth':'401. Проверьте, что ключ скопирован полностью и активен.',
             'forbidden':'403. AI Studio не разрешила доступ к списку моделей.',
             'model':'Ключ принят, но среди доступных моделей нет поддерживаемой модели чата.',
             'rate':'429. Повторите позже.', 'quota':'Проверьте баланс AI Studio.',
             'tls':'Не удалось проверить сертификат AI Studio.'}.get(err.get('kind'),'Нет ответа от AI Studio. Проверьте подключение.')
        return jsonify(error=msg),400

    sid = _sid()
    with _state_lock:
        _user_keys[sid] = key
    return jsonify({'ok': True, 'masked': 'AI Studio', 'model': model})


@assistant_bp.route('/key/clear', methods=['POST'])
def clear_key():
    with _state_lock:
        _user_keys.pop(_sid(), None)
    return jsonify({'ok': True})


@assistant_bp.route('/key/status', methods=['GET'])
def key_status():
    sid = _sid()
    own = _user_keys.get(sid)
    return jsonify({
        'own_key': bool(own),
        'masked': 'AI Studio' if own else '',
        'server_key': bool(os.environ.get('GIGACHAT_AUTHORIZATION_KEY')),
        'limit': QUESTION_LIMIT,
        'used': _used_today(sid),
    })


@assistant_bp.route('/stats', methods=['GET'])
def stats():
    pipeline = get_pipeline()
    return jsonify(pipeline.get_statistics())


@assistant_bp.route('/upload', methods=['POST'])
def upload():
    if 'file' not in request.files:
        return jsonify({'error': 'Файл не передан'}), 400

    files = request.files.getlist('file')
    if not files or files[0].filename == '':
        return jsonify({'error': 'Файл не выбран'}), 400

    project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    raw_dir = os.path.join(project_root, "ai_assistant", "raw_documents")
    os.makedirs(raw_dir, exist_ok=True)

    using_own = _prepare_llm()
    if not using_own and not os.environ.get('GIGACHAT_AUTHORIZATION_KEY'):
        return jsonify({'error': 'Ключ GigaChat не задан. Введите свой ключ в блоке «Ключ GigaChat».',
                        'needs_key': True}), 400

    pipeline = get_pipeline()
    results = []

    for file in files:
        filename = secure_filename(file.filename)
        ext = os.path.splitext(filename)[1].lower()

        if ext not in ALLOWED_EXTENSIONS:
            results.append({'filename': filename, 'status': 'error', 'message': 'Разрешены только PDF'})
            continue

        try:
            from ai_assistant import document_delete as _dd
            with TemporaryDirectory(prefix='.upload-', dir=raw_dir) as staging:
                save_path = os.path.join(staging, filename)
                file.save(save_path)
                digest = _dd.sha256_of(save_path)
                dup = _dd.find_duplicate(pipeline.db.connection, digest)
                if dup:
                    results.append({'filename': filename, 'status': 'duplicate', 'title': dup.get('title') or '',
                                    'message': 'Документ уже загружен' + (f' как «{dup["title"]}»' if dup.get('title') else '')})
                    continue

                target = os.path.join(raw_dir, filename)
                if os.path.exists(target):
                    stem, ext = os.path.splitext(filename)
                    target = os.path.join(raw_dir, f'{stem}-{digest[:12]}{ext}')
                    if os.path.exists(target):
                        target = os.path.join(raw_dir, f'{stem}-{uuid.uuid4().hex}{ext}')
                    staged_target = os.path.join(staging, os.path.basename(target))
                    os.rename(save_path, staged_target)
                    save_path = staged_target

                add_result = pipeline.add_document(save_path, force_reindex=True)
                if add_result.get('success'):
                    # Публикация атомарна: существующий файл нельзя перезаписать даже при одновременной загрузке.
                    try:
                        os.link(save_path, target)
                    except FileExistsError:
                        stem, ext = os.path.splitext(target)
                        os.link(save_path, f'{stem}-{uuid.uuid4().hex}{ext}')
                    results.append({'filename': filename, 'status': 'done',
                                    'chunks_indexed': add_result.get('chunks_indexed', 0)})
                else:
                    problem = _llm_error(using_own)
                    results.append({'filename': filename, 'status': 'error',
                                    'message': problem[0] if problem else add_result.get('error', 'Неизвестная ошибка')})
        except Exception as e:
            results.append({'filename': filename, 'status': 'error', 'message': str(e)})

    return jsonify({'results': results})


@assistant_bp.route('/image/<path:filename>')
def serve_image(filename):
    project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    images_dir = os.path.join(project_root, "ai_assistant", "chroma_db", "extracted_images")
    return send_file(os.path.join(images_dir, filename))

from ai_assistant.regime_regression import RegimeRegression
from ai_assistant.regime_optimizer import RegimeOptimizer
from ai_assistant.regime_review import build_review_list, is_other_method
from ai_assistant.regime_plot import render_png
from ai_assistant import regime_advisor
from ai_assistant import regime_store
from ai_assistant.regime_report import build_report
import io


def _mode():
    """Какие режимы брать в расчёт: all - все, verified - проверенные и свои, own - только свои."""
    mode = request.args.get('mode')
    if not mode:
        mode = (request.get_json(silent=True) or {}).get('mode')
    return mode if mode in regime_store.MODES else 'all'


def _build_regression(mode='all'):
    """Собрать регрессионные модели заново на актуальных данных из БД (без кеширования —
    расчёт лёгкий, LLM не вызывается, зато всегда учитывает свежедобавленные документы и правки)."""
    pipeline = get_pipeline()
    rr = RegimeRegression(regime_store.RegimeView(pipeline.db, mode))
    rr.fit_all(min_points=2)
    rr.fit_all_multivariate()
    rr.fit_all_quadratic_multivariate()
    return rr


@assistant_bp.route('/regimes', methods=['GET'])
def regimes_page():
    return render_template('regimes.html')


@assistant_bp.route('/regimes/models', methods=['GET'])
def regimes_models():
    rr = _build_regression(_mode())

    univariate = []
    for key, model in rr.models.items():
        univariate.append({
            'key': key,
            'equation': rr.format_equation(key),
            'r2': model['r2'],
            'n_points': model['n_points'],
            'x_range': model['x_range'],
            'is_exact_fit': model['is_exact_fit'],
        })

    multivariate = []
    for key, model in rr.multivariate_models.items():
        a, b, c = model['coeffs']
        multivariate.append({
            'key': key,
            'equation': f"y = {round(a,5)}*дистанция + {round(b,5)}*температура + {round(c,5)}",
            'r2': model['r2'],
            'n_points': model['n_points'],
            'distance_range': model['distance_range'],
            'temperature_range': model['temperature_range'],
            'is_exact_fit': model['is_exact_fit'],
        })

    quadratic_info = []
    for key, model in getattr(rr, 'quadratic_models', {}).items():
        a, b, c, e, f, g = model['coeffs']
        eq = (f"y = {round(a,6)}*d^2 + {round(b,6)}*t^2 + {round(c,6)}*d*t "
              f"+ {round(e,4)}*d + {round(f,4)}*t + {round(g,3)}")
        quadratic_info.append({
            'key': key,
            'equation': eq,
            'r2': model['r2'],
            'n_points': model['n_points'],
            'degrees_of_freedom': model['degrees_of_freedom'],
            'overfitting_risk': model['overfitting_risk'],
        })

    return jsonify({
        'univariate': univariate,
        'multivariate': multivariate,
        'quadratic_info': quadratic_info,
    })


@assistant_bp.route('/regimes/recommend', methods=['POST'])
def regimes_recommend():
    data = request.get_json(silent=True) or {}
    model_type = data.get('type')  # 'uni' | 'multi'
    key = data.get('key')
    max_result_raw = data.get('max_result')

    if not model_type or not key or max_result_raw is None or max_result_raw == '':
        return jsonify({'error': 'Не указаны модель, тип модели или ограничение'}), 400

    try:
        max_result = float(max_result_raw)
    except (TypeError, ValueError):
        return jsonify({'error': 'Ограничение должно быть числом'}), 400

    rr = _build_regression(_mode())
    optimizer = RegimeOptimizer(rr)

    if model_type == 'uni':
        if key not in rr.models:
            return jsonify({'error': 'Модель не найдена (возможно, база изменилась)'}), 404
        optimal = optimizer.find_optimal(key, minimize=True)
        constraint = optimizer.recommend_for_constraint(key, max_result)
        return jsonify({
            'model_type': 'uni',
            'equation': rr.format_equation(key),
            'optimal': optimal,
            'constraint': constraint,
        })

    elif model_type == 'multi':
        if key not in rr.multivariate_models:
            return jsonify({'error': 'Модель не найдена (возможно, база изменилась)'}), 404

        optimal = optimizer.find_optimal_multivariate(key, minimize=True)
        constraint = optimizer.recommend_for_constraint_multivariate(key, max_result)

        similar = None
        if constraint and constraint.get('feasible'):
            method = key.split(' | ')[0]
            material = key.split(' | ')[1].split(' -> ')[0]
            similar = optimizer.find_similar_real_regime(
                method, material, constraint['distance'], constraint['temperature']
            )

        model = rr.multivariate_models[key]
        a, b, c = model['coeffs']
        equation = f"y = {round(a,5)}*дистанция + {round(b,5)}*температура + {round(c,5)}"

        return jsonify({
            'model_type': 'multi',
            'equation': equation,
            'optimal': optimal,
            'constraint': constraint,
            'similar_real_regime': similar,
        })

    return jsonify({'error': 'Неизвестный тип модели'}), 400


@assistant_bp.route('/regimes/plot', methods=['GET'])
def regimes_plot():
    """График точек из статей и кривой одномерной модели с подписью источников."""
    key = request.args.get('key', '')
    rr = _build_regression(_mode())
    png = render_png(rr, key, rr.db.get_all_regimes())
    if png is None:
        return jsonify({'error': 'Для этой модели график построить нельзя'}), 404
    return send_file(io.BytesIO(png), mimetype='image/png')


@assistant_bp.route('/regimes/groups', methods=['GET'])
def regimes_groups():
    """Группы «метод | материал» и свойства, по которым можно подбирать режим."""
    rr = _build_regression(_mode())
    return jsonify({'groups': regime_advisor.list_groups(rr)})


@assistant_bp.route('/regimes/advise', methods=['POST'])
def regimes_advise():
    """Подбор режима под несколько требований сразу."""
    data = request.get_json(silent=True) or {}
    group = data.get('group')
    if not group:
        return jsonify({'error': 'Не выбрана группа «метод | материал»'}), 400
    rr = _build_regression(_mode())
    try:
        result = regime_advisor.advise(
            rr, group, data.get('requirements') or [],
            optimizer=RegimeOptimizer(rr), db=get_pipeline().db)
    except regime_advisor.AdvisorError as e:
        return jsonify({'error': str(e)}), 400
    return jsonify(result)


@assistant_bp.route('/regimes/export', methods=['POST'])
def regimes_export():
    """Выгрузка результата подбора в Word."""
    data = request.get_json(silent=True) or {}
    result = data.get('result')
    if not isinstance(result, dict) or not result.get('requirements') or 'group' not in result:
        return jsonify({'error': 'Нет результата подбора для выгрузки'}), 400
    try:
        content = build_report(result, data.get('variant'))
    except Exception as e:
        return jsonify({'error': f'Не удалось сформировать документ: {e}'}), 500
    return send_file(io.BytesIO(content), as_attachment=True, download_name='Подбор_режима.docx',
                     mimetype='application/vnd.openxmlformats-officedocument.wordprocessingml.document')


# ---------------- Режимы: таблица, карточка, исправление, проверка, свои эксперименты (этап 3) ----------------

from ai_assistant import model_sync, document_delete


def _store_error(e):
    return jsonify({'error': str(e)}), 400


def _sync():
    """Пересчитать модели после любого изменения режимов. Сбой пересчёта не отменяет само изменение."""
    try:
        sync = model_sync.recompute(get_pipeline().db)
        return {'models': sync, 'models_text': model_sync.summarize(sync)}
    except Exception as e:  # noqa: BLE001
        return {'models': None, 'models_text': f'Модели не пересчитаны: {e}'}


def _table_filters():
    a = request.args
    return dict(query=a.get('q', ''), source=a.get('source', ''), status=a.get('status', ''),
                method=a.get('method', ''), material=a.get('material', ''),
                substrate=a.get('substrate', ''), doc_id=a.get('doc_id', ''))


@assistant_bp.route('/regimes/data', methods=['GET'])
def regimes_data_page():
    return render_template('regime_data.html')


@assistant_bp.route('/regimes/filters', methods=['GET'])
def regimes_filters():
    return jsonify(regime_store.filter_options(get_pipeline().db))


@assistant_bp.route('/regimes/table', methods=['GET'])
def regimes_table():
    items = regime_store.list_regimes(get_pipeline().db, **_table_filters())
    return jsonify({'total': len(items), 'items': items})


@assistant_bp.route('/regimes/<int:regime_id>', methods=['GET'])
def regimes_card(regime_id):
    try:
        return jsonify({'item': regime_store.get_regime_card(get_pipeline().db, regime_id)})
    except regime_store.StoreError as e:
        return jsonify({'error': str(e)}), 404


@assistant_bp.route('/regimes/<int:regime_id>/link-source', methods=['POST'])
def regimes_link_source(regime_id):
    data = request.get_json(silent=True) or {}
    try:
        other_id = int(data['other_id'])
        regime_store.link_sources(get_pipeline().db, regime_id, other_id, data.get('same_experiment') is True)
    except (KeyError, TypeError, ValueError) as e:
        return jsonify({'error': str(e)}), 400
    return jsonify({'ok': True, **_sync()})


@assistant_bp.route('/regimes/<int:regime_id>/update', methods=['POST'])
def regimes_update(regime_id):
    try:
        item = regime_store.update_regime(get_pipeline().db, regime_id, request.get_json(silent=True) or {})
    except regime_store.StoreError as e:
        return _store_error(e)
    return jsonify(dict({'item': item}, **_sync()))


@assistant_bp.route('/regimes/<int:regime_id>/verify', methods=['POST'])
def regimes_verify(regime_id):
    data = request.get_json(silent=True) if request.data else {}
    if not isinstance(data, dict):
        return jsonify({'error': 'Ожидается объект JSON'}), 400
    if not isinstance(data.get('verified', True), bool):
        return jsonify({'error': 'Статус должен быть логическим значением'}), 400
    try:
        item = regime_store.set_verified(get_pipeline().db, regime_id, data.get('verified', True))
    except regime_store.StoreError as e:
        return _store_error(e)
    return jsonify(dict({'item': item}, **_sync()))


@assistant_bp.route('/regimes/<int:regime_id>/reject', methods=['POST'])
def regimes_reject(regime_id):
    data = request.get_json(silent=True) if request.data else {}
    if not isinstance(data, dict):
        return jsonify({'error': 'Ожидается объект JSON'}), 400
    if not isinstance(data.get('rejected', True), bool):
        return jsonify({'error': 'Статус должен быть логическим значением'}), 400
    try:
        item = regime_store.set_rejected(get_pipeline().db, regime_id, data.get('rejected', True))
    except regime_store.StoreError as e:
        return _store_error(e)
    return jsonify(dict({'item': item}, **_sync()))


@assistant_bp.route('/regimes/<int:regime_id>/delete', methods=['POST'])
def regimes_delete(regime_id):
    try:
        regime_store.delete_regime(get_pipeline().db, regime_id)
    except regime_store.StoreError as e:
        return _store_error(e)
    return jsonify(dict({'ok': True}, **_sync()))


@assistant_bp.route('/regimes/<int:regime_id>/resolve', methods=['POST'])
def regimes_resolve(regime_id):
    """Новый материал или метод: «Добавить как новый» (add) или «Связать с существующим» (link)."""
    data = request.get_json(silent=True) if request.data else {}
    if not isinstance(data, dict):
        return jsonify({'error': 'Ожидается объект JSON'}), 400
    try:
        res = regime_store.resolve_reference(get_pipeline().db, regime_id, data.get('field') or '',
                                             data.get('action') or '', data.get('target_id'))
    except regime_store.StoreError as e:
        return _store_error(e)
    return jsonify(dict(res, **_sync()))


@assistant_bp.route('/regimes/reference/<field>', methods=['GET'])
def regimes_reference(field):
    if field not in ('method', 'coating_material'):
        return jsonify({'error': 'Неизвестный справочник'}), 404
    return jsonify({'items': regime_store.reference_choices(get_pipeline().db, field)})


@assistant_bp.route('/regimes/review', methods=['GET'])
def regimes_review():
    """Вкладка «Проверить вручную»: записи, требующие проверки, с причинами (фильтр kind)."""
    db = get_pipeline().db
    kind = request.args.get('kind', '')
    items = regime_store.review_items(db, kind)
    allr = db.get_all_regimes()
    counts = {k: 0 for k in regime_store.REASON_KINDS}
    for it in regime_store.review_items(db):
        for k in it['kinds']:
            counts[k] += 1
    return jsonify({'total': len(allr), 'to_review': len(items), 'items': items, 'counts': counts,
                    'kinds': regime_store.REASON_KINDS,
                    'other_methods': sum(1 for r in allr if is_other_method(r))})


@assistant_bp.route('/regimes/review/count', methods=['GET'])
def regimes_review_count():
    return jsonify({'count': regime_store.review_count(get_pipeline().db)})


@assistant_bp.route('/regimes/sync', methods=['POST'])
def regimes_sync():
    return jsonify(_sync())


@assistant_bp.route('/regimes/own', methods=['POST'])
def regimes_add_own():
    try:
        item = regime_store.add_own_regime(get_pipeline().db, request.get_json(silent=True) or {}, strict=True)
    except regime_store.StoreError as e:
        return _store_error(e)
    return jsonify(dict({'item': item}, **_sync()))


_XLSX = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'


@assistant_bp.route('/regimes/template.xlsx', methods=['GET'])
def regimes_template():
    try:
        content = regime_store.build_template()
    except regime_store.StoreError as e:
        return _store_error(e)
    return send_file(io.BytesIO(content), as_attachment=True, download_name='Шаблон_экспериментов.xlsx',
                     mimetype=_XLSX)


@assistant_bp.route('/regimes/import', methods=['POST'])
def regimes_import():
    f = request.files.get('file')
    if not f or not f.filename.lower().endswith('.xlsx'):
        return jsonify({'error': 'Выберите файл Excel (.xlsx) по шаблону'}), 400
    try:
        result = regime_store.import_own_from_excel(get_pipeline().db, f.read(), source_name=f.filename)
    except regime_store.StoreError as e:
        return _store_error(e)
    return jsonify(dict(result, **(_sync() if result['added'] else {})))


@assistant_bp.route('/regimes/export.xlsx', methods=['GET'])
def regimes_export_xlsx():
    filters = _table_filters()
    items = regime_store.list_regimes(get_pipeline().db, **filters)
    text = '; '.join(f'{k} = {v}' for k, v in filters.items() if v) or 'без фильтров'
    try:
        content = regime_store.export_to_excel(items, text)
    except regime_store.StoreError as e:
        return _store_error(e)
    return send_file(io.BytesIO(content), as_attachment=True, download_name='Режимы.xlsx', mimetype=_XLSX)


# ---------------- Удаление документа, повторная загрузка (этап 3.5) ----------------

@assistant_bp.route('/documents/<doc_id>/delete-preview', methods=['GET'])
def document_delete_preview(doc_id):
    try:
        info = document_delete.preview(get_pipeline().db, doc_id, _doc_characteristics(doc_id))
    except document_delete.DeleteError as e:
        return jsonify({'error': str(e)}), 404
    info['text'] = document_delete.preview_text(info)
    return jsonify(info)


@assistant_bp.route('/documents/<doc_id>/delete', methods=['POST'])
def document_delete_run(doc_id):
    """Удалить документ. В теле можно передать characteristics: 'keep' (оставить сохранённые из статьи
    характеристики с пометкой «источник удалён», по умолчанию) или 'delete' (удалить вместе со статьёй)."""
    pipeline = get_pipeline()
    data = request.get_json(silent=True) or {}
    mode = data.get('characteristics') or 'keep'
    if mode not in ('keep', 'delete'):
        return jsonify({'error': 'Характеристики: оставить с пометкой или удалить'}), 400
    had_values = bool(_doc_characteristics(doc_id))
    try:
        report = document_delete.delete_document(
            pipeline.db, doc_id, indexers=[pipeline.indexer, pipeline.formula_indexer, pipeline.figure_indexer],
            lexical=getattr(pipeline, '_lexical', None))
    except document_delete.DeleteError as e:
        return jsonify({'error': str(e)}), 409
    if had_values:
        try:
            done = _catalog().detach_document(_get_session(), doc_id, mode)
            report['characteristics'] = done
            report['characteristics_text'] = (
                f"Характеристики ({done['base'] + done['values']}) удалены вместе со статьёй." if mode == 'delete'
                else f"Характеристики ({done['base'] + done['values']}) оставлены с пометкой «источник удалён».")
        except Exception as e:  # noqa: BLE001 - статья уже удалена, ошибку нужно показать, а не скрыть
            report['characteristics_text'] = f'Статья удалена, но характеристики не обработаны: {e}'
    return jsonify(report)


def _doc_characteristics(doc_id):
    """Значения материалов, сохранённые из статьи (пусто, если раздел «Материалы» недоступен)."""
    try:
        return _catalog().characteristics_summary(_get_session(), doc_id)
    except Exception:  # noqa: BLE001
        return []


@assistant_bp.route('/documents/<doc_id>/page/<int:page>.png', methods=['GET'])
def document_page_image(doc_id, page):
    """Страница статьи картинкой (для карточки режима: сверить значение с источником)."""
    try:
        import fitz
    except ImportError:
        return jsonify({'error': 'Для показа страниц нужен пакет PyMuPDF'}), 404
    con = get_pipeline().db.connection
    row = con.execute('SELECT processed_original_path FROM documents WHERE doc_id = ?', (doc_id,)).fetchone()
    if not row or not row[0]:
        return jsonify({'error': 'Файл статьи не найден'}), 404
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    path = os.path.join(root, str(row[0]).replace('\\', '/'))
    if not os.path.isfile(path):
        return jsonify({'error': 'Файл статьи не найден'}), 404
    try:
        with fitz.open(path) as pdf:
            if not (1 <= page <= len(pdf)):
                return jsonify({'error': 'В статье нет такой страницы'}), 404
            png = pdf[page - 1].get_pixmap(dpi=110).tobytes('png')
    except Exception as e:  # noqa: BLE001
        return jsonify({'error': f'Не удалось открыть страницу: {e}'}), 500
    return send_file(io.BytesIO(png), mimetype='image/png')


# ---------------- Материалы: сохранение данных из ответа, источник, «проверено» ----------------

class _NoDatabase(Exception):
    pass


def _get_session():
    """Сессия активной базы проекта (как в разделе «Материалы»)."""
    from ..utils.database import get_db_session
    try:
        return get_db_session()
    except RuntimeError:
        raise _NoDatabase()


def _no_db_reply():
    return jsonify({'error': 'Не выбрана база данных. Выберите её в «Настройках» и повторите.'}), 409


def _provenance():
    from ..services import material_provenance
    return material_provenance


def _catalog():
    from ..services import material_catalog
    return material_catalog


def _source_entry(source_num, sources):
    for s in sources or []:
        if source_num is not None and s.get('source_num') == source_num:
            return s
    if sources and len(sources) == 1:
        return sources[0]
    return None


def _source_label(source_num, sources, general, page=''):
    if general:
        return _provenance().GIGACHAT_SOURCE
    s = _source_entry(source_num, sources)
    if s is not None:
        label = 'Статья: ' + str(s.get('citation') or s.get('filename') or '')[:200]
        return label + (f', стр. {page}' if page else '')
    return 'Ответ ассистента по статьям'


@assistant_bp.route('/materials/extract', methods=['POST'])
def materials_extract():
    """Выделить из ответа ассистента числовые свойства материала для записи в справочник."""
    data = request.get_json(silent=True) or {}
    answer = (data.get('answer') or '').strip()
    if not answer:
        return jsonify({'error': 'Нет ответа для сохранения'}), 400
    sources = data.get('sources') if isinstance(data.get('sources'), list) else []
    general = bool(data.get('general'))

    sid = _sid()
    using_own = _prepare_llm()
    if not using_own and _over_limit(sid):
        return jsonify(_limit_reply())

    result = material_extract.extract_material_values(
        get_pipeline().llm_client, data.get('question') or '', answer)
    problem = _llm_error(using_own)
    if problem and not result['rows']:
        return jsonify({'error': problem[0], 'needs_key': problem[1]})
    tokens = gc.get_tokens_used()
    if tokens and not using_own:
        with _state_lock:
            _question_counts[sid] = (date.today(), _used_today(sid) + 1)

    try:
        session = _get_session()
    except _NoDatabase:
        return _no_db_reply()
    prov = _provenance()
    from ..models.material import Material
    from sqlalchemy import select
    mats = [m for m in session.scalars(select(Material).order_by(Material.name))]
    plain = [{'material_id': m.material_id, 'name': m.name, 'is_alloy': bool(m.is_alloy)} for m in mats]
    matched = material_extract.match_material(result['material'], plain)
    matched_mat = next((m for m in mats if m.material_id == matched), None)

    rows = []
    for r in result['rows']:
        cur = getattr(matched_mat, r['field'], None) if matched_mat is not None else None
        entry = None if general else _source_entry(r.get('source_num'), sources)
        suspicious = ''
        if isinstance(cur, (int, float)) and cur:
            ratio = r['value'] / cur
            if ratio > 2 or ratio < 0.5:
                suspicious = (f'в базе {cur:g}: значение отличается в {max(ratio, 1 / ratio):.1f} раза, '
                              'проверьте, что это то же свойство того же материала')
        rows.append({**r, 'current': cur, 'suspicious': suspicious,
                     'source': _source_label(r.get('source_num'), sources, general, r.get('page') or ''),
                     'doc_id': (entry or {}).get('doc_id') or ''})
    conflicts = []
    if matched_mat is not None and rows:
        try:
            conflicts = _catalog().plan_conflicts(session, matched, rows)
        except _catalog().CatalogError:
            conflicts = []
    return jsonify({
        'material_guess': result['material'], 'matched_id': matched, 'rows': rows, 'conflicts': conflicts,
        'skipped': result['skipped'], 'error': result.get('error'),
        'materials': [{'material_id': m['material_id'], 'name': m['name'] + (' (сплав)' if m['is_alloy'] else '')}
                      for m in plain],
        'types': list(prov.ELEMENT_TYPES),
        'required': [prov.PROPERTY_FIELDS[f][0] for f in prov.REQUIRED_FIELDS],
        'general': general,
    })


@assistant_bp.route('/materials/save', methods=['POST'])
def materials_save():
    """Записать выбранные значения в справочник материалов (с источником, не проверенными)."""
    data = request.get_json(silent=True) or {}
    rows = data.get('rows') if isinstance(data.get('rows'), list) else []
    if not rows:
        return jsonify({'error': 'Не выбрано ни одного значения'}), 400
    prov = _provenance()
    default_source = prov.GIGACHAT_SOURCE if data.get('general') else 'Ответ ассистента по статьям'
    try:
        session = _get_session()
    except _NoDatabase:
        return _no_db_reply()
    cat = _catalog()
    try:
        created = False
        if data.get('material_id'):
            from ..models.material import Material
            material = session.get(Material, int(data['material_id']))
            if material is None:
                return jsonify({'error': 'Материал не найден'}), 404
            detail = cat.save_rows(session, material.material_id, rows, default_source)
        else:
            new = data.get('new') or {}
            material = cat.create_with_rows(session, new.get('name'), new.get('type'), rows, default_source)
            detail = {'saved': len(rows)}
            created = True
        session.commit()
    except cat.ConflictNeeded as e:
        session.rollback()
        return jsonify({'needs_decision': True, 'error': str(e), 'conflicts': e.conflicts}), 409
    except (cat.CatalogError, prov.ProvenanceError) as e:
        session.rollback()
        return jsonify({'error': str(e)}), 400
    except Exception as e:
        session.rollback()
        return jsonify({'error': f'Не удалось сохранить: {e}'}), 500
    return jsonify({'material': material.name, 'saved': detail['saved'], 'created': created, 'detail': detail})


@assistant_bp.route('/materials/provenance', methods=['GET'])
def materials_provenance():
    try:
        session = _get_session()
    except _NoDatabase:
        return _no_db_reply()
    return jsonify({'items': _provenance().provenance_list(session)})


@assistant_bp.route('/materials/<int:material_id>/verify', methods=['POST'])
def materials_verify(material_id):
    data = request.get_json(silent=True) or {}
    prov = _provenance()
    try:
        session = _get_session()
    except _NoDatabase:
        return _no_db_reply()
    try:
        prov.set_verified(session, material_id, bool(data.get('verified', True)), data.get('field'),
                          str(data.get('by') or ''))
        session.commit()
    except prov.ProvenanceError as e:
        session.rollback()
        return jsonify({'error': str(e)}), 400
    return jsonify({'ok': True})


@assistant_bp.route('/materials/check', methods=['GET'])
def materials_check():
    """Предупреждения перед расчётом по выбранным материалам (?ids=1,2)."""
    ids = [int(x) for x in request.args.get('ids', '').split(',') if x.strip().isdigit()]
    try:
        session = _get_session()
    except _NoDatabase:
        return _no_db_reply()
    return jsonify({'warnings': _provenance().check_materials(session, ids)})


# ---------------- Подбор режима по моделям (этап 1): новый механизм, история подборов ----------------

from ai_assistant import regime_selector, regime_plot_selection, selection_store, model_builder
from ai_assistant.regime_report import build_selection_report


def _sel_regimes():
    return regime_store.filter_regimes(get_pipeline().db.get_all_regimes(), _mode())


def _sel_titles(regimes):
    titles = {}
    db = get_pipeline().db
    for d in {r.get('doc_id') for r in regimes if r.get('doc_id')}:
        try:
            titles[d] = (db.get_document(d) or {}).get('title') or d
        except Exception:
            titles[d] = d
    return titles


def _sel_sources(result, regimes):
    """Статьи, из которых взяты точки моделей результата (без повторов, со страницами)."""
    titles = _sel_titles(regimes)
    by_id = {r.get('regime_id'): r for r in regimes}
    seen, out = set(), []
    for m in result.get('models', []):
        for rid in m.get('regime_ids', []):
            r = by_id.get(rid)
            if not r:
                continue
            s = regime_plot_selection._source(r, titles)
            k = (s['doc_id'], s['page'], s['own'])
            if k not in seen:
                seen.add(k)
                out.append(s)
    return out


def _sel_payload(sel_id, result, regimes, variant, extra=None):
    out = {'id': sel_id, 'result': {k: v for k, v in result.items() if not k.startswith('_')},
           'final': regime_selector.final_table(result, variant), 'sources': result.get('_sources', [])}
    if '_sources' not in result and not (extra or {}).get('stale'):
        out['sources'] = _sel_sources(result, regimes)
    out.update(extra or {})
    return out


@assistant_bp.route('/regimes/select/groups', methods=['GET'])
def select_groups():
    regimes = _sel_regimes()
    models = model_builder.build_models(regimes)
    return jsonify({'groups': regime_selector.list_groups(models['models']), 'summary': models.get('summary'),
                    'points': len(regimes), 'data_mode': _mode()})


@assistant_bp.route('/regimes/select/advise', methods=['POST'])
def select_advise():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({'error': 'Ожидается объект с условиями подбора'}), 400
    method, material = data.get('method'), data.get('material')
    if not isinstance(method, str) or not isinstance(material, str) or not method or not material:
        return jsonify({'error': 'Выберите метод напыления и материал покрытия'}), 400
    regimes = _sel_regimes()
    allow_risky = data.get('allow_risky', False)
    if not isinstance(allow_risky, bool):
        return jsonify({'error': 'Разрешение высокого риска должно быть логическим значением'}), 400
    try:
        result = regime_selector.advise(regimes, method, material, data.get('requirements') or [],
                                        allow_risky=allow_risky, db=get_pipeline().db,
                                        substrate=data.get('substrate') or None)
    except regime_advisor.AdvisorError as e:
        return jsonify({'error': str(e)}), 400
    _snapshot_selection(result, regimes)
    sel_id = selection_store.save(get_pipeline().db.connection, result, result['requirements'], regimes,
                                  data_mode=_mode(), allow_risky=allow_risky, substrate=data.get('substrate') or None)
    saved = selection_store.get(get_pipeline().db.connection, sel_id)
    return jsonify(_sel_payload(sel_id, result, regimes, saved['variant'], {'data_mode': saved['data_mode']}))


@assistant_bp.route('/regimes/select/history', methods=['GET'])
def select_history():
    return jsonify({'items': selection_store.list_selections(get_pipeline().db.connection)})


@assistant_bp.route('/regimes/select/<int:sel_id>', methods=['GET'])
def select_open(sel_id):
    con = get_pipeline().db.connection
    try:
        saved = selection_store.get(con, sel_id)
        regimes = regime_store.filter_regimes(get_pipeline().db.get_all_regimes(), saved['data_mode'])
        sel = selection_store.get(con, sel_id, regimes)
    except selection_store.SelectionError as e:
        return jsonify({'error': str(e)}), 404
    extra = {k: sel[k] for k in ('created_at', 'stale', 'allow_risky', 'substrate', 'data_mode')}
    extra['stale_message'] = sel.get('stale_message')
    extra['advisor_dialog'] = selection_store.get_dialog(con, sel_id)
    return jsonify(_sel_payload(sel_id, sel['result'], regimes, sel['variant'], extra))


@assistant_bp.route('/regimes/select/<int:sel_id>/variant', methods=['POST'])
def select_variant(sel_id):
    con = get_pipeline().db.connection
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({'error': 'Ожидается объект JSON'}), 400
    n = data.get('variant')
    try:
        sel = selection_store.get(con, sel_id)
        if type(n) is not int or not any(v['number'] == n for v in sel['result']['variants']):
            return jsonify({'error': 'Нет такого варианта'}), 400
        selection_store.set_variant(con, sel_id, n)
    except selection_store.SelectionError as e:
        return jsonify({'error': str(e)}), 404
    return jsonify({'final': regime_selector.final_table(sel['result'], n)})


@assistant_bp.route('/regimes/select/<int:sel_id>/recalc', methods=['POST'])
def select_recalc(sel_id):
    con = get_pipeline().db.connection
    try:
        sel = selection_store.get(con, sel_id)
        regimes = regime_store.filter_regimes(get_pipeline().db.get_all_regimes(), sel['data_mode'])
        result = regime_selector.advise(regimes, sel['method'], sel['material'], sel['requirements'],
                                        allow_risky=sel['allow_risky'], db=get_pipeline().db,
                                        substrate=sel.get('substrate'))
        _snapshot_selection(result, regimes)
        selection_store.replace_result(con, sel_id, result, regimes)
        saved = selection_store.get(con, sel_id)
    except selection_store.SelectionError as e:
        return jsonify({'error': str(e)}), 404
    except regime_advisor.AdvisorError as e:
        return jsonify({'error': str(e)}), 400
    return jsonify(_sel_payload(sel_id, result, regimes, saved['variant'], {'stale': False, 'created_at': saved['created_at'], 'data_mode': sel['data_mode'],
                                                               'advisor_dialog': selection_store.get_dialog(con, sel_id)}))


@assistant_bp.route('/regimes/select/<int:sel_id>/delete', methods=['POST'])
def select_delete(sel_id):
    selection_store.delete(get_pipeline().db.connection, sel_id)
    return jsonify({'ok': True})


@assistant_bp.route('/regimes/select/<int:sel_id>/plot.png', methods=['GET'])
def select_plot(sel_id):
    con = get_pipeline().db.connection
    try:
        sel = selection_store.get(con, sel_id)
    except selection_store.SelectionError as e:
        return jsonify({'error': str(e)}), 404
    regimes = regime_store.filter_regimes(get_pipeline().db.get_all_regimes(), sel['data_mode'])
    if selection_store.get(con, sel_id, regimes)['stale']:
        return jsonify({'error': 'После изменения данных пересчитайте подбор, чтобы построить график'}), 409
    field = request.args.get('field') or (sel['result']['models'][0]['field'] if sel['result']['models'] else '')
    variant = sel['variant']
    if 'variant' in request.args:
        variant = request.args.get('variant', type=int)
        if not any(v['number'] == variant for v in sel['result']['variants']):
            return jsonify({'error': 'Нет такого варианта'}), 400
    png, _ = regime_plot_selection.render(sel['result'], regimes, field, variant, _sel_titles(regimes))
    if png is None:
        return jsonify({'error': 'График построить нельзя'}), 404
    return send_file(io.BytesIO(png), mimetype='image/png')


def _snapshot_selection(result, regimes):
    result['_sources'] = _sel_sources(result, regimes)
    result['_regime_cards'] = {str(variant['number']): _selection_regime_card(result, variant['number'])
                               for variant in result['variants']}


def _selection_regime_card(result, variant):
    selected = regime_selector.final_table(result, variant)['variant']
    if '_regime_cards' in result:
        return result['_regime_cards'].get(str(selected))
    for item in result.get('variants', []):
        if item['number'] == selected:
            nearest = item.get('similar_real_regime') or {}
            if nearest.get('regime_id'):
                try:
                    return regime_store.get_regime_card(get_pipeline().db, nearest['regime_id'])
                except regime_store.StoreError:
                    return None
    return None


@assistant_bp.route('/regimes/select/<int:sel_id>/export.docx', methods=['GET'])
def select_export(sel_id):
    con = get_pipeline().db.connection
    try:
        sel = selection_store.get(con, sel_id)
    except selection_store.SelectionError as e:
        return jsonify({'error': str(e)}), 404
    regimes = regime_store.filter_regimes(get_pipeline().db.get_all_regimes(), sel['data_mode'])
    variant = sel['variant']
    if 'variant' in request.args:
        variant = request.args.get('variant', type=int)
        if not any(v['number'] == variant for v in sel['result']['variants']):
            return jsonify({'error': 'Нет такого варианта'}), 400
    stale = selection_store.get(con, sel_id, regimes)['stale']
    png = None
    if sel['result']['models'] and not stale:
        try:
            png, _ = regime_plot_selection.render(sel['result'], regimes, sel['result']['models'][0]['field'],
                                                  variant, _sel_titles(regimes))
        except Exception:
            png = None
    try:
        content = build_selection_report(
            sel['result'], variant, png, sel['result'].get('_sources', [] if stale else _sel_sources(sel['result'], regimes)),
            sel['created_at'], data_mode=sel['data_mode'], points=None if stale else len(regimes),
            regime_card=(_selection_regime_card(sel['result'], variant)
                         if not stale or '_regime_cards' in sel['result'] else None), stale=stale,
        )
    except Exception as e:
        return jsonify({'error': f'Не удалось сформировать документ: {e}'}), 500
    return send_file(io.BytesIO(content), as_attachment=True, download_name='Подбор_режима.docx',
                     mimetype='application/vnd.openxmlformats-officedocument.wordprocessingml.document')


# ---------------- Беседы, настройки ассистента, экспорт беседы и таблиц (этап 2) ----------------

from ai_assistant import conversation_store, task_parser, advisor
from ai_assistant.answer_export import build_conversation_docx, build_tables_xlsx, extract_tables


def _con():
    return get_pipeline().db.connection


def _images_dir():
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return os.path.join(root, 'ai_assistant', 'chroma_db', 'extracted_images')


def _int_or_none(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _save_exchange(con, conv_id, question, standalone, result, origin):
    """Записать вопрос и ответ в беседу (если беседы нет, создать). Возвращает id беседы."""
    try:
        if conv_id is None or not conversation_store._exists(con, conv_id):
            conv_id = conversation_store.create_conversation(con)
        conversation_store.add_message(con, conv_id, 'user', question, standalone_question=standalone)
        conversation_store.add_message(con, conv_id, 'assistant', result.get('answer') or '',
                                       sources=result.get('sources'), figures=result.get('figures'), origin=origin)
    except Exception:
        return conv_id
    return conv_id


@assistant_bp.route('/settings', methods=['GET', 'POST'])
def assistant_settings():
    con = _con()
    if request.method == 'POST':
        try:
            return jsonify(conversation_store.save_settings(con, request.get_json(silent=True) or {}))
        except conversation_store.ConversationError as e:
            return jsonify({'error': str(e)}), 400
    return jsonify(conversation_store.get_settings(con))


@assistant_bp.route('/conversations', methods=['GET'])
def conversations_list():
    return jsonify({'items': conversation_store.list_conversations(_con())})


@assistant_bp.route('/conversations/<int:conv_id>', methods=['GET'])
def conversations_open(conv_id):
    try:
        return jsonify(conversation_store.get_conversation(_con(), conv_id))
    except conversation_store.ConversationError as e:
        return jsonify({'error': str(e)}), 404


@assistant_bp.route('/conversations/<int:conv_id>/rename', methods=['POST'])
def conversations_rename(conv_id):
    try:
        conversation_store.rename(_con(), conv_id, (request.get_json(silent=True) or {}).get('title'))
    except conversation_store.ConversationError as e:
        return jsonify({'error': str(e)}), 400
    return jsonify({'ok': True})


@assistant_bp.route('/conversations/<int:conv_id>/delete', methods=['POST'])
def conversations_delete(conv_id):
    conversation_store.delete(_con(), conv_id)
    return jsonify({'ok': True})


@assistant_bp.route('/conversations/<int:conv_id>/export.docx', methods=['GET'])
def conversations_export(conv_id):
    try:
        conv = conversation_store.get_conversation(_con(), conv_id)
    except conversation_store.ConversationError as e:
        return jsonify({'error': str(e)}), 404
    try:
        content = build_conversation_docx(conv['title'], conv['messages'], images_dir=_images_dir())
    except Exception as e:
        return jsonify({'error': f'Не удалось сформировать документ: {e}'}), 500
    return send_file(io.BytesIO(content), as_attachment=True, download_name='Беседа_с_ассистентом.docx',
                     mimetype='application/vnd.openxmlformats-officedocument.wordprocessingml.document')


@assistant_bp.route('/export_tables', methods=['POST'])
def export_tables():
    """Таблицы из ответа ассистента в Excel."""
    text = (request.get_json(silent=True) or {}).get('answer') or ''
    if not extract_tables(text):
        return jsonify({'error': 'В ответе нет таблиц'}), 400
    try:
        content = build_tables_xlsx(text)
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    return send_file(io.BytesIO(content), as_attachment=True, download_name='Таблицы_из_ответа.xlsx',
                     mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')


# ---------------- Задание подбора словами и советник по результату ----------------

@assistant_bp.route('/regimes/task/parse', methods=['POST'])
def task_parse():
    """Разобрать задание, написанное словами. Подбор запускается отдельно, после подтверждения таблицы."""
    text = ((request.get_json(silent=True) or {}).get('text') or '').strip()
    if not text:
        return jsonify({'error': 'Опишите задачу словами'}), 400
    using_own = _prepare_llm()
    llm = get_pipeline().llm_client
    if not using_own and _over_limit(_sid()):
        llm = None          # лимит исчерпан: разберём простыми правилами, без GigaChat
    groups = regime_selector.list_groups(model_builder.build_models(_sel_regimes())['models'])
    try:
        parsed = task_parser.parse_task(llm, _con(), text, groups)
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    return jsonify(parsed)


@assistant_bp.route('/regimes/select/<int:sel_id>/ask', methods=['POST'])
def select_ask(sel_id):
    """Вопрос советнику по результату подбора. Диалог хранится вместе с подбором."""
    data = request.get_json(silent=True) or {}
    question = (data.get('question') or '').strip()
    if not question:
        return jsonify({'error': 'Вопрос не может быть пустым'}), 400
    con = _con()
    try:
        sel = selection_store.get(con, sel_id)
    except selection_store.SelectionError as e:
        return jsonify({'error': str(e)}), 404
    sid = _sid()
    using_own = _prepare_llm()
    llm = get_pipeline().llm_client
    if not using_own and _over_limit(sid):
        return jsonify(_limit_reply())
    variant = _int_or_none(data.get('variant')) or sel['variant']
    final = regime_selector.final_table(sel['result'], variant)
    dialog_so_far = selection_store.get_dialog(con, sel_id)
    out = advisor.ask(llm, sel['result'], final, question, variant, history=dialog_so_far)
    problem = _llm_error(using_own)
    if problem and not out['from_llm'] and not out.get('whatif'):
        out['answer'], out['needs_key'] = problem
    selection_store.append_dialog(con, sel_id, question, out['answer'], out.get('whatif'))
    tokens = gc.get_tokens_used()
    if tokens and not using_own and out['from_llm']:
        with _state_lock:
            _question_counts[sid] = (date.today(), _used_today(sid) + 1)
    return jsonify(out)
