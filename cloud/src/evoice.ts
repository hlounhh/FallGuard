import { env } from "cloudflare:workers";
import { emergencyContacts } from "./emergency-contacts";
import { esmsCredentials } from "./esms";
import { maskPhoneNumber, normalizeE164Phone, type EmergencyContact } from "./phone";
import { now } from "./providers";
import { boundedJson, digest, field, HttpError, object, seal, unseal } from "./security";

const VOICE_API = "https://voiceapi.esms.vn/MainService.svc/json/";
const POLL_SECONDS = 15;
const STATUS_TIMEOUT_SECONDS = 600;
const DEFAULT_TEST_PHONE = (env as typeof env & { FALLGUARD_TEST_PHONE?: string }).FALLGUARD_TEST_PHONE?.trim() ?? "";
export const VOICE_REPEAT = 3;

function voiceConfig() {
	const credentials = esmsCredentials();
	const settings = env as unknown as { ESMS_VOICE_RECORDING_ID?: string };
	const recording = settings.ESMS_VOICE_RECORDING_ID?.trim();
	return credentials && recording ? { ...credentials, TemplateId: recording } : null;
}

export function voiceStatus() {
	return { provider: "esms_voice", configured: !!voiceConfig() };
}

async function voiceRequest(action: string, params: Record<string, string>) {
	const response = await fetch(VOICE_API + action + "?" + new URLSearchParams(params), {
		redirect: "error",
		signal: AbortSignal.timeout(6000),
	});
	if (!response.ok) {
		await response.body?.cancel();
		throw new Error(`eVoice HTTP ${response.status}`);
	}
	return object(await boundedJson(response, 65536));
}

export async function triggerFallCalls({ account, incidentId, contacts }: {
	account: string;
	incidentId: string;
	contacts: EmergencyContact[];
}) {
	const config = voiceConfig();
	const summary = { ...voiceStatus(), called: 0, failed: 0, skipped: 0, deliveries: [] as {
		phone_masked: string; state: string; call_id: string | null; error?: string;
	}[] };
	if (!config) return { ...summary, error: "Chưa cấu hình khóa eSMS và mã bản ghi eVoice." };
	const seen = new Set<string>();
	for (const contact of contacts) {
		const phone = normalizeE164Phone(contact.phone);
		if (!phone || !/^\+84\d{9}$/.test(phone) || seen.has(phone)) {
			summary.skipped++;
			continue;
		}
		seen.add(phone);
		const recipient = await digest("phone:" + phone);
		const ts = now();
		const claim = await env.DB.prepare(
			"INSERT INTO account_call_deliveries (account_id,incident_id,recipient_id,phone_ciphertext,contact_name,state,attempts,max_attempts,created_at,updated_at,provider) VALUES (?1,?2,?3,?4,?5,'pending',1,1,?6,?6,'esms_voice') ON CONFLICT DO NOTHING RETURNING recipient_id",
		).bind(account, incidentId, recipient, await seal(phone, env.VAULT_KEY), contact.name.slice(0, 120), ts).first();
		if (!claim) {
			summary.skipped++;
			continue;
		}
		let callId: string | null = null;
		let error: string | undefined;
		let state = "unknown";
		try {
			const body = await voiceRequest("MakeCallRecord_V2", {
				...config,
				Phone: "0" + phone.slice(3),
				MaxRepeat: String(VOICE_REPEAT),
				MaxRetry: "0",
				RequestID: (await digest(JSON.stringify([account, incidentId, recipient]))).slice(0, 48),
			});
			const code = String(body.CodeResult ?? body.CodeResponse ?? "");
			if (code === "100" && typeof body.SMSID === "string" && body.SMSID.trim()) {
				callId = body.SMSID.trim().slice(0, 128);
				state = "calling";
			} else {
				state = code && code !== "100" && code !== "124" ? "failed" : "unknown";
				error = /^\d{2,4}$/.test(code) ? `eVoice mã ${code}.` : "eVoice chưa trả mã cuộc gọi.";
			}
		} catch {
			error = "Chưa xác định được eVoice đã nhận yêu cầu.";
		}
		await env.DB.prepare(
			"UPDATE account_call_deliveries SET state=?1,last_call_id=?2,last_call_status=?1,last_error=?3,next_retry_at=?4,updated_at=?5 WHERE account_id=?6 AND incident_id=?7 AND recipient_id=?8",
		).bind(state, callId, error ?? null, callId ? now() + POLL_SECONDS : null, now(), account, incidentId, recipient).run();
		if (callId) summary.called++;
		else if (state === "failed") summary.failed++;
		summary.deliveries.push({ phone_masked: maskPhoneNumber(phone), state, call_id: callId, ...(error ? { error } : {}) });
	}
	if (summary.called) {
		const relay = env.CAMERA_RELAY.get(env.CAMERA_RELAY.idFromName("production-web-camera"));
		await relay.fetch("https://relay.internal/schedule-voice-check", {
			method: "POST", headers: { "X-FG-Delay": String(POLL_SECONDS) },
		}).catch(() => {});
	}
	return summary;
}

export async function processDueVoiceChecks(): Promise<number | null> {
	const credentials = esmsCredentials();
	if (!credentials) return null;
	const ts = now();
	const due = await env.DB.prepare(
		"SELECT last_call_id,created_at FROM account_call_deliveries WHERE provider='esms_voice' AND state='calling' AND next_retry_at<=?1 ORDER BY next_retry_at LIMIT 12",
	).bind(ts).all<{ last_call_id: string; created_at: number }>();
	for (const row of due.results) {
		const result = await voiceRequest("GetSendStatus", { ...credentials, ReferenceId: row.last_call_id }).catch(() => null);
		const status = typeof result?.CallStatus === "string" ? result.CallStatus : null;
		const duration = Math.max(0, Number(result?.CallDuration) || 0);
		const answered = status === "ANSWERED" && Number(result?.SentResult) === 1;
		const finished = String(result?.CodeResponse ?? result?.CodeResult) === "100" && Number(result?.SendStatus) === 5;
		const state = finished ? answered ? "completed" : "failed" : ts - row.created_at >= STATUS_TIMEOUT_SECONDS ? "unknown" : "calling";
		await env.DB.prepare(
			"UPDATE account_call_deliveries SET state=?1,last_call_status=?2,duration=?3,answer_duration=?4,next_retry_at=?5,updated_at=?6 WHERE provider='esms_voice' AND last_call_id=?7 AND state='calling'",
		).bind(state, status, duration, answered ? duration : 0, state === "calling" ? ts + POLL_SECONDS : null, ts, row.last_call_id).run();
	}
	return await env.DB.prepare(
		"SELECT MIN(next_retry_at) AS due FROM account_call_deliveries WHERE provider='esms_voice' AND state='calling'",
	).first<number | null>("due");
}

export async function voiceAlerts(body: Record<string, unknown>, account: string) {
	const incidentId = field(body.incident_id, 160);
	if (body.test === true || incidentId.startsWith("test:")) throw new HttpError(400, "Dùng chức năng gọi thử.");
	return triggerFallCalls({ account, incidentId, contacts: await emergencyContacts(account) });
}

export async function voiceTest(body: Record<string, unknown>, account: string) {
	const phone = normalizeE164Phone(field(body.to ?? body.phone ?? (account === "owner" ? DEFAULT_TEST_PHONE : ""), 64));
	if (!phone || !/^\+84\d{9}$/.test(phone)) throw new HttpError(400, "Cần số điện thoại Việt Nam hợp lệ.");
	if (account !== "owner" && !(await emergencyContacts(account)).some(contact => normalizeE164Phone(contact.phone) === phone))
		throw new HttpError(403, "Chỉ gọi thử số đã lưu trong danh bạ khẩn cấp.");
	const incidentId = typeof body.incident_id === "string" && body.incident_id.startsWith("test:")
		? field(body.incident_id, 160) : `test:call:${crypto.randomUUID()}`;
	return { incident_id: incidentId, ...await triggerFallCalls({ account, incidentId, contacts: [{ name: "Gọi thử", phone }] }) };
}

export async function voiceDeliveries(account: string, incidentId: string | null) {
	const rows = await env.DB.prepare(
		"SELECT incident_id,phone_ciphertext,contact_name,provider,state,last_call_id,last_call_status,answer_duration,duration,last_error,updated_at FROM account_call_deliveries WHERE account_id=?1 AND (?2 IS NULL OR incident_id=?2) ORDER BY updated_at DESC LIMIT 50",
	).bind(account, incidentId).all<{ phone_ciphertext: string; [key: string]: unknown }>();
	return Promise.all(rows.results.map(async ({ phone_ciphertext, ...row }) => ({
		...row, phone_masked: await unseal<string>(phone_ciphertext, env.VAULT_KEY).then(maskPhoneNumber).catch(() => "****"),
	})));
}
