"""Logika in Open WebUI: the events `logika.json` declares, emitted as OpenTelemetry spans through Logika's enhancer.

Logika (https://logika.host) judges these events against the ledger at the repository's root and raises what breaks
a rule: a document attached and never read, a model setting that never reaches Ollama, a reply cut short, another
user's file in a chat. Nothing here changes what Open WebUI does. Without an SDK key (`OTEL_EXPORTER_OTLP_HEADERS`)
nothing starts and every span is a no-op.

`start` runs once per worker, after Open WebUI's logger has taken over the root logger, so the enhancer's logging
handler stays on it. The enhancer installs the global tracer provider: FastAPI's native tracing then opens each
request's server span under the `traceparent` the browser sent, the events below open under it, and `inject` hands
the trace on to Ollama with each request, so one chat message is one trace from the browser to llama.cpp.
Open WebUI's own OpenTelemetry export (`ENABLE_OTEL`) installs a provider of its own: the two are exclusive, and
`start` logs why it did not start when that one is on.
"""

import logging
import os
from collections.abc import Mapping, MutableMapping
from pathlib import Path

from opentelemetry import propagate, trace

log = logging.getLogger(__name__)

tracer = trace.get_tracer('open_webui')

_logika = None


def ledger_path() -> Path:
    """`LOGIKA_LEDGER`, else `logika.json` at this checkout's root."""
    named = os.environ.get('LOGIKA_LEDGER')
    if named:
        return Path(named)
    return Path(__file__).resolve().parents[3] / 'logika.json'


def start(service_version: str) -> bool:
    """Start Logika in this process when an SDK key is configured; False without one, or when it cannot start."""
    global _logika
    if _logika is not None:
        return True
    if not os.environ.get('OTEL_EXPORTER_OTLP_HEADERS'):
        return False
    import logika_otel

    try:
        _logika = logika_otel.init(service_version=service_version, ledger=ledger_path())
    except logika_otel.LogikaError as e:
        log.error('Logika not started: %s', e)
        return False
    return True


def stop() -> None:
    """Flush and end the instance. Uvicorn re-raises the SIGTERM it caught once it has shut down, which ends the
    process before `atexit` runs, so the lifespan's end calls this."""
    if _logika is not None:
        _logika.shutdown()


def inject(headers: MutableMapping[str, str]) -> MutableMapping[str, str]:
    """Add the current trace context (W3C `traceparent`) to an outgoing request's headers."""
    propagate.inject(headers)
    return headers


def browser_config() -> dict | None:
    """What the page needs to start the browser enhancer: a browser SDK key (`LOGIKA_BROWSER_KEY`, safe in a page,
    since it can only send) and the control URL when it is not Logika's own; None when no browser key is set."""
    key = os.environ.get('LOGIKA_BROWSER_KEY')
    if not key:
        return None
    config = {'key': key}
    if os.environ.get('LOGIKA_CONTROL_URL'):
        config['control_url'] = os.environ['LOGIKA_CONTROL_URL']
    return config


def present(attributes: Mapping[str, object]) -> dict:
    """The attributes with a value: OpenTelemetry drops None, and an absent optional param must stay absent."""
    return {key: value for key, value in attributes.items() if value is not None}


def failed(message: str) -> None:
    """End the current span in error: the work it records failed, though nothing raised through it."""
    trace.get_current_span().set_status(trace.Status(trace.StatusCode.ERROR, str(message)))


def _text_chars(content: object) -> int:
    """The characters of a message's text: its string, or every text part of a list of parts."""
    if isinstance(content, str):
        return len(content)
    if isinstance(content, list):
        return sum(len(part.get('text') or '') for part in content if isinstance(part, dict) and part.get('type') == 'text')
    return 0


def _system_chars(messages: list | None) -> int:
    return sum(_text_chars(m.get('content')) for m in messages or [] if isinstance(m, dict) and m.get('role') == 'system')


def _number(value: object) -> float | int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value


def _float(value: object) -> float | None:
    number = _number(value)
    return None if number is None else float(number)


def _int(value: object) -> int | None:
    number = _number(value)
    return None if number is None else int(number)


# The type each setting is declared with in logika.json.
CAST = {'temperature': _float, 'top_p': _float, 'top_k': _int, 'seed': _int, 'num_predict': _int, 'num_ctx': _int}


# The settings a caller can ask a chat for, each by the names it may arrive under: the OpenAI-style top-level field
# first, then Open WebUI's own `params` (the chat's Controls), then the Ollama option name in `params`.
ASKED = {
    'temperature': (('temperature',), ('temperature',)),
    'top_p': (('top_p',), ('top_p',)),
    'top_k': (('top_k',), ('top_k',)),
    'seed': (('seed',), ('seed',)),
    'num_predict': (('max_completion_tokens', 'max_tokens'), ('max_tokens', 'num_predict')),
}


def chat_asked(form_data: dict, request_params: dict, metadata: dict, user) -> dict:
    """`chat_completion`'s params: who asks, for what, and the settings as the request carried them, before
    Open WebUI merges, converts and forwards them."""
    attributes = {
        'user_id': user.id,
        'chat_id': metadata.get('chat_id') or None,
        'message_id': metadata.get('message_id'),
        'model': form_data.get('model'),
        'stream': bool(form_data.get('stream')),
        'session': bool(metadata.get('session_id')),
        'files': len([f for f in metadata.get('files') or [] if isinstance(f, dict) and f.get('type') != 'filesystem']),
        'system_chars_asked': _system_chars(form_data.get('messages')),
        'response_format': (form_data.get('response_format') or {}).get('type')
        if isinstance(form_data.get('response_format'), dict)
        else None,
    }
    for name, (top_level, in_params) in ASKED.items():
        asked = next((_number(form_data.get(k)) for k in top_level if _number(form_data.get(k)) is not None), None)
        if asked is None:
            asked = next((_number(request_params.get(k)) for k in in_params if _number(request_params.get(k)) is not None), None)
        attributes[f'{name}_asked'] = CAST[name](asked)
    return present(attributes)


# Built-in tools through which a model reads the chat's files and knowledge itself, instead of having it injected.
FILE_TOOLS = frozenset(
    {
        'query_chat_files',
        'query_knowledge_files',
        'query_knowledge_bases',
        'search_knowledge_files',
        'search_knowledge_bases',
        'view_file',
        'view_knowledge_file',
    }
)


async def chat_prompt(form_data: dict, metadata: dict, user) -> None:
    """`chat_completion.prompt`: what the model is given for the chat's attached files, once the payload is built,
    beside the files attached and those of them the user may not read (left out, as they must be)."""
    attached = [f for f in metadata.get('files') or [] if isinstance(f, dict) and f.get('type') != 'filesystem']
    denied = 0
    for item in attached:
        if item.get('type') in ('file', 'collection') and item.get('id') and not await may_read(item, user):
            denied += 1
    sources = metadata.get('sources') or []
    documents = [doc for source in sources for doc in (source.get('document') or []) if isinstance(doc, str)]
    tools = [
        (tool.get('function') or {}).get('name') or tool.get('name')
        for tool in form_data.get('tools') or []
        if isinstance(tool, dict)
    ]
    tracer.start_span(
        'chat_completion.prompt',
        attributes={
            'files': len(attached),
            'files_denied': denied,
            'sources': len(sources),
            'documents': len(documents),
            'context_chars': sum(len(doc) for doc in documents),
            'tools': len(tools),
            'file_tools': len([name for name in tools if name in FILE_TOOLS]),
        },
    ).end()


async def _ownership(item: dict, user) -> tuple[str | None, bool]:
    """Who owns a file or knowledge base item, and whether the user is granted read access to it though another
    owns it: looked up apart from the checks the chat's own code makes."""
    from open_webui.models.access_grants import AccessGrants
    from open_webui.models.files import Files
    from open_webui.models.knowledge import Knowledges
    from open_webui.utils.access_control.files import has_access_to_file

    if item['type'] == 'file':
        found = await Files.get_file_by_id(item['id'])
        owner_id = found.user_id if found else None
        return owner_id, bool(found) and owner_id != user.id and await has_access_to_file(item['id'], 'read', user)
    found = await Knowledges.get_knowledge_by_id(item['id'])
    owner_id = found.user_id if found else None
    shared = (
        bool(found)
        and owner_id != user.id
        and await AccessGrants.has_access(
            user_id=user.id, resource_type='knowledge', resource_id=item['id'], permission='read'
        )
    )
    return owner_id, shared


async def may_read(item: dict, user) -> bool:
    owner_id, shared = await _ownership(item, user)
    return owner_id is not None and (owner_id == user.id or user.role == 'admin' or shared)


def ollama_attributes(payload: dict, metadata: dict | None) -> dict:
    """`ollama_request`'s params: the request to Ollama's /api/chat as it is sent."""
    options = payload.get('options') or {}
    fmt = payload.get('format')
    return present(
        {
            'model': payload.get('model'),
            'purpose': (metadata or {}).get('task') or 'chat',
            'stream': bool(payload.get('stream')),
            'messages': len(payload.get('messages') or []),
            'system_chars': _system_chars(payload.get('messages'))
            + (len(payload['system']) if isinstance(payload.get('system'), str) else 0),
            'tools': len(payload.get('tools') or []),
            'format': 'none' if fmt is None else ('json' if fmt == 'json' else 'schema'),
            'temperature': CAST['temperature'](options.get('temperature')),
            'top_p': CAST['top_p'](options.get('top_p')),
            'top_k': CAST['top_k'](options.get('top_k')),
            'seed': CAST['seed'](options.get('seed')),
            'num_predict': CAST['num_predict'](options.get('num_predict')),
            'num_ctx': CAST['num_ctx'](options.get('num_ctx')),
        }
    )


async def source_read(item: dict, user, in_folder: bool) -> None:
    """`source_read`: a file or knowledge base whose content a chat is about to hand the model, with whose it is
    and who reads it. Whether the reader may is looked up here, apart from the check that let the read through."""
    if user is None or item.get('type') not in ('file', 'collection') or not item.get('id'):
        return
    owner_id, shared = await _ownership(item, user)
    tracer.start_span(
        'source_read',
        attributes=present(
            {
                'kind': item['type'],
                'resource_id': item['id'],
                'owner_id': owner_id,
                'user_id': user.id,
                'user_role': user.role,
                'shared': shared,
                'in_folder': in_folder,
                'context': 'full' if item.get('context') == 'full' else 'chunks',
            }
        ),
    ).end()


def output_text(output: list | None) -> str:
    """The text of a reply's message items, as the page shows it."""
    return ''.join(
        part.get('text', '')
        for item in output or []
        if item.get('type') == 'message'
        for part in item.get('content', [])
        if part.get('type') == 'output_text'
    )


def chat_reply(text: str, tool_calls: int, finish_reason: str | None, streamed: bool) -> None:
    """`chat_completion.reply`: the reply as it is saved and sent to the page, once the model has finished."""
    tracer.start_span(
        'chat_completion.reply',
        attributes=present(
            {
                'streamed': streamed,
                'finish_reason': finish_reason,
                'reply_chars': len(text or ''),
                'tool_calls': tool_calls,
            }
        ),
    ).end()


def planted(name: str) -> bool:
    """Whether the demo asked this process to reinstate a past upstream bug (`LOGIKA_PLANT`, see logika-demo/run.sh).
    Never set outside the demo."""
    return os.environ.get('LOGIKA_PLANT') == name
