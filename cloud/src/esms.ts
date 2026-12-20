import { env } from "cloudflare:workers";
import { boundedJson, object } from "./security";

const BASE = "https://rest.esms.vn/MainService.svc/json/";
export const ESMS_SEND_URL = BASE + "SendMultipleMessage_V4_post_json/";
export const ESMS_SEND_INTERVAL_MS = 3000;
export type SmsSendSlot = (send: () => Promise<Response>, interval?: number) => Promise<Response>;
type SmsResult = {
	ok: boolean;
	state: "queued" | "delivered" | "failed";
	messageId?: string;
	deliveryStatus?: string;
	deliveryMessage?: string;
	error?: string;
};

export function esmsCredentials() {
	const secrets = env as unknown as { ESMS_API_KEY?: string; ESMS_SECRET_KEY?: string };
	const ApiKey = secrets.ESMS_API_KEY?.trim();
	const SecretKey = secrets.ESMS_SECRET_KEY?.trim();
	return ApiKey && SecretKey ? { ApiKey, SecretKey } : null;
}

type EsmsConfig = { error: string } | {
	credentials: NonNullable<ReturnType<typeof esmsCredentials>>;
	brandname?: { name: string; content: string };
};

function esmsConfig(test: boolean): EsmsConfig {
	const credentials = esmsCredentials();
	if (!credentials) return { error: "Chưa cấu hình khóa eSMS." };
	const settings = env as unknown as {
		ESMS_BRANDNAME?: string;
		ESMS_FALL_TEMPLATE?: string;
		ESMS_TEST_TEMPLATE?: string;
	};
	const name = settings.ESMS_BRANDNAME?.trim();
	if (!name) return { credentials };
	const content = test ? settings.ESMS_TEST_TEMPLATE : settings.ESMS_FALL_TEMPLATE;
	if (!content?.trim()) {
		return { error: test ? "Chưa cấu hình mẫu SMS thử eSMS đã được duyệt." : "Chưa cấu hình mẫu SMS cảnh báo eSMS đã được duyệt." };
	}
	return { credentials, brandname: { name, content } };
}

export function esmsConfigurationError(test = false): string | undefined {
	const config = esmsConfig(test);
	return "error" in config ? config.error : undefined;
}

const codeOf = (body: Record<string, unknown>) => String(body.CodeResult ?? body.CodeResponse ?? "");

export async function sendEsms(
	to: string, message: string, requestId: string, sendInTurn: SmsSendSlot, test = false,
): Promise<SmsResult> {
	const config = esmsConfig(test);
	if ("error" in config) return { ok: false, state: "failed", error: config.error };
	if (!/^\+84\d{9}$/.test(to))
		return { ok: false, state: "failed", error: "Tuyến eSMS chỉ gửi tới số di động Việt Nam." };
	const { credentials, brandname } = config;
	const smsText = brandname?.content ?? message;
	const send = () => fetch(ESMS_SEND_URL, {
		method: "POST",
		headers: { "Content-Type": "application/json" },
		redirect: "manual",
		signal: AbortSignal.timeout(8000),
		body: JSON.stringify({
			...credentials, Phone: "0" + to.slice(3), Content: smsText,
			...(brandname ? { Brandname: brandname.name, SmsType: "2" } : { SmsType: "8" }),
			IsUnicode: /[^\x00-\x7f]/.test(smsText) ? 1 : 0, Sandbox: 0, RequestId: requestId,
		}),
	});
	try {
		let reply = await sendInTurn(send, ESMS_SEND_INTERVAL_MS);
		if (reply.status === 429) {
			const retryAfter = reply.headers.get("Retry-After");
			const delay = retryAfter === null ? ESMS_SEND_INTERVAL_MS :
				/^\d+$/.test(retryAfter) ? Number(retryAfter) * 1000 :
					Math.max(0, Date.parse(retryAfter) - Date.now());
			if (delay <= 10000) {
				await reply.body?.cancel();
				await new Promise(resolve => setTimeout(resolve, delay));
				reply = await sendInTurn(send, ESMS_SEND_INTERVAL_MS);
			}
		}
		if (!reply.ok) {
			await reply.body?.cancel();
			return { ok: false, state: "failed", error: `eSMS HTTP ${reply.status}.` };
		}
		const body = object(await boundedJson(reply, 65536));
		const code = codeOf(body);
		const messageId = typeof body.SMSID === "string" ? body.SMSID.trim().slice(0, 128) : "";
		if (code !== "100" || !messageId)
			return { ok: false, state: "failed", error: /^\d{2,4}$/.test(code) ? `eSMS mã ${code}.` : "eSMS chưa trả mã tin nhắn." };
		return { ok: true, state: "queued", messageId, deliveryStatus: "queued" };
	} catch {
		return { ok: false, state: "failed", error: "Không xác nhận được eSMS đã nhận yêu cầu." };
	}
}

export async function checkEsms(messageId: string): Promise<{
	ok: boolean;
	state?: "queued" | "delivered" | "failed";
	deliveryStatus?: string;
	error?: string;
}> {
	const credentials = esmsCredentials();
	if (!credentials) return { ok: false, error: "Chưa cấu hình khóa eSMS." };
	const url = BASE + "GetSendStatus?" + new URLSearchParams({ ...credentials, RefId: messageId });
	try {
		const reply = await fetch(url, { redirect: "manual", signal: AbortSignal.timeout(6000) });
		if (!reply.ok) {
			await reply.body?.cancel();
			return { ok: false, error: `eSMS HTTP ${reply.status}.` };
		}
		const body = object(await boundedJson(reply, 65536));
		const code = codeOf(body);
		if (code !== "100") return { ok: false, error: /^\d{2,4}$/.test(code) ? `eSMS mã ${code}.` : "Trạng thái eSMS không hợp lệ." };
		const status = Number(body.SendStatus);
		if (status === 4 || status === 5 && Number(body.SendFailed) === 1)
			return { ok: true, state: "failed", deliveryStatus: "failed", error: "eSMS báo giao tin thất bại." };
		if (status === 5 && Number(body.SendSuccess) === 1 && Number(body.SendFailed) === 0)
			return { ok: true, state: "delivered", deliveryStatus: "delivered" };
		return { ok: true, state: "queued", deliveryStatus: status === 7 ? "awaiting_report" : "queued" };
	} catch {
		return { ok: false, error: "Không kiểm tra được trạng thái eSMS." };
	}
}
