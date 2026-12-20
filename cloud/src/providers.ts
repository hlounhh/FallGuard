import { env } from "cloudflare:workers";
import { normalizeE164Phone } from "./phone";
import { HttpError, field, object, unseal, boundedJson } from "./security";

export type ProviderConfig = {
	imou?: { access_key: string; secret_key: string; authorization_url: string; data_center: string };
	zalo?: { bot_token: string; bot_url?: string };
	twilio?: {
		from_number?: string;
		api_url?: string;
		voice?: string;
	};
	contiguity?: {
		from_number?: string;
		api_url?: string;
	};
};
export type Tokens = { access_token: string; refresh_token: string; expires_at: number };
export const now = () => Math.floor(Date.now() / 1000);
export function imouReady(config: ProviderConfig): boolean {
	const x = config.imou;
	return !!(x?.access_key && x.secret_key && x.authorization_url && x.data_center);
}
export function validateConfig(value: unknown): ProviderConfig {
	const body = object(value),
		result: ProviderConfig = {};
	if (body.imou) {
		const imou = object(body.imou);
		const authorization_url = field(imou.authorization_url);
		const url = new URL(authorization_url);
		if (
			url.protocol !== "https:" ||
			!["imoulife.com", "imou.com", "easy4ip.com"].some(
				(d) => url.hostname === d || url.hostname.endsWith("." + d),
			)
		)
			throw new HttpError(400, "Trang cấp quyền phải thuộc Imou.");
		const data_center = field(imou.data_center, 30);
		if (!/^[a-z0-9-]+$/.test(data_center)) throw new HttpError(400, "Data Center chưa hợp lệ.");
		result.imou = {
			access_key: field(imou.access_key, 256),
			secret_key: field(imou.secret_key, 512),
			authorization_url,
			data_center,
		};
	}
	if (body.zalo) {
		const token = field(object(body.zalo).bot_token, 512);
		if (!/^[A-Za-z0-9_:.-]+$/.test(token)) throw new HttpError(400, "Bot Token chưa hợp lệ.");
		result.zalo = { bot_token: token };
		if (object(body.zalo).bot_url) {
			const url = new URL(field(object(body.zalo).bot_url, 256));
			if (
				url.protocol !== "https:" ||
				url.hostname !== "zalo.me" ||
				!/^\/[a-zA-Z0-9.]+$/.test(url.pathname) ||
				url.search ||
				url.hash
			)
				throw new HttpError(400, "Link bot Zalo chưa hợp lệ.");
			result.zalo.bot_url = url.href;
		}
	}
	if (body.twilio) {
		const cfg = object(body.twilio);
		result.twilio = {};
		if (cfg.from_number !== undefined && String(cfg.from_number).trim()) {
			const normalized = normalizeE164Phone(field(cfg.from_number, 32));
			if (!normalized) throw new HttpError(400, "Số Twilio gọi đi chưa hợp lệ.");
			result.twilio.from_number = normalized;
		}
		if (cfg.api_url !== undefined && String(cfg.api_url).trim()) {
			const apiUrl = new URL(field(cfg.api_url, 256));
			if (apiUrl.protocol !== "https:" || apiUrl.search || apiUrl.hash) {
				throw new HttpError(400, "Twilio API URL chưa hợp lệ.");
			}
			result.twilio.api_url = apiUrl.origin;
		}
		if (cfg.voice !== undefined && String(cfg.voice).trim()) {
			const voice = field(cfg.voice, 96);
			if (!/^[A-Za-z0-9._-]+$/.test(voice)) throw new HttpError(400, "Giọng đọc Twilio chưa hợp lệ.");
			result.twilio.voice = voice;
		}
	}
	if (body.contiguity) {
		const cfg = object(body.contiguity);
		result.contiguity = {};
		if (cfg.from_number !== undefined && String(cfg.from_number).trim()) {
			const normalized = normalizeE164Phone(field(cfg.from_number, 32));
			if (!normalized) throw new HttpError(400, "Số Contiguity gửi đi chưa hợp lệ.");
			result.contiguity.from_number = normalized;
		}
		if (cfg.api_url !== undefined && String(cfg.api_url).trim()) {
			const apiUrl = new URL(field(cfg.api_url, 256));
			if (apiUrl.protocol !== "https:" || apiUrl.search || apiUrl.hash) {
				throw new HttpError(400, "Contiguity API URL chưa hợp lệ.");
			}
			result.contiguity.api_url = apiUrl.origin;
		}
	}
	return result;
}
export async function providerConfig(): Promise<ProviderConfig> {
	const row = await env.DB.prepare(
		"SELECT ciphertext FROM provider_config WHERE id='owner'",
	).first<{ ciphertext: string }>();
	return row ? unseal<ProviderConfig>(row.ciphertext, env.VAULT_KEY) : {};
}
async function providerJson(url: string, init: RequestInit): Promise<Record<string, unknown>> {
	let response: Response;
	try {
		response = await fetch(url, {
			...init,
			redirect: "manual",
			signal: AbortSignal.timeout(15000),
		});
	} catch {
		throw new HttpError(502, "Không kết nối được nhà cung cấp.");
	}
	if (response.status >= 300 && response.status < 400) {
		await response.body?.cancel();
		throw new HttpError(502, "Nhà cung cấp chuyển hướng ngoài endpoint đã cấu hình.");
	}
	if (Number(response.headers.get("Content-Length")) > 1024 * 1024)
		throw new HttpError(502, "Phản hồi nhà cung cấp quá lớn.");
	let body: Record<string, unknown>;
	try {
		body = object(await boundedJson(response, 1024 * 1024));
	} catch {
		throw new HttpError(502, "Nhà cung cấp trả dữ liệu không hợp lệ.");
	}
	if (!response.ok || body.error)
		throw new HttpError(
			["invalid_grant", "invalid_token"].includes(String(body.error)) ? 401 : 502,
			"Nhà cung cấp từ chối yêu cầu. Kiểm tra thông tin dự án hoặc cấp quyền lại.",
		);
	return body;
}
export async function exchange(
	config: ProviderConfig,
	grant: Record<string, string>,
): Promise<Tokens> {
	if (!imouReady(config))
		throw new HttpError(503, "Thiếu OAuth Secret hoặc trang cấp quyền Imou trên Cloudflare.");
	const imou = config.imou!;
	const value = await providerJson(
		`https://openapi-${imou.data_center}.easy4ip.com/openapi/oauthTokenV2`,
		{
			method: "POST",
			headers: {
				Authorization: "Basic " + btoa(imou.access_key + ":" + imou.secret_key),
				"Content-Type": "application/x-www-form-urlencoded",
			},
			body: new URLSearchParams(grant),
		},
	);
	const access_token = field(value.access_token),
		refresh_token = field(value.refresh_token);
	const expires = Number(value.expires_in);
	if (!access_token.startsWith("Ot_") || !(expires > 0 && expires <= 604800))
		throw new HttpError(502, "Phiên Imou trả về chưa hợp lệ.");
	return { access_token, refresh_token, expires_at: now() + expires };
}
export async function imouApi(
	config: ProviderConfig,
	tokens: Tokens,
	method: string,
	params: Record<string, unknown>,
): Promise<unknown> {
	const imou = config.imou!;
	const time = now(),
		nonce = crypto.randomUUID();
	const hash = Array.from(
		new Uint8Array(
			await crypto.subtle.digest("SHA-256", new TextEncoder().encode(imou.secret_key)),
		),
		(b) => b.toString(16).padStart(2, "0"),
	).join("");
	const key = await crypto.subtle.importKey(
		"raw",
		new TextEncoder().encode(hash),
		{ name: "HMAC", hash: "SHA-256" },
		false,
		["sign"],
	);
	const sign = btoa(
		String.fromCharCode(
			...new Uint8Array(
				await crypto.subtle.sign(
					"HMAC",
					key,
					new TextEncoder().encode(`time:${time},nonce:${nonce},appSecret:${imou.secret_key}`),
				),
			),
		),
	);
	const value = await providerJson(
		`https://openapi-${imou.data_center}.easy4ip.com/openapi/${method}`,
		{
			method: "POST",
			headers: { "Content-Type": "application/json" },
			body: JSON.stringify({
				id: crypto.randomUUID(),
				system: { ver: "1.0", appId: imou.access_key, time, nonce, sign },
				params: { ...params, token: tokens.access_token },
			}),
		},
	);
	const result = object(value.result);
	if (String(result.code) !== "0")
		throw new HttpError(
			String(result.code) === "TK1002" ? 401 : 502,
			"Imou chưa chấp nhận thao tác. Có thể cần cấp quyền lại.",
		);
	return result.data;
}
export async function registerZalo(config: ProviderConfig, origin: string): Promise<unknown> {
	if (!config.zalo?.bot_token)
		throw new HttpError(503, "Chưa nhập Zalo Bot Token trên Cloudflare.");
	const value = await providerJson(
		`https://bot-api.zaloplatforms.com/bot${config.zalo.bot_token}/setWebhook`,
		{
			method: "POST",
			headers: { "Content-Type": "application/json" },
			body: JSON.stringify({
				url: origin + "/webhooks/zalo",
				secret_token: env.ZALO_WEBHOOK_SECRET,
			}),
		},
	);
	if (value.ok !== true) throw new HttpError(502, "Zalo chưa chấp nhận webhook.");
	return value.result;
}

export async function zaloApi(
	method: "sendMessage" | "sendPhoto" | "getMe" | "getWebhookInfo",
	body: unknown = {},
): Promise<Record<string, unknown>> {
	const config = await providerConfig();
	if (!config.zalo?.bot_token) throw new HttpError(503, "Chưa cấu hình Zalo Bot.");
	const value = await providerJson(
		`https://bot-api.zaloplatforms.com/bot${config.zalo.bot_token}/${method}`,
		{
			method: "POST",
			headers: { "Content-Type": "application/json" },
			body: JSON.stringify(body),
		},
	);
	if (value.ok !== true) throw new HttpError(502, "Zalo chưa chấp nhận thao tác. Thử lại sau.");
	return object(value.result);
}
