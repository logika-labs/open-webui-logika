// Logika in the browser: the chat events logika.json declares, as OpenTelemetry spans through Logika's browser
// enhancer (https://logika.host). It starts only when /api/config names a browser key (LOGIKA_BROWSER_KEY on the
// backend); otherwise every span here is a no-op. A message's `chat_send` span carries its traceparent to
// /api/chat/completions, so the backend's work on it, and Ollama's under that, are one trace with the page's.
import { context, propagation, trace, SpanStatusCode, type Span } from '@opentelemetry/api';
import ledger from '../../logika.json';

const tracer = trace.getTracer('open-webui');

let started = false;

export const startLogika = async (
	config: { key: string; control_url?: string } | undefined,
	version: string
) => {
	if (!config?.key || started) return;
	started = true;
	try {
		const { init } = await import('logika-otel/browser');
		init({ serviceVersion: version, ledger, key: config.key, controlUrl: config.control_url });
	} catch (error) {
		started = false;
		console.error('Logika not started', error);
	}
};

// Each message being answered, by the id of the reply it waits for: its span stays open until the reply is shown.
const sending = new Map<string, Span>();

export const chatSend = (
	messageId: string,
	attributes: { model: string; chat_id?: string; files: number; stream: boolean }
) => {
	const span = tracer.startSpan('chat_send', {
		attributes: Object.fromEntries(
			Object.entries({ ...attributes, message_id: messageId }).filter(([, v]) => v !== undefined)
		)
	});
	sending.set(messageId, span);
};

// The headers that carry the message's trace to the backend.
export const traceHeaders = (messageId: string): Record<string, string> => {
	const carrier: Record<string, string> = {};
	const span = sending.get(messageId);
	if (span) propagation.inject(trace.setSpan(context.active(), span), carrier);
	return carrier;
};

export const chatShown = (messageId: string, replyChars: number) => {
	const span = sending.get(messageId);
	if (!span) return;
	sending.delete(messageId);
	tracer
		.startSpan(
			'chat_send.shown',
			{ attributes: { message_id: messageId, reply_chars: replyChars } },
			trace.setSpan(context.active(), span)
		)
		.end();
	span.end();
};

export const chatFailed = (messageId: string, error: unknown) => {
	const span = sending.get(messageId);
	if (!span) return;
	sending.delete(messageId);
	const message =
		typeof error === 'string' ? error : ((error as { content?: string })?.content ?? String(error));
	span.setStatus({ code: SpanStatusCode.ERROR, message });
	span.end();
};
