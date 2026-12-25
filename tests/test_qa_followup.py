import io
from pathlib import Path
from types import SimpleNamespace

import pytest
from flask import Flask

from ai_assistant import document_delete
from ai_assistant.database_manager import DatabaseManager
from tests import test_material_routes, test_selection_flow


def test_history_uses_saved_verified_filter():
    case = test_selection_flow.Routes()
    case.setUp()
    for row in case.rows[:-1]:
        row['verified'] = True
    selection = case.post(mode='verified').get_json()
    assert 'id' in selection, selection
    url = f"/assistant/regimes/select/{selection['id']}"
    assert case.client.get(url).get_json()['stale'] is False
    case.rows[-1]['porosity_percent'] += 1
    assert case.client.get(url).get_json()['stale'] is False
    case.rows[0]['porosity_percent'] += 1
    assert case.client.get(url).get_json()['stale'] is True


@pytest.mark.parametrize('bad_value', ['NaN', 'Infinity', '-Infinity', '1e9999'])
def test_nonfinite_limits_do_not_create_selections(bad_value):
    case = test_selection_flow.Routes()
    case.setUp()
    response = case.post(requirements=[{'field': 'porosity_percent', 'op': '<=', 'value': bad_value}])
    assert response.status_code == 400
    assert 'конечным числом' in response.get_json()['error']
    assert case.client.get('/assistant/regimes/select/history').get_json()['items'] == []


def test_upload_preserves_existing_file_across_failure_and_collision(tmp_path):
    db = DatabaseManager(str(tmp_path / 'documents.db'))
    ctl = test_material_routes._load_controller()
    ctl.__file__ = str(tmp_path / 'app/controllers/assistant_controller.py')
    ctl._prepare_llm = lambda: True
    ctl._llm_error = lambda _: None

    def add_document(filename, force_reindex):
        file = Path(filename)
        if file.read_bytes() == b'broken':
            return {'success': False, 'error': 'Повреждённый PDF'}
        digest = document_delete.sha256_of(file)
        db.add_document(digest[:16], file.name)
        document_delete.remember_hash(db.connection, digest[:16], digest)
        return {'success': True}

    ctl.get_pipeline = lambda: SimpleNamespace(db=db, add_document=add_document)
    app = Flask(__name__)
    app.register_blueprint(ctl.assistant_bp)
    client = app.test_client()
    raw = tmp_path / 'ai_assistant/raw_documents'

    def upload(contents, filename):
        response = client.post('/assistant/upload', data={'file': (io.BytesIO(contents), filename)},
                               content_type='multipart/form-data')
        return response.get_json()['results'][0]

    assert upload(b'first', 'article.pdf')['status'] == 'done'
    assert upload(b'broken', 'article.pdf')['status'] == 'error'
    assert (raw / 'article.pdf').read_bytes() == b'first'
    assert upload(b'different', 'article.pdf')['status'] == 'done'
    assert upload(b'first', 'copy.pdf')['status'] == 'duplicate'
    assert {file.read_bytes() for file in raw.iterdir()} == {b'first', b'different'}
    for (name,) in db.connection.execute('SELECT filename FROM documents'):
        assert (raw / name).is_file()
