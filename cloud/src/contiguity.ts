import { emergencyContacts } from "./emergency-contacts";
import { env } from "cloudflare:workers";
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
import { now, providerConfig } from "./providers";
import { maskPhoneNumber, normalizeE164Phone, type EmergencyContact } from "./phone";
import { checkEsms, esmsConfigurationError, esmsCredentials, sendEsms, type SmsSendSlot } from "./esms";

export { normalizeE164Phone };

export const CONTIGUITY_SEND_URL = "https://api.contiguity.com/send/text";
export const CONTIGUITY_API_BASE = "https://api.contiguity.com";
export const FALL_SMS_TEXT = "[FallGuard] Đã phát hiện người ngã. Vui lòng kiểm tra.";
const SMS_TEST_TEXT = "[FallGuard] Tin nhắn kiểm tra cảnh báo té ngã.";
export const DEFAULT_SMS_TEST_PHONE = (env as typeof env & { FALLGUARD_TEST_PHONE?: string }).FALLGUARD_TEST_PHONE?.trim() ?? "";
export const WEBHOOK_REPLAY_TOLERANCE_SECONDS = 300;
const STATUS_CHECK_DELAYS_SECONDS = [5, 15, 30, 60, 120, 240, 480];
const MAX_STATUS_CHECKS = STATUS_CHECK_DELAYS_SECONDS.length;

type SmsDeliveryRow = {
	account_id: string;
	incident_id: string;
	recipient_id: string;
	phone_ciphertext: string;
	contact_name: string;
	message_id: string | null;
	provider: SmsProvider;
	state: string;
	delivery_status: string | null;
	delivery_message: string | null;
	confirmed: number;
	checks: number;
	next_check_at: number | null;
	last_error: string | null;
	created_at: number;
	updated_at: number;
	delivered_at: number | null;
};

export type SmsDeliveryItem = {
	recipient_id: string;
	contact_name: string;
	phone_masked: string;
	message_id: string | null;
	state: string;
	delivery_status: string | null;
	confirmed: boolean;
	error?: string;
};

export type SmsDispatchSummary = {
	configured: boolean;
	delivered: number;
	queued: number;
	failed: number;
	skipped: number;
	confirmed: boolean;
	status: "not_configured" | "queued" | "delivered" | "partial" | "failed" | "skipped";
	message: string;
	deliveries: SmsDeliveryItem[];
};

export const SMS_SEND_INTERVAL_MS = 2500;
export const SMS_DISPATCH_OBJECT = "production-sms-dispatch";
type SmsProvider = "contiguity" | "esms";

export type SmsDispatchBatch = {
	account: string;
	incidentId: string;
	targets: { e164: string; name: string; recipientId: string }[];
	skipped: number;
	origin: string;
	message: string;
	provider?: SmsProvider;
};

function runtimeSecrets() {
	return env as unknown as {
		CONTIGUITY_API_KEY?: string;
		CONTIGUITY_WEBHOOK_SECRET?: string;
		SMS_PROVIDER?: string;
	};
}

function activeSmsProvider(): SmsProvider {
	return runtimeSecrets().SMS_PROVIDER?.trim() === "esms" ? "esms" : "contiguity";
}

export async function smsProviderStatus(origin: string) {
	const provider = activeSmsProvider();
	if (provider === "esms") return { provider, configured: !esmsConfigurationError() };
	const config = await providerConfig();
	return {
		provider,
		configured: !!runtimeSecrets().CONTIGUITY_API_KEY?.trim(),
		...(!esmsConfigurationError() ? { esms_configured: true } : {}),
		webhook_secret_configured: !!runtimeSecrets().CONTIGUITY_WEBHOOK_SECRET?.trim(),
		from_number_configured: !!config.contiguity?.from_number,
		webhook_url: origin + "/webhooks/contiguity",
	};
}

function bytesToHex(bytes: Uint8Array): string {
	return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
}

export async function signContiguityWebhook(
	secret: string,
	rawBody: string,
	timestamp = now(),
): Promise<string> {
	const encoder = new TextEncoder();
	const key = await crypto.subtle.importKey(
		"raw",
		encoder.encode(secret),
		{ name: "HMAC", hash: "SHA-256" },
		false,
		["sign"],
	);
	const mac = new Uint8Array(
		await crypto.subtle.sign("HMAC", key, encoder.encode(`${timestamp}.${rawBody}`)),
	);
	return `t=${timestamp},v1=${bytesToHex(mac)}`;
}

export async function verifyContiguitySignature(
	rawBody: string,
	signatureHeader: string,
	secret: string,
	toleranceSeconds = WEBHOOK_REPLAY_TOLERANCE_SECONDS,
	currentTime = now(),
): Promise<boolean> {
	if (!secret || !signatureHeader || typeof rawBody !== "string") return false;
	const match = /^\s*t=(\d+)\s*,\s*v1=([a-f0-9]{64})\s*$/i.exec(signatureHeader);
	if (!match) return false;
	const ts = Number.parseInt(match[1], 10);
	if (!Number.isFinite(ts) || Math.abs(currentTime - ts) > toleranceSeconds) return false;
	const providedHex = match[2].toLowerCase();
	const encoder = new TextEncoder();
	const key = await crypto.subtle.importKey(
		"raw",
		encoder.encode(secret),
		{ name: "HMAC", hash: "SHA-256" },
		false,
		["sign"],
	);
	const mac = new Uint8Array(
		await crypto.subtle.sign("HMAC", key, encoder.encode(`${match[1]}.${rawBody}`)),
	);
	return sameSecret(providedHex, bytesToHex(mac));
}

async function scheduleSmsCheckAlarm(origin: string, delaySeconds: number): Promise<void> {
	try {
		const relay = env.CAMERA_RELAY.get(env.CAMERA_RELAY.idFromName("production-web-camera"));
		await relay.fetch("https://relay.internal/schedule-sms-check", {
			method: "POST",
			headers: {
				...(origin ? { "X-FG-Origin": origin } : {}),
				"X-FG-Delay": String(Math.max(1, Math.round(delaySeconds))),
			},
		});
	} catch {
		  
	}
}

function classifyRemoteStatus(rawStatus: string, trackingEvents: string[] = []): "queued" | "delivered" | "failed" | "cancelled" {
	if (trackingEvents.includes("text.delivery.confirmed") || rawStatus === "delivered") {
		return "delivered";
	}
	if (trackingEvents.includes("text.delivery.failed") || rawStatus === "failed" || rawStatus === "undelivered") {
		return "failed";
	}
	if (trackingEvents.includes("text.cancelled") || rawStatus === "cancelled") {
		return "cancelled";
	}
	
	return "queued";
}

async function sendTextOnce({
	apiKey,
	apiBase,
	to,
	from,
	message,
	sendInTurn,
}: {
	apiKey: string;
	apiBase: string;
	to: string;
	from?: string;
	message: string;
	sendInTurn: SmsSendSlot;
}): Promise<{
	ok: boolean;
	state: "queued" | "delivered" | "failed";
	messageId?: string;
	deliveryStatus?: string;
	deliveryMessage?: string;
	error?: string;
}> {
	const endpoint = `${apiBase}/send/text`;
	const send = () => fetch(endpoint, {
		method: "POST",
		headers: { "Content-Type": "application/json", Authorization: `Token ${apiKey}` },
		body: JSON.stringify({ to, message, ...(from ? { from } : {}) }),
		redirect: "manual",
		signal: AbortSignal.timeout(8000),
	});
	let res: Response;
	try {
		res = await sendInTurn(send);
		if (res.status === 429) {
			const retryAfter = res.headers.get("Retry-After");
			const delay = retryAfter === null ? 500 :
				/^\d+$/.test(retryAfter) ? Number(retryAfter) * 1000 :
					Math.max(0, Date.parse(retryAfter) - Date.now());
			if (delay <= SMS_SEND_INTERVAL_MS) {
				await res.body?.cancel();
				res = await sendInTurn(send);
			}
		}
	} catch {
		return { ok: false, state: "failed", error: "Không kết nối được Contiguity API." };
	}
	if (res.status >= 300 && res.status < 400) {
		await res.body?.cancel();
		return { ok: false, state: "failed", error: "Contiguity API chuyển hướng bất thường." };
	}
	let body: Record<string, unknown> = {};
	try {
		body = object(await boundedJson(res, 65536));
	} catch {
		return { ok: false, state: "failed", error: `Contiguity trả HTTP ${res.status}.` };
	}
	if (!res.ok || body.object === "error") {
		const errData = body.data && typeof body.data === "object" ? object(body.data) : {};
		const errMsg =
			typeof errData.error === "string"
				? errData.error
				: typeof body.message === "string"
					? body.message
					: `HTTP ${res.status}`;
		return { ok: false, state: "failed", error: errMsg.slice(0, 256) };
	}
	const data = body.data && typeof body.data === "object" ? object(body.data) : {};
	const messageId = typeof data.message_id === "string" ? data.message_id.trim() : "";
	if (!messageId)
		return { ok: false, state: "failed", error: "Contiguity chưa trả mã tin nhắn." };
	const delivery = data.delivery && typeof data.delivery === "object" ? object(data.delivery) : {};
	const deliveryStatus =
		typeof delivery.status === "string" ? delivery.status.trim().toLowerCase() : "queued";
	const deliveryMessage =
		typeof delivery.message === "string" ? delivery.message.slice(0, 256) : undefined;
	const classified = classifyRemoteStatus(deliveryStatus);
	const state = classified === "cancelled" ? "failed" : classified;
	return {
		ok: true,
		state,
		messageId,
		deliveryStatus,
		deliveryMessage,
	};
}

async function fetchMessageStatus(
	messageId: string,
	apiKey: string,
	apiBase: string,
): Promise<{
	ok: boolean;
	state?: "queued" | "delivered" | "failed" | "cancelled";
	deliveryStatus?: string;
	error?: string;
}> {
	const endpoint = `${apiBase}/conversations/history/message/${encodeURIComponent(messageId)}?tracking=true`;
	let res: Response;
	try {
		res = await fetch(endpoint, {
			method: "GET",
			headers: { Authorization: `Token ${apiKey}` },
			redirect: "manual",
			signal: AbortSignal.timeout(6000),
		});
	} catch {
		return { ok: false, error: "Không kiểm tra được trạng thái SMS." };
	}
	if (res.status >= 300 && res.status < 400) {
		await res.body?.cancel();
		return { ok: false, error: "Contiguity API chuyển hướng bất thường." };
	}
	if (!res.ok) {
		await res.body?.cancel();
		return { ok: false, error: `HTTP ${res.status}` };
	}
	let body: Record<string, unknown>;
	try {
		body = object(await boundedJson(res, 65536));
	} catch {
		return { ok: false, error: "Phản hồi trạng thái SMS không hợp lệ." };
	}
	const data = body.data && typeof body.data === "object" ? object(body.data) : {};
	const rawStatus = typeof data.status === "string" ? data.status.trim().toLowerCase() : "";
	const trackingEvents = Array.isArray(data.tracking)
		? data.tracking
				.map((item) =>
					item && typeof item === "object" && typeof (item as Record<string, unknown>).event === "string"
						? String((item as Record<string, unknown>).event)
						: "",
				)
				.filter(Boolean)
		: [];
	const state = classifyRemoteStatus(rawStatus, trackingEvents);
	const deliveryStatus = state === "queued" && trackingEvents.includes("text.intl_delivery.likely")
		? "likely_delivered"
		: state === "queued" ? rawStatus || state : state;
	return { ok: true, state, deliveryStatus };
}

function summarizeBatch(deliveries: SmsDeliveryItem[], skipped: number): SmsDispatchSummary {
	let delivered = 0;
	let queued = 0;
	let failed = 0;
	for (const item of deliveries) {
		if (item.state === "delivered" && item.confirmed) delivered++;
		else if (item.state === "queued") queued++;
		else failed++;
	}
	const status: SmsDispatchSummary["status"] = failed > 0
		? (delivered > 0 || queued > 0 ? "partial" : "failed")
		: queued > 0 ? "queued" : delivered > 0 ? "delivered" : "skipped";
	const message = deliveries.length
		? `Đã phát ${delivered}/${deliveries.length} SMS · Đang chờ (queued) ${queued} · Lỗi ${failed}.`
		: "Không có người nhận SMS mới cần gửi.";
	return {
		configured: true,
		delivered,
		queued,
		failed,
		skipped,
		confirmed: delivered > 0 && queued === 0 && failed === 0,
		status,
		message,
		deliveries,
	};
}

export async function triggerFallSms({
	account,
	incidentId,
	contacts,
	origin = "",
	message = FALL_SMS_TEXT,
}: {
	account: string;
	incidentId: string;
	contacts: EmergencyContact[];
	origin?: string;
	message?: string;
}): Promise<SmsDispatchSummary> {
	const provider = activeSmsProvider();
	const configurationError = provider === "esms"
		? esmsConfigurationError(incidentId.startsWith("test:"))
		: runtimeSecrets().CONTIGUITY_API_KEY?.trim() ? undefined : "Chưa cấu hình Cloudflare Secret CONTIGUITY_API_KEY.";
	if (configurationError) {
		return {
			configured: false,
			delivered: 0,
			queued: 0,
			failed: 0,
			skipped: 0,
			confirmed: false,
			status: "not_configured",
			message: configurationError,
			deliveries: [],
		};
	}
	const seen = new Set<string>();
	const targets: SmsDispatchBatch["targets"] = [];
	let skipped = 0;

	for (const contact of contacts) {
		const e164 = normalizeE164Phone(contact.phone);
		if (!e164) {
			skipped++;
			continue;
		}
		if (seen.has(e164)) {
			skipped++;
			continue;
		}
		seen.add(e164);
		targets.push({
			e164,
			name: contact.name.trim().slice(0, 120),
			recipientId: await digest("sms:" + e164),
		});
	}

	if (!targets.length) return summarizeBatch([], skipped);
	const batch: SmsDispatchBatch = { account, incidentId, targets, skipped, origin, message: message.trim() || FALL_SMS_TEXT, provider };
	const relay = env.CAMERA_RELAY.get(env.CAMERA_RELAY.idFromName(SMS_DISPATCH_OBJECT));
	const result = await relay.fetch("https://relay.internal/dispatch-sms", {
		method: "POST",
		body: JSON.stringify(batch),
	});
	if (!result.ok) throw new HttpError(502, "Hàng đợi SMS chưa phản hồi.");
	return result.json<SmsDispatchSummary>();
}

export async function dispatchSmsBatch(
	batch: SmsDispatchBatch,
	sendInTurn: SmsSendSlot,
): Promise<SmsDispatchSummary> {
	const { account, incidentId, targets, origin, message } = batch;
	const provider = batch.provider ?? "contiguity";
	const apiKey = runtimeSecrets().CONTIGUITY_API_KEY?.trim() ?? "";
	const config = provider === "contiguity" ? await providerConfig() : null;
	const apiBase = (config?.contiguity?.api_url || CONTIGUITY_API_BASE).replace(/\/+$/, "");
	const fromNumber = normalizeE164Phone(config?.contiguity?.from_number ?? "") || undefined;
	let skipped = batch.skipped;
	let needsAlarm = false;
	const deliveries: SmsDeliveryItem[] = [];
	for (const target of targets) {
		try {
			const ts = now();
			const claimed = await env.DB.prepare(
				"INSERT INTO account_sms_deliveries(account_id,incident_id,recipient_id,phone_ciphertext,contact_name,state,delivery_status,confirmed,checks,created_at,updated_at,provider) VALUES(?1,?2,?3,?4,?5,'pending','pending',0,0,?6,?6,?7) ON CONFLICT DO NOTHING RETURNING recipient_id",
			)
				.bind(
					account,
					incidentId,
					target.recipientId,
					await seal(target.e164, env.VAULT_KEY),
					target.name,
					ts,
					provider,
				)
				.first();
			if (!claimed) {
				skipped++;
				continue;
			}
			const outcome = provider === "esms"
				? await sendEsms(
					target.e164, message, (await digest(JSON.stringify([account, incidentId, target.recipientId]))).slice(0, 48),
					sendInTurn, incidentId.startsWith("test:"),
				)
				: await sendTextOnce({
				apiKey,
				apiBase,
				to: target.e164,
				from: fromNumber,
				message,
				sendInTurn,
				});
			const doneTs = now();
			const confirmed = outcome.state === "delivered" ? 1 : 0;
			const nextCheckAt = outcome.state === "queued" ? doneTs + STATUS_CHECK_DELAYS_SECONDS[0] : null;
			if (nextCheckAt !== null) needsAlarm = true;
			await env.DB.prepare(
				"UPDATE account_sms_deliveries SET state=?1, message_id=?2, delivery_status=?3, delivery_message=?4, confirmed=?5, next_check_at=?6, last_error=?7, delivered_at=?8, updated_at=?9 WHERE account_id=?10 AND incident_id=?11 AND recipient_id=?12",
			)
				.bind(
					outcome.state,
					outcome.messageId ?? null,
					outcome.deliveryStatus ?? (outcome.ok ? outcome.state : "failed"),
					outcome.deliveryMessage ?? null,
					confirmed,
					nextCheckAt,
					outcome.error ?? null,
					confirmed ? doneTs : null,
					doneTs,
					account,
					incidentId,
					target.recipientId,
				)
				.run();
			deliveries.push({
				recipient_id: target.recipientId,
				contact_name: target.name,
				phone_masked: maskPhoneNumber(target.e164),
				message_id: outcome.messageId ?? null,
				state: outcome.state,
				delivery_status: outcome.deliveryStatus ?? outcome.state,
				confirmed: confirmed === 1,
				...(outcome.error ? { error: outcome.error } : {}),
			});
		} catch (err) {
			const errMsg = err instanceof Error ? err.message : String(err);
			deliveries.push({
				recipient_id: target.recipientId,
				contact_name: target.name,
				phone_masked: maskPhoneNumber(target.e164),
				message_id: null,
				state: "failed",
				delivery_status: "failed",
				confirmed: false,
				error: errMsg.slice(0, 256),
			});
		}
	}

	if (needsAlarm && origin) {
		await scheduleSmsCheckAlarm(origin, STATUS_CHECK_DELAYS_SECONDS[0]);
	}

	return summarizeBatch(deliveries, skipped);
}

async function applyStatusCheckResult(row: SmsDeliveryRow, apiKey: string, apiBase: string): Promise<void> {
	if (!row.message_id) return;
	const ts = now();
	const nextCheckCount = row.checks + 1;
	const fetched = row.provider === "esms" ? await checkEsms(row.message_id) : await fetchMessageStatus(row.message_id, apiKey, apiBase);
	if (fetched.ok && fetched.state === "delivered") {
		await env.DB.prepare(
			"UPDATE account_sms_deliveries SET state='delivered', delivery_status=?1, confirmed=1, checks=?2, next_check_at=NULL, last_error=NULL, delivered_at=?3, updated_at=?3 WHERE account_id=?4 AND incident_id=?5 AND recipient_id=?6 AND state='queued'",
		)
			.bind(fetched.deliveryStatus ?? "delivered", nextCheckCount, ts, row.account_id, row.incident_id, row.recipient_id)
			.run();
		return;
	}
	if (fetched.ok && (fetched.state === "failed" || fetched.state === "cancelled")) {
		await env.DB.prepare(
			"UPDATE account_sms_deliveries SET state=?1, delivery_status=?2, confirmed=0, checks=?3, next_check_at=NULL, updated_at=?4, last_error=?8 WHERE account_id=?5 AND incident_id=?6 AND recipient_id=?7 AND state='queued'",
		)
			.bind(fetched.state, fetched.deliveryStatus ?? fetched.state, nextCheckCount, ts, row.account_id, row.incident_id, row.recipient_id, fetched.error ?? null)
			.run();
		return;
	}
	const delay =
		nextCheckCount < MAX_STATUS_CHECKS ? STATUS_CHECK_DELAYS_SECONDS[nextCheckCount] : null;
	await env.DB.prepare(
		"UPDATE account_sms_deliveries SET delivery_status=COALESCE(?1, delivery_status), checks=?2, next_check_at=?3, last_error=COALESCE(?4, last_error), updated_at=?5 WHERE account_id=?6 AND incident_id=?7 AND recipient_id=?8 AND state='queued'",
	)
		.bind(
			fetched.deliveryStatus ?? null,
			nextCheckCount,
			delay ? ts + delay : null,
			fetched.error ?? null,
			ts,
			row.account_id,
			row.incident_id,
			row.recipient_id,
		)
		.run();
}

export async function processDueSmsStatusChecks(): Promise<number | null> {
	const apiKey = runtimeSecrets().CONTIGUITY_API_KEY?.trim() || "";
	if (!apiKey && !esmsCredentials()) return null;
	const config = await providerConfig();
	const apiBase = (config.contiguity?.api_url || CONTIGUITY_API_BASE).replace(/\/+$/, "");
	const ts = now();
	const due = await env.DB.prepare(
		"SELECT * FROM account_sms_deliveries WHERE state='queued' AND message_id IS NOT NULL AND next_check_at IS NOT NULL AND next_check_at<=?1 ORDER BY next_check_at LIMIT 10",
	)
		.bind(ts)
		.all<SmsDeliveryRow>();
	await Promise.allSettled(due.results.map((row) => applyStatusCheckResult(row, apiKey, apiBase)));
	const next = await env.DB.prepare(
		"SELECT MIN(next_check_at) AS next_at FROM account_sms_deliveries WHERE state='queued' AND next_check_at IS NOT NULL",
	).first<{ next_at: number | null }>();
	return next?.next_at ?? null;
}

export async function contiguityWebhook(request: Request): Promise<Response> {
	if (request.method !== "POST") throw new HttpError(405, "Phương thức không hợp lệ.");
	const secret = runtimeSecrets().CONTIGUITY_WEBHOOK_SECRET?.trim() || "";
	if (!secret) throw new HttpError(403, "Chưa cấu hình chữ ký webhook Contiguity.");
	const rawBody = await request.text();
	if (rawBody.length > 65536) throw new HttpError(413, "Payload quá lớn.");
	const signature = request.headers.get("Contiguity-Signature") || "";
	if (!(await verifyContiguitySignature(rawBody, signature, secret))) {
		throw new HttpError(401, "Chữ ký webhook Contiguity không hợp lệ.");
	}
	let body: Record<string, unknown>;
	try {
		body = object(JSON.parse(rawBody));
	} catch {
		throw new HttpError(400, "JSON không hợp lệ.");
	}
	const type = typeof body.type === "string" ? body.type : "";
	const data = body.data && typeof body.data === "object" ? object(body.data) : {};
	const messageId = typeof data.message_id === "string" ? data.message_id.slice(0, 128) : "";
	const ts = now();

	if (messageId && type === "text.delivery.confirmed") {
		await env.DB.prepare(
			"UPDATE account_sms_deliveries SET state='delivered', delivery_status='delivered', confirmed=1, next_check_at=NULL, last_error=NULL, delivered_at=COALESCE(delivered_at, ?1), updated_at=?1 WHERE message_id=?2 AND provider='contiguity'",
		)
			.bind(ts, messageId)
			.run();
	} else if (messageId && type === "text.delivery.failed") {
		const err = typeof data.error === "string" ? data.error.slice(0, 256) : "Delivery failed";
		await env.DB.prepare(
			"UPDATE account_sms_deliveries SET state='failed', delivery_status='failed', confirmed=0, next_check_at=NULL, last_error=?1, updated_at=?2 WHERE message_id=?3 AND provider='contiguity' AND state!='delivered'",
		)
			.bind(err, ts, messageId)
			.run();
	} else if (messageId && type === "text.cancelled") {
		await env.DB.prepare(
			"UPDATE account_sms_deliveries SET state='cancelled', delivery_status='cancelled', confirmed=0, next_check_at=NULL, updated_at=?1 WHERE message_id=?2 AND provider='contiguity' AND state!='delivered'",
		)
			.bind(ts, messageId)
			.run();
	}
	return response({ ok: true });
}

export async function smsAlerts(
	body: Record<string, unknown>,
	account: string,
	origin: string,
) {
	const incidentId = field(body.incident_id, 160);
	if (body.test === true || incidentId.startsWith("test:")) {
		throw new HttpError(400, "Không dùng endpoint sự cố thật cho tin nhắn thử.");
	}
	const contacts = await emergencyContacts(account);
	const customMessage =
		typeof body.message === "string" && body.message.trim()
			? field(body.message, 1000)
			: FALL_SMS_TEXT;
	return triggerFallSms({ account, incidentId, contacts, origin, message: customMessage });
}

export async function smsTest(
	body: Record<string, unknown>,
	account: string,
	origin: string,
) {
	const rawPhone =
		typeof body.to === "string" && body.to.trim()
			? body.to
			: typeof body.phone === "string" && body.phone.trim()
				? body.phone
				: account === "owner" ? DEFAULT_SMS_TEST_PHONE : "";
	if (account === "owner" && !rawPhone && body.expected_recipients === undefined) throw new HttpError(400, "Cần số điện thoại nhận SMS thử.");
	let contacts: EmergencyContact[];
	if (rawPhone) {
		const normalized = normalizeE164Phone(field(rawPhone, 64));
		if (!normalized) throw new HttpError(400, "Số điện thoại nhận SMS chưa hợp lệ.");
		contacts = [{ name: "Test SMS", phone: normalized }];
	} else {
		contacts = await emergencyContacts(account);
		const targets = new Set(contacts.map(contact => normalizeE164Phone(contact.phone)).filter(Boolean));
		if (!targets.size) throw new HttpError(400, "Danh bạ chưa có số nhận SMS hợp lệ.");
		if (body.expected_recipients !== undefined && body.expected_recipients !== targets.size)
			throw new HttpError(409, `Danh bạ có ${targets.size} số nhận SMS khác nhau.`);
	}
	const customMessage =
		typeof body.message === "string" && body.message.trim()
			? field(body.message, 1000)
			: SMS_TEST_TEXT;
	const incidentId =
		typeof body.incident_id === "string" && body.incident_id.startsWith("test:")
			? field(body.incident_id, 160)
			: `test:sms:${crypto.randomUUID()}`;
	const summary = await triggerFallSms({
		account,
		incidentId,
		contacts,
		origin,
		message: customMessage,
	});
	return { incident_id: incidentId, ...summary };
}

export async function smsDeliveries(
	account: string,
	incidentId?: string | null,
	refresh = false,
) {
	if (refresh) {
		const apiKey = runtimeSecrets().CONTIGUITY_API_KEY?.trim() || "";
		if (apiKey || esmsCredentials()) {
			const config = await providerConfig();
			const apiBase = (config.contiguity?.api_url || CONTIGUITY_API_BASE).replace(/\/+$/, "");
			const queued = incidentId
				? await env.DB.prepare(
						"SELECT * FROM account_sms_deliveries WHERE account_id=?1 AND incident_id=?2 AND state='queued' AND message_id IS NOT NULL ORDER BY updated_at DESC LIMIT 10",
					)
						.bind(account, incidentId)
						.all<SmsDeliveryRow>()
				: await env.DB.prepare(
						"SELECT * FROM account_sms_deliveries WHERE account_id=?1 AND state='queued' AND message_id IS NOT NULL ORDER BY updated_at DESC LIMIT 10",
					)
						.bind(account)
						.all<SmsDeliveryRow>();
			await Promise.allSettled(queued.results.map((row) => applyStatusCheckResult(row, apiKey, apiBase)));
		}
	}
	const rows = incidentId
		? await env.DB.prepare(
				"SELECT * FROM account_sms_deliveries WHERE account_id=?1 AND incident_id=?2 ORDER BY updated_at DESC LIMIT 50",
			)
				.bind(account, incidentId)
				.all<SmsDeliveryRow>()
		: await env.DB.prepare(
				"SELECT * FROM account_sms_deliveries WHERE account_id=?1 ORDER BY updated_at DESC LIMIT 50",
			)
				.bind(account)
				.all<SmsDeliveryRow>();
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
				message_id: row.message_id,
				provider: row.provider,
				state: row.state,
				delivery_status: row.delivery_status,
				delivery_message: row.delivery_message,
				confirmed: row.confirmed === 1,
				last_error: row.last_error,
				created_at: row.created_at,
				updated_at: row.updated_at,
				delivered_at: row.delivered_at,
			};
		}),
	);
}
