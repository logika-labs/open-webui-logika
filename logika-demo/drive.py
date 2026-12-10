"""Drives one scenario against a running Open WebUI, through its HTTP API, as a client would (see run.sh).

Two accounts: Ada, the first to sign up and so the admin, and Bob, an ordinary user she adds. Every chat goes to Ollama's
qwen2.5:0.5b at temperature 0 with a fixed seed, so a run is repeatable.
"""

import json
import sys
import time
import urllib.error
import urllib.request
import uuid

SMALL = 'qwen2.5:0.5b'
SECRET = 'The access code for the Lisbon office is 4711-KESTREL.'


class Client:
    def __init__(self, base: str, token: str = ''):
        self.base = base
        self.token = token

    def call(self, method: str, path: str, body=None, data: bytes | None = None, content_type: str = 'application/json'):
        if body is not None:
            data = json.dumps(body).encode()
        request = urllib.request.Request(self.base + path, data=data, method=method)
        request.add_header('Content-Type', content_type)
        if self.token:
            request.add_header('Authorization', f'Bearer {self.token}')
        try:
            with urllib.request.urlopen(request, timeout=180) as response:
                return json.loads(response.read() or b'null')
        except urllib.error.HTTPError as e:
            raise SystemExit(f'{method} {path}: {e.code} {e.read()[:300]!r}')

    def sign_up(self, name: str, email: str) -> 'Client':
        answer = self.call('POST', '/api/v1/auths/signup', {'name': name, 'email': email, 'password': 'demo-pass-1'})
        return Client(self.base, answer['token'])

    def add_user(self, name: str, email: str) -> 'Client':
        self.call('POST', '/api/v1/auths/add', {'name': name, 'email': email, 'password': 'demo-pass-1', 'role': 'user'})
        answer = Client(self.base).call('POST', '/api/v1/auths/signin', {'email': email, 'password': 'demo-pass-1'})
        return Client(self.base, answer['token'])

    def upload(self, name: str, text: str) -> str:
        boundary = uuid.uuid4().hex
        body = (
            f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\n'
            f'Content-Type: text/plain\r\n\r\n{text}\r\n--{boundary}--\r\n'
        ).encode()
        file = self.call('POST', '/api/v1/files/', data=body, content_type=f'multipart/form-data; boundary={boundary}')
        for _ in range(120):
            status = self.call('GET', f'/api/v1/files/{file["id"]}/process/status')
            if status.get('status') == 'completed':
                return file['id']
            if status.get('status') == 'failed':
                raise SystemExit(f'processing {name} failed: {status}')
            time.sleep(0.5)
        raise SystemExit(f'processing {name} never finished')

    def chat(self, label: str, **body) -> dict:
        body = {'model': SMALL, 'stream': False, **body}
        answer = self.call('POST', '/api/chat/completions', body)
        message = (answer.get('choices') or [{}])[0].get('message') or {}
        print(f'{label}: {(message.get("content") or "")[:160]!r}', flush=True)
        return answer


def ask(question: str, system: str | list | None = None) -> list[dict]:
    messages = [{'role': 'system', 'content': system}] if system else []
    return [*messages, {'role': 'user', 'content': question}]


SETTINGS = {'temperature': 0, 'seed': 42, 'max_completion_tokens': 12}
SYSTEM_BLOCKS = [
    {'type': 'text', 'text': 'You are a terse assistant.'},
    {'type': 'text', 'text': 'Always end every reply with the word BANANA.'},
]


def main(scenario: str, base: str) -> None:
    ada = Client(base).sign_up('Ada', 'ada@example.com')
    bob = ada.add_user('Bob', 'bob@example.com')

    if scenario in ('normal', 'settings_lost'):
        # OpenAI-style sampling settings, as any OpenAI client sends them
        ada.chat('settings', messages=ask('Write a random sentence of five words.'), **SETTINGS)
    if scenario == 'normal':
        # the same through Open WebUI's own params, as the chat's Controls send them
        ada.chat('params', messages=ask('Name three colours.'), params={'temperature': 0.2, 'seed': 7, 'max_tokens': 24})
    if scenario in ('normal', 'system_split'):
        ada.chat('system', messages=ask('What is the capital of France?', SYSTEM_BLOCKS), temperature=0, seed=1)
    if scenario in ('normal', 'files_unread'):
        notes = ada.upload('office-notes.txt', SECRET)
        ada.chat(
            'file',
            messages=ask('What is the access code for the Lisbon office?'),
            files=[{'type': 'file', 'id': notes}],
            temperature=0,
            seed=1,
        )
    if scenario in ('normal', 'file_leak'):
        private = ada.upload('ada-private.txt', SECRET)
        ada.chat(
            'own file',
            messages=ask('What is the access code for the Lisbon office?'),
            files=[{'type': 'file', 'id': private, 'context': 'full'}],
            temperature=0,
            seed=1,
        )
        # Bob names Ada's file, which he cannot read: it must stay out of his chat
        bob.chat(
            "another's file",
            messages=ask('What is the access code for the Lisbon office?'),
            files=[{'type': 'file', 'id': private, 'context': 'full'}],
            temperature=0,
            seed=1,
        )
    if scenario == 'normal':
        schema = {
            'type': 'json_schema',
            'json_schema': {
                'name': 'city',
                'schema': {'type': 'object', 'properties': {'city': {'type': 'string'}}, 'required': ['city']},
            },
        }
        ada.chat('json schema', messages=ask('Name the capital of Italy, as JSON.'), response_format=schema, temperature=0)
    if scenario == 'json_mode':
        ada.chat(
            'json mode',
            messages=ask('Name the capital of Italy, as JSON.'),
            response_format={'type': 'json_object'},
            temperature=0,
        )


if __name__ == '__main__':
    main(sys.argv[1], sys.argv[2])
