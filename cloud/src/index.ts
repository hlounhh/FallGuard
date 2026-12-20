import { env } from "cloudflare:workers";
import { landing, receivePair, routes as zaloRoutes } from "./zalo";
import { servePhoto } from "./alert-photos";
import { website } from "./website";
import { connectBridge, connectWebGpu, webGpuStatus } from "./camera-relay";
export { CameraRelay } from "./camera-relay";
import { voiceAlerts, voiceDeliveries, voiceStatus, voiceTest } from "./evoice";
import { contiguityWebhook, smsAlerts, smsDeliveries, smsProviderStatus, smsTest } from "./contiguity";
import { sendVideoFall, VIDEO_ALERT_BODY_LIMIT } from "./video-alerts";
import {
	HttpError,
	boundedJson,
	digest,
	field,
	object,
	response,
	sameSecret,
	seal,
	unseal,
} from "./security";
import {
	now,
	providerConfig,
	registerZalo,
	validateConfig,
} from "./providers";

async function requireOwner(request: Request) {
	const token = request.headers.get("Authorization")?.replace(/^Bearer /, "") || "";
	if (!(await sameSecret(token, env.APP_TOKEN)))
		throw new HttpError(401, "Thiếu hoặc sai thông tin kết nối FallGuard.");
}
async function status(origin: string, _account = "owner") {
	const config = await providerConfig();
	return {
		connected: true,
		service: "fallguard",
		callback_url: null,
		webhook_url: origin + "/webhooks/zalo",
		imou: { configured:false, authorized:false, authorization_url:null, message:"" },
		zalo: { configured: !!config.zalo?.bot_token, receiver_ready: true },
		voice: voiceStatus(),
		sms: await smsProviderStatus(origin),
	};
}
async function webhook(request: Request): Promise<Response> {
	if (
		!(await sameSecret(
			request.headers.get("X-Bot-Api-Secret-Token") || "",
			env.ZALO_WEBHOOK_SECRET,
		))
	)
		throw new HttpError(403, "Webhook không hợp lệ.");
	const body = object(await boundedJson(request));
	const name = field(body.event_name, 128),
		message = body.message ? object(body.message) : {};
	const id =
		name +
		":" +
		(typeof message.message_id === "string"
			? field(message.message_id, 256)
			: await digest(JSON.stringify(body)));
	const eventAccount = (await receivePair(body)) || "owner";
	await env.DB.prepare(
		"INSERT INTO webhook_events(id,event_name,ciphertext,received_at,account_id) VALUES(?1,?2,?3,?4,?5) ON CONFLICT(id) DO NOTHING",
	)
		.bind(id, name, await seal(body, env.VAULT_KEY), now(), eventAccount)
		.run();
	return response({ ok: true });
}
async function handle(request: Request): Promise<Response> {
	const url = new URL(request.url),
		path = url.pathname;
	if (path === "/api/bridge-agent") return connectBridge(request);
	if (path === "/api/web-gpu-agent") return connectWebGpu(request);
	const web = await website(request, url);
	if (web) return web;
	if (request.method === "GET" && path === "/health") {
		await env.DB.prepare("SELECT 1").first();
		return response({ service: "fallguard", ok: true, version: 1 });
	}
	if (path.startsWith("/oauth/imou/") || path.startsWith("/api/imou/")) return response({error:"camera_link_retired"},410);
	if (path === "/webhooks/zalo" && request.method === "POST") return webhook(request);
	if (path.startsWith("/webhooks/twilio/")) return response({ error: "twilio_retired" }, 410);
	if (path === "/webhooks/contiguity") return contiguityWebhook(request);
	if (path === "/link/zalo" && request.method === "GET") return landing();
	if (path.startsWith("/media/alerts/") && request.method === "GET") return servePhoto(request);
	if (!path.startsWith("/api/")) throw new HttpError(404, "Không tìm thấy endpoint.");
	await requireOwner(request);
	const scope = request.headers.get("X-FallGuard-Account");
	const voicePath = /^\/api\/(?:voice|twilio)\/(alerts|calls|test)$/.exec(path)?.[1];
	if ((voicePath === "alerts" || ["/api/sms/alerts", "/api/zalo/alerts", "/api/zalo/delivery/prepare", "/api/video-falls"].includes(path))
		&& (!scope || scope === "owner"))
		throw new HttpError(403, "Thiếu tài khoản nhận cảnh báo.");
	const account = scope || "owner";
	if (
		account !== "owner" &&
		!/^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/.test(account)
	)
		throw new HttpError(400, "Invalid account scope");
	if (path === "/api/accounts/adopt" && request.method === "POST") {
		if (account !== "owner") throw new HttpError(403, "Operator only");
		const id = field(object(await boundedJson(request)).account_id, 36);
		if (!/^[a-f0-9-]{36}$/.test(id)) throw new HttpError(400, "Invalid account");
		await env.DB.batch([
			env.DB.prepare(
				"INSERT INTO account_zalo_recipients(account_id,id,ciphertext,linked_at) SELECT ?1,id,ciphertext,linked_at FROM zalo_recipients WHERE NOT EXISTS(SELECT 1 FROM account_adoptions) ON CONFLICT DO NOTHING",
			).bind(id),
			env.DB.prepare(
				"INSERT INTO account_imou_session(id,ciphertext,expires_at) SELECT ?1,ciphertext,expires_at FROM imou_session WHERE NOT EXISTS(SELECT 1 FROM account_adoptions) ON CONFLICT DO NOTHING",
			).bind(id),
			env.DB.prepare(
				"INSERT INTO account_adoptions(account_id,adopted_at) SELECT ?1,?2 WHERE NOT EXISTS(SELECT 1 FROM account_adoptions)",
			).bind(id, now()),
		]);
		return response({ ok: true });
	}
	const zaloResponse = await zaloRoutes(request, url, account);
	if (zaloResponse) return zaloResponse;
	if (path === "/api/web-gpu-status" && request.method === "GET") return webGpuStatus();
	if (voicePath === "alerts" && request.method === "POST")
		return response(await voiceAlerts(object(await boundedJson(request)), account));
	if (voicePath === "test" && request.method === "POST")
		return response(await voiceTest(object(await boundedJson(request)), account));
	if (voicePath === "calls" && request.method === "GET")
		return response({ calls: await voiceDeliveries(account, url.searchParams.get("incident_id")) });
	if (path === "/api/sms/alerts" && request.method === "POST")
		return response(await smsAlerts(object(await boundedJson(request)), account, url.origin));
	if (path === "/api/video-falls" && request.method === "POST")
		return response(await sendVideoFall(object(await boundedJson(request, VIDEO_ALERT_BODY_LIMIT)), account, url.origin));
	if (path === "/api/sms/test" && request.method === "POST")
		return response(await smsTest(object(await boundedJson(request)), account, url.origin));
	if (path === "/api/sms/messages" && request.method === "GET")
		return response({
			messages: await smsDeliveries(
				account,
				url.searchParams.get("incident_id"),
				url.searchParams.get("refresh") === "1",
			),
		});
	if (path === "/api/status" && request.method === "GET")
		return response(await status(url.origin, account));
	if (path === "/api/config" && request.method === "PUT") {
		if (account !== "owner") throw new HttpError(403, "Operator only");
		const existing = (await providerConfig()) as Record<string, unknown>;
		delete existing.stringee;
		const config = {
			...existing,
			...validateConfig(await boundedJson(request, 16384)),
		};
		await env.DB.prepare(
			"INSERT INTO provider_config(id,ciphertext,updated_at) VALUES('owner',?1,?2) ON CONFLICT(id) DO UPDATE SET ciphertext=excluded.ciphertext,updated_at=excluded.updated_at",
		)
			.bind(await seal(config, env.VAULT_KEY), now())
			.run();
		return response(await status(url.origin, account));
	}
	if (path === "/api/zalo/register" && request.method === "POST")
		return response(await registerZalo(await providerConfig(), url.origin));
	if (path === "/api/events" && request.method === "GET") {
		const after = Number(url.searchParams.get("after") || 0);
		if (!Number.isSafeInteger(after) || after < 0) throw new HttpError(400, "Cursor chưa hợp lệ.");
		const rows = await env.DB.prepare(
			"SELECT seq,event_name,ciphertext,received_at FROM webhook_events WHERE seq>?1 AND account_id=?2 ORDER BY seq LIMIT 100",
		)
			.bind(after, account)
			.all<{ seq: number; event_name: string; ciphertext: string; received_at: number }>();
		const events = await Promise.all(
			rows.results.map(async (row) => ({
				cursor: row.seq,
				event_name: row.event_name,
				received_at: row.received_at,
				payload: await unseal(row.ciphertext, env.VAULT_KEY),
			})),
		);
		return response({ events, cursor: events.at(-1)?.cursor || after });
	}
	throw new HttpError(404, "Không tìm thấy endpoint.");
}
export default {
	async fetch(request: Request, _bindings?: unknown, _ctx?: ExecutionContext): Promise<Response> {
		try {
			return await handle(request);
		} catch (error) {
			const status = error instanceof HttpError ? error.status : 500;
			console.error(
				JSON.stringify({
					event: "request_failed",
					status,
					path: new URL(request.url).pathname.startsWith("/media/alerts/")
						? "/media/alerts/:photo"
						: new URL(request.url).pathname,
				}),
			);
			return response(
				{ error: error instanceof HttpError ? error.message : "Dịch vụ tạm thời chưa sẵn sàng." },
				status,
			);
		}
	},
} satisfies ExportedHandler;
