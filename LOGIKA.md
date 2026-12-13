# Open WebUI, instrumented with Logika

This is Open WebUI v0.14.0 with its silent-failure decisions instrumented for [Logika](https://logika.host). Logika
judges what a running server logs against the rules in [`logika.json`](logika.json) and raises what breaks one. It
covers the Python backend and the Svelte frontend, and it runs against an instrumented Ollama
([logika-labs/ollama-logika](https://github.com/logika-labs/ollama-logika)), so one chat message is one trace from the
browser through the backend into Ollama's Go server and its C++ runner. It is a demonstration that is never synced
with upstream, not a maintained distribution.

It is not affiliated with or endorsed by Open WebUI; "Open WebUI" names the upstream project it is a fork of, under
that project's licence ([LICENSE](LICENSE)), whose branding this fork keeps as it is.

What changed from upstream:

- **Backend events** (`backend/open_webui/utils/logika.py`, and call sites in `main.py`, `routers/ollama.py`,
  `utils/middleware.py` and `retrieval/utils.py`), through Logika's Python enhancer (`logika-otel`, installed from a
  local copy of its source; see [Building](#building)).
- **Frontend events** (`src/lib/logika.ts`, and call sites in `src/lib/components/chat/Chat.svelte` and
  `src/routes/+layout.svelte`), through Logika's browser enhancer (`logika-otel/browser`, linked from a local copy of
  its source). `vite.config.ts` dedupes `@opentelemetry/api`, so the linked enhancer and the app share one.
- **The backend stops Logika at the end of its lifespan**: uvicorn re-raises the SIGTERM it caught, which skips
  `atexit`, so without it the last spans of a run would be lost.
- **`logika check` markers**: 131 findings in upstream's code from before Logika (swallowed exceptions, and attributes
  the ledger does not declare in `utils/auth.py`) are marked `logika: legacy[…]`, so `logika check` holds new code
  only.
- **A ledger**, `logika.json`, written by `logika init` and filled with the events and rules below.
- **A demo**, `logika-demo/`, with four past upstream bugs reinstated behind `LOGIKA_PLANT`.

## One message, one trace

- **Browser to backend**: when a message is sent, the page opens a `chat_send` span and sends its W3C `traceparent`
  with `POST /api/chat/completions` (`traceHeaders` in `src/lib/logika.ts`, passed to `generateOpenAIChatCompletion`).
  FastAPI's own telemetry opens the request's server span under it.
- **Inside the backend**: the chat's work runs in a background task when the page has a socket session. Its
  `chat_completion` span is opened there, inside the request's context, which the task inherits.
- **Backend to Ollama**: `send_request` in `routers/ollama.py` injects the current context into every request to
  Ollama. The instrumented Ollama extracts it in its `inference` middleware, so Ollama's spans, and the C++ runner's
  under them, continue the same trace.

One message in the browser is thus `chat_send` → `POST /api/chat/completions` → `chat_completion` →
`ollama_request` → Ollama's `inference`, `sched_request`, `completion` → the runner's `runner_sampling` and
`runner_prompt`: one trace across the browser, two server processes and three languages. The title, tags and
follow-ups the page asks for after a reply are `ollama_request` spans in the same trace, with their `purpose`.

The backend starts Logika only when an SDK key is configured (`OTEL_EXPORTER_OTLP_HEADERS`), and the page only when
`/api/config` names a browser key (`LOGIKA_BROWSER_KEY`, with `LOGIKA_CONTROL_URL` for a server other than
Logika's). Without them, nothing changes.

## Building

Logika's Python and TypeScript enhancers are not published yet, so this fork builds against local copies of their
sources:

- **Python**: `logika-otel` is listed in `backend/requirements.txt` and `pyproject.toml`; install it from the
  enhancer's `otel/python` directory first (`pip install -e /path/to/otel/python`).
- **TypeScript**: `package.json` links `logika-otel` from `../../logika/otel/typescript`, a path relative to this
  repository; put the enhancer's source there and build it (`pnpm run build`), or point the link elsewhere.

Once they are published, the plain package names install from PyPI and npm.

## Turning it on

```sh
npm ci && npm run build                                      # the frontend, into build/
pip install -r backend/requirements.txt
export OTEL_EXPORTER_OTLP_HEADERS="authorization=Bearer%20ls_…"   # the project's SDK key
export LOGIKA_BROWSER_KEY=ls_…                              # the project's browser key, for the page
cd backend && uvicorn open_webui.main:app
```

`logika.json` names no Logika project: `logika login` (or `logika init`) in this repository signs in and picks or
creates one, and writes its id there. `LOGIKA_PLANT` is for the demo only (below).

**One project, two ledgers.** Open WebUI and the instrumented Ollama are one Logika project holding two ledgers,
`open_webui` (this repository's `logika.json`) and `ollama` (Ollama's): sign both repositories in to the same project
and run `logika sync` in each. Each process sends with an SDK key of its own ledger (`logika api keys create
'{"ledger": "ollama", "env": "dev"}'`), so each span is judged by its own ledger, and a chat message's trace, from the
page into Ollama's runner, reads as one journey in the console and in `logika query journey`. The demo gives Ollama
its key as `LOGIKA_DEMO_OLLAMA_HEADERS` (the value `OTEL_EXPORTER_OTLP_HEADERS` takes), else the backend's.

## What is logged, and the rules over it

| Event | Where | What it carries | Rule |
|---|---|---|---|
| `chat_send` | browser, a message sent (`timeout` 3m) | model, chat, the reply's message id, files, whether it streams | ends in error when the page shows an error |
| `chat_send.shown` | browser, the reply done | the reply's length as shown | read by `reply_shown_as_saved` |
| `chat_completion` | backend, `process_chat` (`timeout` 3m) | user, chat, model, stream, session, files, the system prompt's length, `response_format`, and each sampling setting as asked (temperature, top_p, top_k, seed, the token limit), from the top level or `params` | fails with the error the chat gets |
| `chat_completion.prompt` | backend, after `process_chat_payload` | files attached, those the user may not read, sources and documents found, characters of context injected, tools, file tools | **files attached to a chat reach the model**: every file is read into the prompt, or the model has file tools to read it, or the user may not read it |
| `chat_completion.reply` | backend, the reply saved (streamed or not) | streamed, finish reason, reply length, tool calls | **a reply runs to the model's end and is not empty** |
| `ollama_request` | backend, `send_request` for `/api/chat` (`timeout` 2m) | model, purpose (chat, title, tags, follow-ups…), stream, messages, the system prompt's length, tools, format, and each sampling setting as sent | read by the invariants below |
| `source_read` | backend, `get_sources_from_items`, a file or collection read into a chat | kind, id, its owner, the reader and their role, whether it is shared with them or in the chat's folder | **a chat reads only files its user may read** (judged on access looked up independently of the check it holds) |
| invariant `settings_reach_ollama` | `ollama_request` against `chat_completion`, by trace | none | **a chat's model settings reach Ollama as asked** |
| invariant `system_prompt_reaches_ollama` | the same | none | **the whole system prompt reaches Ollama** |
| invariant `json_reaches_ollama` | the same | none | **a reply asked for as JSON is asked of Ollama as JSON** |
| invariant `reply_shown_as_saved` | `chat_send.shown` against `chat_completion.reply`, by trace | none | **the page shows the reply that was saved** |

## What Logika caught

With the Logika CLI (`curl -fsSL https://logika.host/install.sh | sh`), the build above and the instrumented Ollama
built beside this repository (`../ollama`, or `LOGIKA_OLLAMA_ROOT`), `logika test "logika-demo/run.sh <scenario>"`
starts Ollama and Open WebUI against Logika's local capture, drives one scenario and judges every span, Ollama's
included. Files are embedded with Ollama's `all-minilm` into pgvector (a Postgres 17 with the `vector` extension at
`LOGIKA_DEMO_PGVECTOR`, by default `postgresql://owui:owui@127.0.0.1:55432/owui`); chats go to `qwen2.5:0.5b`. The
`browser` scenario drives the page in headless Chromium through Playwright.

| Scenario | Upstream issue | How | Logika |
|---|---|---|---|
| `normal` | none | sampling settings at the top level and in `params`, a system prompt in two text blocks, a file with and without full context, another user naming that file, a JSON schema reply | nothing raised |
| `browser` | none | one message sent from the page, streamed over its socket, with the title, tags and follow-ups after it | nothing raised; one trace from `chat_send` to the C++ runner |
| `json_mode` | none found | **live, unplanted**: `response_format: {"type": "json_object"}`. `convert_payload_openai_to_ollama` reads a schema under the type's name, finds none for `json_object`, and sends Ollama no `format`, so JSON mode is silently off (HTTP 200) | invariant `json_reaches_ollama`: *A reply asked for as JSON is asked of Ollama as JSON* |
| `settings_lost` | [#35607](https://github.com/open-webui/open-webui/issues/35607), fixed | planted (`utils/payload.py`): top-level `temperature`, `seed` and `max_completion_tokens` are dropped on the way to Ollama | invariant `settings_reach_ollama`: *A chat's model settings reach Ollama as asked* |
| `system_split` | [#35149](https://github.com/open-webui/open-webui/issues/35149), fixed | planted (`merge_system_messages`): a system prompt sent as a list of text parts keeps only its first | invariant `system_prompt_reaches_ollama`: *The whole system prompt reaches Ollama* |
| `files_unread` | [#33808](https://github.com/open-webui/open-webui/issues/33808), fixed | planted (`is_file_context_enabled`): a file sent through the API without a socket session is never read into the prompt; the model answers without it | `chat_completion.prompt`: *Files attached to a chat reach the model* |
| `file_leak` | fixed in [6d736d3c5](https://github.com/open-webui/open-webui/commit/6d736d3c59), no issue | planted (`get_sources_from_items`): a file named with full context is read without checking the user may read it. Bob names Ada's file and his reply quotes its contents | `source_read`: *A chat reads only files its user may read* |

Logika caught 5/5 bugs, one of them live in this release with nothing planted. The 4/4 clean runs (`normal` and
`browser`, twice each) raised nothing.

## What is not covered

- **Streaming cut short and tool calls** have their rule (`chat_completion.reply`) and the `browser` scenario streams
  through it, but no past bug of either kind is reinstated, so the rule is shown quiet, not shown catching.
- **Knowledge bases, web search and the built-in file tools** a chat with a socket session uses are logged only as
  `source_read` and the prompt's counts; whether the model actually called a file tool it was given is not judged.
- **Providers other than Ollama** (the OpenAI-compatible connections) are not instrumented: `ollama_request` is the
  one outbound request with a rule.
- **Ollama's spans in a `logika test` capture** are not judged by this repository's run: they are Ollama's ledger's,
  judged by the server against it once both services send with their own keys (above).
- `logika check` holds the backend and frontend to the ledger; the 131 legacy markers are upstream's code as it was.
