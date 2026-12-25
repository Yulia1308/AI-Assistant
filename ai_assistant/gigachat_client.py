import requests
import logging
import threading

logger = logging.getLogger(__name__)

# Контекст запроса (свой для каждого потока Flask): ключ пользователя, последняя
# ошибка и число потраченных токенов. Так серверный ключ используется по умолчанию,
# а ключ пользователя подставляется только на время его запроса.
_ctx = threading.local()


def set_request_key(key):
    """Использовать этот ключ (ключ пользователя) для запросов текущего потока."""
    _ctx.selected = None
    _ctx.key = (key or '').strip() or None


def reset_request_context():
    """Очистить ключ, ошибку и счётчик токенов текущего потока (вызывать в начале запроса)."""
    _ctx.selected = None
    _ctx.key = None
    _ctx.error = None
    _ctx.tokens = 0


def get_last_error():
    """Последняя ошибка GigaChat в этом потоке: {'kind': ..., 'status': ...} или None.
    kind: 'quota' (токены закончились), 'auth' (ключ не принят), 'nokey' (ключа нет),
    'rate' (слишком много запросов), 'other'."""
    return getattr(_ctx, 'error', None)


def get_tokens_used():
    """Сколько токенов GigaChat потрачено запросами текущего потока."""
    return getattr(_ctx, 'tokens', 0)


def _set_error(kind, status=None):
    _ctx.error = {'kind': kind, 'status': status}


import os
API = "https://api.aistudio.giga.chat/v1"
MODELS = ("GigaChat-4-37B-A4B", "GigaChat-4-708B-A41B", "GigaChat-3.5-Omni-435B-A28B")

def valid_key(key):
    return bool(key and key.startswith('aisk_') and key.isascii() and key.isprintable() and ' ' not in key and '*' not in key and '...' not in key)

def request_api(key, payload=None):
    _ctx.error = None
    if not valid_key(key):
        _set_error('auth' if key else 'nokey')
        return
    opts = dict(headers={'Authorization':'Bearer '+key,'Accept':'application/json'},
                timeout=(10,90), verify=True, allow_redirects=False)
    try:
        if payload is None:
            r = requests.get(API+'/models', **opts)
        else:
            r = requests.post(API+'/chat/completions', json=payload, **opts)
        if r.status_code != 200:
            _set_error({401:'auth',402:'quota',403:'forbidden',429:'rate'}.get(r.status_code,'other'),r.status_code)
            return
        data = r.json()
        if isinstance(data,dict):
            return data
        _set_error('other')
    except requests.exceptions.SSLError:
        _set_error('tls')
    except (requests.RequestException,ValueError):
        _set_error('other')

def select_model(key):
    data=request_api(key)
    if data is None: return
    ids={m['id'] for m in data.get('data') or [] if isinstance(m,dict) and isinstance(m.get('id'),str)}
    for name in (os.getenv('AISTUDIO_MODEL'),)+MODELS:
        if name in ids: return name
    _set_error('model')

class GigaChatClient:
    def __init__(self,authorization_key,model='GigaChat',scope=None):
        self.authorization_key=(authorization_key or '').strip()
        self.scope=scope
        self.default_model=os.getenv('AISTUDIO_MODEL') or MODELS[0]

    def _active_key(self):
        return getattr(_ctx,'key',None) or self.authorization_key

    @property
    def model(self):
        return getattr(_ctx,'selected',None) or self.default_model

    def get_token(self):
        _ctx.selected=select_model(self._active_key())
        return bool(_ctx.selected)

    def is_token_valid(self):
        return self.get_token()

    def ask(self,messages,max_tokens=2048,temperature=0.7):
        key=self._active_key()
        if not getattr(_ctx,'selected',None) and not self.get_token(): return
        payload={'model':self.model,'messages':messages,'max_tokens':max_tokens,'temperature':temperature}
        data=request_api(key,payload)
        if not data: return
        try:
            _ctx.tokens=get_tokens_used()+int((data.get('usage') or {}).get('total_tokens') or 0)
            content=data['choices'][0]['message']['content']
            if isinstance(content,str) and content.strip(): return content
        except (ValueError,TypeError,KeyError,IndexError,AttributeError):
            pass
        _set_error('other')
