import { emergencyContacts } from "./emergency-contacts";
import { env } from "cloudflare:workers";
import { maskPhoneNumber, normalizeE164Phone, type EmergencyContact } from "./phone";
import { now, providerConfig } from "./providers";
import {
	boundedJson,
	digest,
	field,
	HttpError,
	object,
	response,
	sameSecret,
	seal,
	unseal,
} from "./security";

export const TWILIO_API_BASE = "https://api.twilio.com";
export const FALL_CALL_TEXT = "Đã phát hiện người ngã vui lòng kiểm tra";
export const FALL_CALL_LOOP = 5;
export const DEFAULT_TWILIO_VOICE = "Google.vi-VN-Standard-B";
export const DEFAULT_CALL_TEST_PHONE = (env as typeof env & { FALLGUARD_TEST_PHONE?: string }).FALLGUARD_TEST_PHONE?.trim() ?? "";
export const MAX_CALL_ATTEMPTS = 3;
const WEBHOOK_TOKEN_TTL_SECONDS = 86400;
const RETRY_DELAYS_SECONDS = [15, 30];
const PERMANENT_TWILIO_ERRORS = new Set([
	20003, 
	21201, 
	21202, 
	21211, 
	21212, 
	21214, 
	21215, 
	21217, 
	21219, 
	21606, 
	21614, 
	573002, 
	573003, 
]);

type DeliveryRow = {
	account_id: string;
	incident_id: string;
	recipient_id: string;
	phone_ciphertext: string;
	contact_name: string;
	state: string;
	attempts: number;
	max_attempts: number;
	next_retry_at: number | null;
	last_call_id: string | null;
	last_call_status: string | null;
	end_cause: string | null;
	answer_duration: number;
	duration: number;
	last_error: string | null;
	created_at: number;
	updated_at: number;
};

export type CallDeliveryItem = {
	recipient_id: string;
	contact_name: string;
	phone_masked: string;
	call_sid: string | null;
	state: string;
	last_call_status: string | null;
	error?: string;
};

export type CallDispatchSummary = {
	configured: boolean;
	from_number_configured: boolean;
	called: number;
	failed: number;
	skipped: number;
	error?: string;
	deliveries: CallDeliveryItem[];
};

type TwilioSecrets = {
	TWILIO_ACCOUNT_SID?: string;
	TWILIO_AUTH_TOKEN?: string;
	TWILIO_FROM_NUMBER?: string;
};

function runtimeSecrets(): TwilioSecrets {
	return env as unknown as TwilioSecrets;
}

function encodeBase64(bytes: Uint8Array): string {
	let binary = "";
	for (let i = 0; i < bytes.length; i++) binary += String.fromCharCode(bytes[i]);
	return btoa(binary);
}

function escapeXml(value: string): string {
	return Array.from(value, (ch) => {
		const code = ch.charCodeAt(0);
		if (code < 0x20 && code !== 0x09 && code !== 0x0a && code !== 0x0d) return "";
		if (ch === "&") return "&amp;";
		if (ch === "<") return "&lt;";
		if (ch === ">") return "&gt;";
		if (ch === '"') return "&quot;";
		if (ch === "'") return "&apos;";
		return ch;
	}).join("");
}

async function boundedText(request: Request, limit = 65536): Promise<string> {
	if (Number(request.headers.get("Content-Length")) > limit) {
		throw new HttpError(413, "Payload quá lớn.");
	}
	if (!request.body) return "";
	const reader = request.body.getReader();
	const chunks: Uint8Array[] = [];
	let size = 0;
	try {
		while (true) {
			const { done, value } = await reader.read();
			if (done) break;
			size += value.byteLength;
			if (size > limit) throw new HttpError(413, "Payload quá lớn.");
			chunks.push(value);
		}
	} finally {
		await reader.cancel();
	}
	const bytes = new Uint8Array(size);
	let offset = 0;
	for (const chunk of chunks) {
		bytes.set(chunk, offset);
		offset += chunk.byteLength;
	}
	return new TextDecoder().decode(bytes);
}

export async function signTwilioWebhook(
	authToken: string,
	fullUrl: string,
	params: Iterable<[string, string]> = [],
): Promise<string> {
	const sorted = Array.from(params).sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0));
	let data = fullUrl;
	for (const [key, value] of sorted) {
		data += key + value;
	}
	const encoder = new TextEncoder();
	const key = await crypto.subtle.importKey(
		"raw",
		encoder.encode(authToken),
		{ name: "HMAC", hash: "SHA-1" },
		false,
		["sign"],
	);
	const mac = new Uint8Array(await crypto.subtle.sign("HMAC", key, encoder.encode(data)));
	return encodeBase64(mac);
}

export async function verifyTwilioSignature(
	authToken: string,
	fullUrl: string,
	params: Iterable<[string, string]>,
	signature: string,
): Promise<boolean> {
	if (!authToken || !signature) return false;
	const expected = await signTwilioWebhook(authToken, fullUrl, params);
	return sameSecret(signature, expected);
}

async function webhookCapability(
	account: string,
	incidentId: string,
	recipientId: string,
	msgHash: string,
): Promise<string> {
	const encoder = new TextEncoder();
	const key = await crypto.subtle.importKey(
		"raw",
		encoder.encode(env.VAULT_KEY),
		{ name: "HMAC", hash: "SHA-256" },
		false,
		["sign"],
	);
	const mac = new Uint8Array(
		await crypto.subtle.sign(
			"HMAC",
			key,
			encoder.encode(
				`fallguard:twilio:webhook:v1:${account}:${incidentId}:${recipientId}:${msgHash}`,
			),
		),
	);
	return Array.from(mac, (b) => b.toString(16).padStart(2, "0")).join("").slice(0, 40);
}

export function fallAlertTwiml(
	text = FALL_CALL_TEXT,
	loop = FALL_CALL_LOOP,
	voice = DEFAULT_TWILIO_VOICE,
): string {
	const safeLoop = Math.max(1, Math.min(10, Math.round(loop)));
	const safeText = escapeXml(text.trim() || FALL_CALL_TEXT);
	const voiceAttr = voice.trim() ? ` voice="${escapeXml(voice.trim())}"` : "";
	return (
		`<?xml version="1.0" encoding="UTF-8"?>` +
		`<Response><Say language="vi-VN"${voiceAttr} loop="${safeLoop}">${safeText}</Say></Response>`
	);
}

type TwilioRuntimeConfig = {
	accountSid: string;
	authToken: string;
	fromNumber: string | null;
	apiBase: string;
	voice: string;
};

export async function twilioRuntimeConfig(): Promise<TwilioRuntimeConfig | null> {
	const secrets = runtimeSecrets();
	const accountSid = secrets.TWILIO_ACCOUNT_SID?.trim() || "";
	const authToken = secrets.TWILIO_AUTH_TOKEN?.trim() || "";
	if (!accountSid || !authToken) return null;
	const config = await providerConfig();
	const rawFrom = config.twilio?.from_number || secrets.TWILIO_FROM_NUMBER?.trim() || "";
	const fromNumber = rawFrom ? normalizeE164Phone(rawFrom) : null;
	const apiBase = (config.twilio?.api_url || TWILIO_API_BASE).replace(/\/+$/, "");
	const voice = config.twilio?.voice?.trim() || DEFAULT_TWILIO_VOICE;
	return { accountSid, authToken, fromNumber, apiBase, voice };
}

async function scheduleRetryAlarm(origin: string, delaySeconds: number): Promise<void> {
	try {
		const relay = env.CAMERA_RELAY.get(env.CAMERA_RELAY.idFromName("production-web-camera"));
		await relay.fetch("https://relay.internal/schedule-call-retry", {
			method: "POST",
			headers: {
				...(origin ? { "X-FG-Origin": origin } : {}),
				"X-FG-Delay": String(Math.max(1, Math.round(delaySeconds))),
			},
		});
	} catch {
		  
	}
}

async function calloutOnce(
	origin: string,
	account: string,
	incidentId: string,
	recipientId: string,
	toNumber: string,
	config: TwilioRuntimeConfig,
	message = FALL_CALL_TEXT,
): Promise<{
	ok: boolean;
	permanent: boolean;
	callId?: string;
	callStatus?: string;
	errorCode?: number;
	message: string;
}> {
	if (!config.fromNumber) {
		return {
			ok: false,
			permanent: true,
			message: "Chưa cấu hình số Twilio gọi đi (TWILIO_FROM_NUMBER).",
		};
	}
	const cleanMsg = message.trim() || FALL_CALL_TEXT;
	const msgHash = (await digest(cleanMsg)).slice(0, 16);
	const token = await webhookCapability(account, incidentId, recipientId, msgHash);
	const ts = now();
	const msgCiphertext =
		cleanMsg !== FALL_CALL_TEXT ? await seal(cleanMsg, env.VAULT_KEY) : null;
	await env.DB.prepare(
		"INSERT INTO twilio_webhook_tokens(token,account_id,incident_id,recipient_id,message_ciphertext,created_at,expires_at) VALUES(?1,?2,?3,?4,?5,?6,?7) " +
			"ON CONFLICT(token) DO UPDATE SET message_ciphertext=excluded.message_ciphertext,expires_at=excluded.expires_at",
	)
		.bind(
			token,
			account,
			incidentId,
			recipientId,
			msgCiphertext,
			ts,
			ts + WEBHOOK_TOKEN_TTL_SECONDS,
		)
		.run();
	await env.DB.prepare("DELETE FROM twilio_webhook_tokens WHERE expires_at < ?1")
		.bind(ts)
		.run()
		.catch(() => {});

	const twimlUrl = `${origin}/webhooks/twilio/twiml/${token}`;
	const statusUrl = `${origin}/webhooks/twilio/status/${token}`;

	const form = new URLSearchParams();
	form.set("To", toNumber);
	form.set("From", config.fromNumber);
	form.set("Url", twimlUrl);
	form.set("StatusCallback", statusUrl);
	form.append("StatusCallbackEvent", "initiated");
	form.append("StatusCallbackEvent", "ringing");
	form.append("StatusCallbackEvent", "answered");
	form.append("StatusCallbackEvent", "completed");

	const endpoint = `${config.apiBase}/2010-04-01/Accounts/${encodeURIComponent(config.accountSid)}/Calls.json`;
	let res: Response;
	try {
		res = await fetch(endpoint, {
			method: "POST",
			headers: {
				Authorization: "Basic " + btoa(`${config.accountSid}:${config.authToken}`),
				"Content-Type": "application/x-www-form-urlencoded",
			},
			body: form.toString(),
			redirect: "manual",
			signal: AbortSignal.timeout(15000),
		});
	} catch {
		return { ok: false, permanent: false, message: "Không kết nối được Twilio API." };
	}
	if (res.status >= 300 && res.status < 400) {
		await res.body?.cancel();
		return { ok: false, permanent: true, message: "Twilio API chuyển hướng bất thường." };
	}
	let data: Record<string, unknown> = {};
	try {
		data = object(await boundedJson(res, 65536));
	} catch {
		return {
			ok: false,
			permanent: res.status >= 400 && res.status < 500 && res.status !== 429,
			message: `Twilio trả HTTP ${res.status}.`,
		};
	}
	const callId = typeof data.sid === "string" ? data.sid : undefined;
	const callStatus = typeof data.status === "string" ? data.status : undefined;
	if (res.ok && callId) {
		return { ok: true, permanent: false, callId, callStatus: callStatus || "queued", message: "OK" };
	}
	const errorCode =
		typeof data.code === "number" && Number.isFinite(data.code) ? data.code : undefined;
	const messageText =
		typeof data.message === "string" && data.message.trim()
			? data.message.trim()
			: `Twilio trả HTTP ${res.status}.`;
	return {
		ok: false,
		permanent:
			(errorCode !== undefined && PERMANENT_TWILIO_ERRORS.has(errorCode)) ||
			(res.status >= 400 && res.status < 500 && res.status !== 429),
		errorCode,
		message: messageText,
	};
}

async function applyCallAttemptOutcome(
	account: string,
	incidentId: string,
	recipientId: string,
	attemptNumber: number,
	maxAttempts: number,
	origin: string,
	outcome: Awaited<ReturnType<typeof calloutOnce>>,
): Promise<string> {
	const ts = now();
	if (outcome.ok) {
		await env.DB.prepare(
			"UPDATE account_call_deliveries SET state='calling', last_call_id=?1, last_call_status=?2, last_error=NULL, next_retry_at=NULL, updated_at=?3 WHERE account_id=?4 AND incident_id=?5 AND recipient_id=?6",
		)
			.bind(outcome.callId ?? null, outcome.callStatus ?? "queued", ts, account, incidentId, recipientId)
			.run();
		return "calling";
	}
	if (!outcome.permanent && attemptNumber < maxAttempts) {
		const delay = RETRY_DELAYS_SECONDS[Math.min(attemptNumber - 1, RETRY_DELAYS_SECONDS.length - 1)];
		await env.DB.prepare(
			"UPDATE account_call_deliveries SET state='retry_scheduled', next_retry_at=?1, last_error=?2, updated_at=?3 WHERE account_id=?4 AND incident_id=?5 AND recipient_id=?6",
		)
			.bind(ts + delay, outcome.message.slice(0, 256), ts, account, incidentId, recipientId)
			.run();
		await scheduleRetryAlarm(origin, delay);
		return "retry_scheduled";
	}
	const finalState = outcome.permanent ? "failed" : "exhausted";
	await env.DB.prepare(
		"UPDATE account_call_deliveries SET state=?1, next_retry_at=NULL, last_error=?2, updated_at=?3 WHERE account_id=?4 AND incident_id=?5 AND recipient_id=?6",
	)
		.bind(finalState, outcome.message.slice(0, 256), ts, account, incidentId, recipientId)
		.run();
	return finalState;
}

export async function triggerFallCalls({
	account,
	incidentId,
	contacts,
	origin,
	message = FALL_CALL_TEXT,
}: {
	account: string;
	incidentId: string;
	contacts: EmergencyContact[];
	origin: string;
	message?: string;
}): Promise<CallDispatchSummary> {
	const twilio = await twilioRuntimeConfig();
	if (!twilio) {
		return {
			configured: false,
			from_number_configured: false,
			called: 0,
			failed: 0,
			skipped: 0,
			error: "Chưa cấu hình Cloudflare Secrets TWILIO_ACCOUNT_SID / TWILIO_AUTH_TOKEN.",
			deliveries: [],
		};
	}
	if (!twilio.fromNumber) {
		return {
			configured: true,
			from_number_configured: false,
			called: 0,
			failed: 0,
			skipped: 0,
			error: "Chưa cấu hình số Twilio gọi đi (TWILIO_FROM_NUMBER).",
			deliveries: [],
		};
	}
	const seen = new Set<string>();
	let called = 0,
		failed = 0,
		skipped = 0;
	const deliveries: CallDeliveryItem[] = [];
	for (const contact of contacts.slice(0, 16)) {
		const phone = normalizeE164Phone(contact.phone);
		if (!phone) continue;
		if (seen.has(phone)) {
			skipped++;
			continue;
		}
		seen.add(phone);
		const recipientId = await digest("phone:" + phone);
		const ts = now();
		const contactName = contact.name.trim().slice(0, 120);
		const claimed = await env.DB.prepare(
			"INSERT INTO account_call_deliveries(account_id,incident_id,recipient_id,phone_ciphertext,contact_name,state,attempts,max_attempts,created_at,updated_at) VALUES(?1,?2,?3,?4,?5,'calling',1,?6,?7,?7) ON CONFLICT DO NOTHING RETURNING recipient_id",
		)
			.bind(
				account,
				incidentId,
				recipientId,
				await seal(phone, env.VAULT_KEY),
				contactName,
				MAX_CALL_ATTEMPTS,
				ts,
			)
			.first();
		if (!claimed) {
			skipped++;
			continue;
		}
		const outcome = await calloutOnce(
			origin,
			account,
			incidentId,
			recipientId,
			phone,
			twilio,
			message,
		);
		const finalState = await applyCallAttemptOutcome(
			account,
			incidentId,
			recipientId,
			1,
			MAX_CALL_ATTEMPTS,
			origin,
			outcome,
		);
		if (finalState === "calling" || finalState === "retry_scheduled") called++;
		else failed++;
		deliveries.push({
			recipient_id: recipientId,
			contact_name: contactName,
			phone_masked: maskPhoneNumber(phone),
			call_sid: outcome.callId ?? null,
			state: finalState,
			last_call_status: outcome.callStatus ?? (outcome.ok ? "queued" : "failed"),
			...(outcome.ok ? {} : { error: outcome.message.slice(0, 256) }),
		});
	}
	return {
		configured: true,
		from_number_configured: true,
		called,
		failed,
		skipped,
		deliveries,
	};
}

export async function processDueCallRetries(origin: string): Promise<number | null> {
	const twilio = await twilioRuntimeConfig();
	if (!twilio || !twilio.fromNumber) return null;
	const ts = now();
	const due = await env.DB.prepare(
		"SELECT * FROM account_call_deliveries WHERE state='retry_scheduled' AND next_retry_at IS NOT NULL AND next_retry_at<=?1 ORDER BY next_retry_at LIMIT 10",
	)
		.bind(ts)
		.all<DeliveryRow>();
	for (const row of due.results) {
		const rawPhone = await unseal<string>(row.phone_ciphertext, env.VAULT_KEY);
		const phone = normalizeE164Phone(rawPhone);
		if (!phone || (!row.incident_id.startsWith("test:") &&
			!(await emergencyContacts(row.account_id)).some(contact => normalizeE164Phone(contact.phone) === phone))) {
			await env.DB.prepare(
				"UPDATE account_call_deliveries SET state='cancelled', next_retry_at=NULL, last_error='contact_removed', updated_at=?1 WHERE account_id=?2 AND incident_id=?3 AND recipient_id=?4 AND state='retry_scheduled'",
			).bind(now(), row.account_id, row.incident_id, row.recipient_id).run();
			continue;
		}
		const claimed = await env.DB.prepare(
			"UPDATE account_call_deliveries SET state='calling', attempts=attempts+1, next_retry_at=NULL, updated_at=?1 WHERE account_id=?2 AND incident_id=?3 AND recipient_id=?4 AND state='retry_scheduled' AND attempts < max_attempts RETURNING attempts",
		)
			.bind(now(), row.account_id, row.incident_id, row.recipient_id)
			.first<{ attempts: number }>();
		if (!claimed) continue;
		const outcome = await calloutOnce(
			origin,
			row.account_id,
			row.incident_id,
			row.recipient_id,
			phone,
			twilio,
		);
		await applyCallAttemptOutcome(
			row.account_id,
			row.incident_id,
			row.recipient_id,
			claimed.attempts,
			row.max_attempts,
			origin,
			outcome,
		);
	}
	const next = await env.DB.prepare(
		"SELECT MIN(next_retry_at) AS next_at FROM account_call_deliveries WHERE state='retry_scheduled' AND next_retry_at IS NOT NULL",
	).first<{ next_at: number | null }>();
	return next?.next_at ?? null;
}

async function authorizeWebhook(
	request: Request,
	url: URL,
): Promise<{
	account: string;
	incidentId: string;
	recipientId: string;
	message: string;
	params: URLSearchParams;
}> {
	const pathMatch = /^\/webhooks\/twilio\/(?:twiml|status)\/([A-Za-z0-9_-]{24,64})$/.exec(
		url.pathname,
	);
	const token = pathMatch?.[1] || url.searchParams.get("token") || "";
	if (!token || !/^[A-Za-z0-9_-]{24,64}$/.test(token)) {
		throw new HttpError(403, "Webhook Twilio không hợp lệ.");
	}
	const row = await env.DB.prepare(
		"SELECT account_id, incident_id, recipient_id, message_ciphertext, expires_at FROM twilio_webhook_tokens WHERE token=?1",
	)
		.bind(token)
		.first<{
			account_id: string;
			incident_id: string;
			recipient_id: string;
			message_ciphertext: string | null;
			expires_at: number;
		}>();
	if (!row || row.expires_at <= now()) {
		throw new HttpError(403, "Webhook Twilio không hợp lệ.");
	}
	let message = FALL_CALL_TEXT;
	if (row.message_ciphertext) {
		try {
			const unsealed = await unseal<string>(row.message_ciphertext, env.VAULT_KEY);
			if (typeof unsealed === "string" && unsealed.trim()) {
				message = unsealed.trim().slice(0, 500);
			}
		} catch {
			throw new HttpError(403, "Webhook Twilio không hợp lệ.");
		}
	}
	const msgHash = (await digest(message)).slice(0, 16);
	const expectedToken = await webhookCapability(
		row.account_id,
		row.incident_id,
		row.recipient_id,
		msgHash,
	);
	if (!(await sameSecret(token, expectedToken))) {
		throw new HttpError(403, "Webhook Twilio không hợp lệ.");
	}
	const twilio = await twilioRuntimeConfig();
	if (!twilio) {
		throw new HttpError(403, "Chưa cấu hình xác thực webhook Twilio.");
	}
	const rawBody = request.method === "POST" ? await boundedText(request, 65536) : "";
	const params =
		request.method === "POST" ? new URLSearchParams(rawBody) : new URLSearchParams();
	const signature = request.headers.get("X-Twilio-Signature") || "";
	const signedUrl = url.origin + url.pathname + url.search;
	if (!(await verifyTwilioSignature(twilio.authToken, signedUrl, params.entries(), signature))) {
		throw new HttpError(403, "Chữ ký webhook Twilio không hợp lệ.");
	}
	return {
		account: row.account_id,
		incidentId: row.incident_id,
		recipientId: row.recipient_id,
		message,
		params,
	};
}

export async function twilioTwimlWebhook(request: Request, url: URL): Promise<Response> {
	if (request.method !== "GET" && request.method !== "POST") {
		throw new HttpError(405, "Phương thức không hợp lệ.");
	}
	const { account, incidentId, recipientId, message } = await authorizeWebhook(request, url);
	const twilio = await twilioRuntimeConfig();
	await env.DB.prepare(
		"UPDATE account_call_deliveries SET last_call_status='twiml_served', updated_at=?1 WHERE account_id=?2 AND incident_id=?3 AND recipient_id=?4 AND state NOT IN ('answered','completed')",
	)
		.bind(now(), account, incidentId, recipientId)
		.run();
	return new Response(fallAlertTwiml(message, FALL_CALL_LOOP, twilio?.voice || DEFAULT_TWILIO_VOICE), {
		status: 200,
		headers: {
			"Content-Type": "text/xml; charset=utf-8",
			"Cache-Control": "no-store",
			"X-Content-Type-Options": "nosniff",
			"Referrer-Policy": "no-referrer",
		},
	});
}

export async function twilioStatusWebhook(request: Request, url: URL): Promise<Response> {
	if (request.method !== "POST" && request.method !== "GET") {
		throw new HttpError(405, "Phương thức không hợp lệ.");
	}
	const { account, incidentId, recipientId, params } = await authorizeWebhook(request, url);
	const statusParams = request.method === "GET" ? url.searchParams : params;
	const row = await env.DB.prepare(
		"SELECT * FROM account_call_deliveries WHERE account_id=?1 AND incident_id=?2 AND recipient_id=?3",
	)
		.bind(account, incidentId, recipientId)
		.first<DeliveryRow>();
	if (!row) return response({ ok: true });

	const callStatus = (statusParams.get("CallStatus") || "").trim().toLowerCase().slice(0, 64);
	const callId = (statusParams.get("CallSid") || "").trim().slice(0, 128) || row.last_call_id;
	const errorCodeRaw = (statusParams.get("ErrorCode") || "").trim();
	const errorCode = /^\d+$/.test(errorCodeRaw) ? Number.parseInt(errorCodeRaw, 10) : null;
	const sipCode = (statusParams.get("SipResponseCode") || "").trim().slice(0, 32);
	const endCause =
		errorCodeRaw || sipCode || (callStatus ? callStatus : null);
	const durationRaw = statusParams.get("CallDuration") ?? statusParams.get("Duration");
	const parsedDuration =
		durationRaw !== null && Number.isFinite(Number(durationRaw))
			? Math.max(0, Math.round(Number(durationRaw)))
			: row.duration;
	const ts = now();

	if (callStatus === "queued" || callStatus === "initiated" || callStatus === "ringing") {
		if (row.state !== "completed" && row.state !== "answered") {
			await env.DB.prepare(
				"UPDATE account_call_deliveries SET state=?1, last_call_id=?2, last_call_status=?1, updated_at=?3 WHERE account_id=?4 AND incident_id=?5 AND recipient_id=?6",
			)
				.bind(callStatus, callId, ts, account, incidentId, recipientId)
				.run();
		}
		return response({ ok: true });
	}

	if (callStatus === "in-progress" || callStatus === "answered") {
		if (row.state !== "completed") {
			await env.DB.prepare(
				"UPDATE account_call_deliveries SET state='answered', last_call_id=?1, last_call_status=?2, next_retry_at=NULL, updated_at=?3 WHERE account_id=?4 AND incident_id=?5 AND recipient_id=?6",
			)
				.bind(callId, callStatus, ts, account, incidentId, recipientId)
				.run();
		}
		return response({ ok: true });
	}

	if (callStatus === "completed") {
		if (row.state === "completed") return response({ ok: true });
		const answerDuration =
			parsedDuration > 0
				? parsedDuration
				: row.state === "answered"
					? Math.max(1, row.answer_duration)
					: 0;
		await env.DB.prepare(
			"UPDATE account_call_deliveries SET state='completed', last_call_id=?1, last_call_status='completed', end_cause=?2, answer_duration=?3, duration=?4, next_retry_at=NULL, last_error=NULL, updated_at=?5 WHERE account_id=?6 AND incident_id=?7 AND recipient_id=?8",
		)
			.bind(callId, endCause, answerDuration, parsedDuration, ts, account, incidentId, recipientId)
			.run();
		return response({ ok: true });
	}

	if (
		callStatus === "busy" ||
		callStatus === "no-answer" ||
		callStatus === "failed" ||
		callStatus === "canceled"
	) {
		if (row.state === "completed") return response({ ok: true });
		const permanent =
			(errorCode !== null && PERMANENT_TWILIO_ERRORS.has(errorCode)) ||
			(callStatus === "failed" && errorCode === null);
		if (!permanent && row.attempts < row.max_attempts) {
			const delay = RETRY_DELAYS_SECONDS[Math.min(row.attempts - 1, RETRY_DELAYS_SECONDS.length - 1)];
			await env.DB.prepare(
				"UPDATE account_call_deliveries SET state='retry_scheduled', last_call_id=?1, last_call_status=?2, end_cause=?3, answer_duration=0, duration=?4, next_retry_at=?5, updated_at=?6 WHERE account_id=?7 AND incident_id=?8 AND recipient_id=?9",
			)
				.bind(
					callId,
					callStatus,
					endCause,
					parsedDuration,
					ts + delay,
					ts,
					account,
					incidentId,
					recipientId,
				)
				.run();
			await scheduleRetryAlarm(url.origin, delay);
		} else {
			const finalState = permanent ? "failed" : "exhausted";
			await env.DB.prepare(
				"UPDATE account_call_deliveries SET state=?1, last_call_id=?2, last_call_status=?3, end_cause=?4, answer_duration=0, duration=?5, next_retry_at=NULL, updated_at=?6 WHERE account_id=?7 AND incident_id=?8 AND recipient_id=?9",
			)
				.bind(
					finalState,
					callId,
					callStatus,
					endCause,
					parsedDuration,
					ts,
					account,
					incidentId,
					recipientId,
				)
				.run();
		}
	}
	return response({ ok: true });
}

export async function twilioAlerts(
	body: Record<string, unknown>,
	account: string,
	origin: string,
) {
	const incidentId = field(body.incident_id, 160);
	if (body.test === true || incidentId.startsWith("test:")) {
		throw new HttpError(400, "Không tự gọi khẩn cấp cho sự cố thử nghiệm.");
	}
	const contacts = await emergencyContacts(account);
	const customMessage =
		typeof body.message === "string" && body.message.trim()
			? field(body.message, 500)
			: FALL_CALL_TEXT;
	return triggerFallCalls({ account, incidentId, contacts, origin, message: customMessage });
}

export async function twilioTest(
	body: Record<string, unknown>,
	account: string,
	origin: string,
) {
	const rawPhone =
		typeof body.to === "string" && body.to.trim()
			? body.to
			: typeof body.phone === "string" && body.phone.trim()
				? body.phone
				: DEFAULT_CALL_TEST_PHONE;
	const normalized = normalizeE164Phone(field(rawPhone, 64));
	if (!normalized) throw new HttpError(400, "Số điện thoại nhận cuộc gọi chưa hợp lệ.");
	const customMessage =
		typeof body.message === "string" && body.message.trim()
			? field(body.message, 500)
			: FALL_CALL_TEXT;
	const incidentId =
		typeof body.incident_id === "string" && body.incident_id.startsWith("test:")
			? field(body.incident_id, 160)
			: `test:call:${crypto.randomUUID()}`;
	const summary = await triggerFallCalls({
		account,
		incidentId,
		contacts: [{ name: "Test Call", phone: normalized }],
		origin,
		message: customMessage,
	});
	return { incident_id: incidentId, ...summary };
}

export async function callDeliveries(account: string, incidentId?: string | null) {
	const rows = incidentId
		? await env.DB.prepare(
				"SELECT * FROM account_call_deliveries WHERE account_id=?1 AND incident_id=?2 ORDER BY updated_at DESC LIMIT 50",
			)
				.bind(account, incidentId)
				.all<DeliveryRow>()
		: await env.DB.prepare(
				"SELECT * FROM account_call_deliveries WHERE account_id=?1 ORDER BY updated_at DESC LIMIT 50",
			)
				.bind(account)
				.all<DeliveryRow>();
	return Promise.all(
		rows.results.map(async (row) => {
			let masked = "****";
			try {
				masked = maskPhoneNumber(await unseal<string>(row.phone_ciphertext, env.VAULT_KEY));
			} catch {
				  
			}
			return {
				incident_id: row.incident_id,
				recipient_id: row.recipient_id,
				contact_name: row.contact_name,
				phone_masked: masked,
				state: row.state,
				attempts: row.attempts,
				max_attempts: row.max_attempts,
				next_retry_at: row.next_retry_at,
				last_call_id: row.last_call_id,
				last_call_status: row.last_call_status,
				end_cause: row.end_cause,
				answer_duration: row.answer_duration,
				duration: row.duration,
				last_error: row.last_error,
				created_at: row.created_at,
				updated_at: row.updated_at,
			};
		}),
	);
}
