"""One chat message sent from a real browser page (headless Chromium, through Playwright), for run.sh's `browser`
scenario: the page's span, the backend's and Ollama's are one trace.

Ada signs up through the API (the first account, so the admin), is signed in on the page, sends one message to
qwen2.5:0.5b, and the page is closed once the reply is saved, which flushes what the page queued.
"""

import json
import sys
import time
import urllib.request

from playwright.sync_api import sync_playwright

QUESTION = 'In one sentence: why is the sky blue?'


def api(base: str, method: str, path: str, token: str = '', body=None):
    request = urllib.request.Request(base + path, data=json.dumps(body).encode() if body else None, method=method)
    request.add_header('Content-Type', 'application/json')
    if token:
        request.add_header('Authorization', f'Bearer {token}')
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.loads(response.read() or b'null')


def reply_saved(base: str, token: str) -> str | None:
    chats = api(base, 'GET', '/api/v1/chats/?page=1', token) or []
    if not chats:
        return None
    chat = api(base, 'GET', f'/api/v1/chats/{chats[0]["id"]}', token)
    messages = (chat.get('chat') or {}).get('history', {}).get('messages', {})
    for message in messages.values():
        if message.get('role') == 'assistant' and message.get('done') and (message.get('content') or message.get('output')):
            return message.get('content') or json.dumps(message.get('output'))[:200]
    return None


def main(base: str) -> None:
    token = api(base, 'POST', '/api/v1/auths/signup', body={'name': 'Ada', 'email': 'ada@example.com', 'password': 'demo-pass-1'})['token']
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        # Signed in as the page signs in, by the token in its storage, before the app first loads: leaving a page
        # while it still loads cuts its requests short, which the server rightly records as failed.
        page.goto(f'{base}/static/favicon.png')
        page.evaluate('token => localStorage.setItem("token", token)', token)
        page.goto(f'{base}/?models=qwen2.5:0.5b')
        page.locator('#chat-input').wait_for(timeout=60_000)
        page.get_by_text('qwen2.5:0.5b').first.wait_for(timeout=60_000)  # the model chosen once the list is in
        time.sleep(3)  # then the What's New dialog a first sign-in opens
        page.keyboard.press('Escape')
        time.sleep(1)
        page.locator('#chat-input').click(timeout=60_000)
        page.keyboard.type(QUESTION)
        page.keyboard.press('Enter')
        for _ in range(240):
            saved = reply_saved(base, token)
            if saved:
                print(f'browser: {saved[:160]!r}', flush=True)
                break
            time.sleep(0.5)
        else:
            raise SystemExit('the reply was never saved')
        time.sleep(5)  # the title, tags and follow-ups the page asks for after the reply
        # Leaving the page flushes what it queued; the browser is given time to send it.
        page.goto('about:blank')
        time.sleep(3)
        browser.close()


if __name__ == '__main__':
    main(sys.argv[1])
