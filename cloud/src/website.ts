import { env } from "cloudflare:workers";
import { boundedJson, digest, field, HttpError, object, response, sameSecret, seal, unseal } from "./security";
import { createPair, routes as zalo } from "./zalo";
import qrCode from "qrcode-generator";
import { browserCamera, browserVideoAnalysis, refreshWebAiSettings, handoff, monitorStatus } from "./camera-relay";
import { voiceDeliveries, voiceStatus, voiceTest } from "./evoice";
import { smsDeliveries, smsProviderStatus, smsTest } from "./contiguity";

const COOKIE = "__Host-fg_web";
const PENDING_COOKIE = "__Host-fg_registration";
const KEY = /^FGK_[\w-]{43}$/;
const SESSION = /^FGS_[\w-]{43}$/;
const ACCOUNT = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const aiDefaults = {
	verify_seconds: 1.5, alert_on_lying: false, overlay_skeleton: true,
	overlay_bbox: true, overlay_confidence: false,
};
const uiDefaults = {
	quality: "balanced",
	alerts: { contacts: [] },
	notifications: { sound: true, notices: true },
};

type Identity = { account_id: string; key_hint: string; expires_at: string; key?: string; session?: string };

function sessionCookie(request: Request, name = COOKIE) {
	const value = request.headers.get("Cookie")?.split(";").map((part) => part.trim())
		.find((part) => part.startsWith(name + "="))?.slice(name.length + 1) ?? "";
	return SESSION.test(value) ? value : "";
}

function cookie(result: Response, name: string, token: string, seconds: number) {
	result.headers.append("Set-Cookie", `${name}=${token}; Path=/; Secure; HttpOnly; SameSite=${name === PENDING_COOKIE ? "Strict" : "Lax"}; Max-Age=${seconds}`);
	return result;
}

const lifetime = (account: ReturnType<typeof accountView>) =>
	Math.max(0, Math.floor((Date.parse(account.expires_at) - Date.now()) / 1000));

async function scopedSecret(purpose: "csrf" | "video", subject: string) {
	const encoder = new TextEncoder();
	const key = await crypto.subtle.importKey("raw", encoder.encode(env.VAULT_KEY),
		{ name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
	const bytes = new Uint8Array(await crypto.subtle.sign("HMAC", key, encoder.encode(`fallguard:web:${purpose}:v1:${subject}`)));
	return btoa(String.fromCharCode(...bytes));
}

const csrf = (session: string) => scopedSecret("csrf", session);

async function requireWrite(request: Request, url: URL, session?: string) {
	if (request.headers.get("Origin") !== url.origin || request.headers.get("Sec-Fetch-Site") === "cross-site")
		throw new HttpError(403, "Nguồn yêu cầu không hợp lệ.");
	if (session && !await sameSecret(request.headers.get("X-FG-CSRF") ?? "", await csrf(session)))
		throw new HttpError(403, "Phiên thao tác không hợp lệ.");
}

async function limit(request: Request, scope: string, ceiling: number, subject?: string) {
	const now = Math.floor(Date.now() / 1000);
	const bucket = [scope, Math.floor(now / 600), await digest(env.VAULT_KEY + ":" + (subject ?? request.headers.get("CF-Connecting-IP") ?? "local"))].join(":");
	const hit = await env.DB.prepare(
		"INSERT INTO web_rate_limits(bucket,expires_at) VALUES(?1,?2) ON CONFLICT(bucket) DO UPDATE SET hits=hits+1 RETURNING hits",
	).bind(bucket, now + 1200).first<number>("hits");
	if (hit === 1) await env.DB.prepare("DELETE FROM web_rate_limits WHERE expires_at < ?1").bind(now).run();
	if (!hit || hit > ceiling) throw new HttpError(429, "Bạn thao tác quá nhiều lần. Hãy thử lại sau.");
}

async function identity(action: string, input: { key?: string; session?: string }) {
	let result: Response;
	try {
		result = await fetch(env.IDENTITY_URL, {
			method: "POST",
			headers: { "Content-Type": "application/json" },
			body: JSON.stringify({ action, ...input }),
			redirect: "manual",
			signal: AbortSignal.timeout(9500),
		});
	} catch (error) {
		console.error("web_identity_unreachable", error instanceof Error ? error.name : "unknown");
		throw new HttpError(503, "Dịch vụ đăng nhập tạm thời chưa sẵn sàng.");
	}
	if (result.status === 429) throw new HttpError(429, "Bạn thử quá nhiều lần. Hãy đợi 10 phút.");
	if (result.status === 401) throw new HttpError(401, "Access Key không đúng hoặc đã bị thu hồi.");
	if (!result.ok) {
		console.error("web_identity_failed", result.status);
		throw new HttpError(503, "Dịch vụ đăng nhập tạm thời chưa sẵn sàng.");
	}
	return result.json<Identity>();
}

function accountView(data: Identity) {
	if (!ACCOUNT.test(data.account_id) || typeof data.key_hint !== "string" || !(Date.parse(data.expires_at) > Date.now())) {
		throw new HttpError(502, "Phản hồi xác thực không hợp lệ.");
	}
	return { account_id: data.account_id, key_hint: data.key_hint, expires_at: data.expires_at };
}

const isSessionActive = (session: string) =>
	identity("session", { session }).then(() => true, (error) => {
		if (error instanceof HttpError && error.status === 401) return false;
		throw error;
	});

async function authenticate(request: Request, url: URL, action: string) {
	const session = sessionCookie(request);
	if (action === "session" && request.method === "GET") {
		if (!session) throw new HttpError(401, "Vui lòng đăng nhập.");
		try {
			const account = accountView(await identity(action, { session }));
			return cookie(response({ ...account, csrf: await csrf(session) }), COOKIE, session, lifetime(account));
		} catch (error) {
			if (error instanceof HttpError && error.status === 401) {
				return cookie(response({ error: error.message }, 401), COOKIE, "", 0);
			}
			throw error;
		}
	}
	if (request.method !== "POST") throw new HttpError(405, "Phương thức không hợp lệ.");
	if (action === "login" || action === "register") {
		await requireWrite(request, url);
		
		if (session && await isSessionActive(session)) {
			throw new HttpError(409, "Hãy đăng xuất trước khi đổi tài khoản.");
		}
		await limit(request, action, action === "register" ? 4 : 15);
		const key = action === "login" ? object(await boundedJson(request, 1024)).key : undefined;
		if (action === "login" && (typeof key !== "string" || !KEY.test(key)))
			throw new HttpError(401, "Access Key không đúng hoặc đã bị thu hồi.");
		const data = await identity(action, typeof key === "string" ? { key } : {});
		const account = accountView(data);
		const token = data.session ?? "";
		if (!SESSION.test(token) || (action === "register" && !KEY.test(data.key ?? "")))
			throw new HttpError(502, "Phản hồi xác thực không hợp lệ.");
		const registration = action === "register";
		const result = response({ ...account, csrf: await csrf(token), ...(registration ? { key: data.key } : {}) });
		return registration
			? cookie(cookie(result, PENDING_COOKIE, token, 900), COOKIE, "", 0)
			: cookie(cookie(result, COOKIE, token, lifetime(account)), PENDING_COOKIE, "", 0);
	}
	if (action === "activate") {
		const pending = sessionCookie(request, PENDING_COOKIE);
		if (!pending) throw new HttpError(401, "Hãy đăng nhập bằng Access Key đã lưu.");
		if (session && await isSessionActive(session))
			throw new HttpError(409, "Hãy đăng xuất trước khi đổi tài khoản.");
		await requireWrite(request, url, pending);
		if (object(await boundedJson(request, 128)).saved !== true)
			throw new HttpError(400, "Xác nhận đã lưu Access Key để tiếp tục.");
		const account = accountView(await identity("session", { session: pending }));
		const result = cookie(response({ ok: true }), COOKIE, pending, lifetime(account));
		return cookie(result, PENDING_COOKIE, "", 0);
	}
	if (action === "logout" || action === "revoke") {
		if (!session) throw new HttpError(401, "Vui lòng đăng nhập.");
		await requireWrite(request, url, session);
		await identity(action, { session });
		return cookie(cookie(response({ ok: true }), COOKIE, "", 0), PENDING_COOKIE, "", 0);
	}
	throw new HttpError(404, "Không tìm thấy endpoint.");
}

function bool(value: unknown): boolean {
	if (typeof value !== "boolean") throw new HttpError(400, "Cài đặt chưa hợp lệ.");
	return value;
}

function settings(kind: string, input: Record<string, unknown>) {
	if (kind === "ai") {
		const seconds = input.verify_seconds;
		if (typeof seconds !== "number" || seconds < 0 || seconds > 2.5)
			throw new HttpError(400, "Chọn thời gian xác nhận từ 0 đến 2,5 giây.");
		return {
			verify_seconds: Math.round(seconds * 10) / 10, alert_on_lying: bool(input.alert_on_lying),
			overlay_skeleton: bool(input.overlay_skeleton), overlay_bbox: bool(input.overlay_bbox),
			overlay_confidence: bool(input.overlay_confidence),
		};
	}
	const contacts = object(input.alerts).contacts;
	const notifications = object(input.notifications);
	if (!["low", "balanced", "high"].includes(String(input.quality)) || !Array.isArray(contacts) || contacts.length > 64)
		throw new HttpError(400, "Cài đặt chất lượng hoặc danh bạ chưa hợp lệ.");
	return {
		quality: input.quality,
		alerts: { contacts: contacts.map((value) => {
			const { name, phone } = object(value);
			if (typeof name !== "string" || !name.trim() || name.length > 256 ||
				typeof phone !== "string" || !phone.trim() || phone.length > 64)
				throw new HttpError(400, "Tên hoặc số điện thoại liên hệ chưa hợp lệ.");
			return { name: name.trim(), phone: phone.trim() };
		}) },
		notifications: { sound: bool(notifications.sound), notices: bool(notifications.notices) },
	};
}

async function accountSettings(request: Request, account: string, kind: "ui" | "ai") {
	let value: unknown;
	let stored = true;
	if (request.method === "GET") {
		const row = await env.DB.prepare("SELECT ciphertext FROM web_account_settings WHERE account_id=?1 AND kind=?2")
			.bind(account, kind).first<string>("ciphertext");
		stored = row !== null;
		value = row ? await unseal(row, env.VAULT_KEY) : kind === "ai" ? aiDefaults : uiDefaults;
	} else if (request.method === "PUT") {
		value = settings(kind, object(await boundedJson(request, 65536)));
		await env.DB.prepare(
			"INSERT INTO web_account_settings(account_id,kind,ciphertext) VALUES(?1,?2,?3) ON CONFLICT(account_id,kind) DO UPDATE SET ciphertext=excluded.ciphertext",
		).bind(account, kind, await seal(value, env.VAULT_KEY)).run();
		if (kind === "ai") await refreshWebAiSettings(account).catch(() => {});
	} else throw new HttpError(405, "Phương thức không hợp lệ.");
	const result = response(kind === "ai" ? { settings: value } : value);
	result.headers.set("X-FG-Settings-Saved", stored ? "1" : "0");
	return result;
}

async function sharedCameras(request: Request, account: string) {
	if (request.method === "GET") {
		const row = await env.DB.prepare("SELECT ciphertext FROM account_shared_cameras WHERE account_id=?1")
			.bind(account)
			.first<string>("ciphertext");
		const stored = row !== null;
		const value = row ? await unseal<{ cameras: unknown[] }>(row, env.VAULT_KEY) : { cameras: [] };
		const result = response(value);
		result.headers.set("X-FG-Cameras-Saved", stored ? "1" : "0");
		return result;
	}
	if (request.method === "PUT") {
		const input = object(await boundedJson(request, 65536));
		if (!Array.isArray(input.cameras) || input.cameras.length > 32) {
			throw new HttpError(400, "Danh sách camera đồng bộ chưa hợp lệ.");
		}
		const cameras = input.cameras.map((entry) => {
			const cam = object(entry);
			const host = field(cam.host, 128);
			const name = field(cam.name, 120);
			const role = typeof cam.role === "string" && cam.role.trim() ? field(cam.role, 32) : "secondary";
			const opt = (v: unknown, max: number) =>
				typeof v === "string" && v.trim() ? field(v, max) : undefined;
			return {
				host,
				name,
				role,
				...(opt(cam.user, 128) ? { user: opt(cam.user, 128) } : {}),
				...(typeof cam.pass === "string" && cam.pass.length > 0 && cam.pass.length <= 256
					? { pass: cam.pass }
					: {}),
				...(opt(cam.stream_path, 256) ? { stream_path: opt(cam.stream_path, 256) } : {}),
				...(opt(cam.bridge_id, 64) ? { bridge_id: opt(cam.bridge_id, 64) } : {}),
			};
		});
		const payload = { cameras };
		await env.DB.prepare(
			"INSERT INTO account_shared_cameras(account_id,ciphertext,updated_at) VALUES(?1,?2,?3) ON CONFLICT(account_id) DO UPDATE SET ciphertext=excluded.ciphertext,updated_at=excluded.updated_at",
		)
			.bind(account, await seal(payload, env.VAULT_KEY), Math.floor(Date.now() / 1000))
			.run();
		const result = response(payload);
		result.headers.set("X-FG-Cameras-Saved", "1");
		return result;
	}
	throw new HttpError(405, "Phương thức không hợp lệ.");
}

type StoredIncident = { camera: string; host?: string; observation?: string; event_id?: string };

async function listSharedIncidents(account: string, includeResolved: boolean) {
	const sql = includeResolved
		? "SELECT id,created_at,resolved_at,ciphertext FROM account_shared_incidents WHERE account_id=?1 ORDER BY created_at DESC,id DESC LIMIT 100"
		: "SELECT id,created_at,resolved_at,ciphertext FROM account_shared_incidents WHERE account_id=?1 AND resolved_at IS NULL ORDER BY created_at DESC,id DESC LIMIT 50";
	const rows = await env.DB.prepare(sql)
		.bind(account)
		.all<{ id: string; created_at: number; resolved_at: number | null; ciphertext: string }>();
	return Promise.all(
		rows.results.map(async (row) => {
			const payload = await unseal<StoredIncident>(row.ciphertext, env.VAULT_KEY);
			return {
				id: row.id,
				event_id: payload.event_id || row.id,
				created_at: new Date(row.created_at * 1000).toISOString(),
				resolved_at: row.resolved_at === null ? null : new Date(row.resolved_at * 1000).toISOString(),
				camera: payload.camera,
				...(payload.host ? { host: payload.host } : {}),
				observation: payload.observation || "fall_detected",
			};
		}),
	);
}

async function resolveSharedIncident(account: string, id: string) {
	const now = Math.floor(Date.now() / 1000);
	await env.DB.prepare(
		"UPDATE account_shared_incidents SET resolved_at=COALESCE(resolved_at,?1), updated_at=?1 WHERE account_id=?2 AND id=?3",
	)
		.bind(now, account, id)
		.run();
	return response({ ok: true });
}

async function sharedIncidents(request: Request, account: string, path: string) {
	if (path === "/api/shared-incidents" && request.method === "GET") {
		return response({ incidents: await listSharedIncidents(account, true) });
	}
	if (path === "/api/shared-incidents" && request.method === "POST") {
		const input = object(await boundedJson(request, 65536));
		if (!Array.isArray(input.incidents) || input.incidents.length > 50) {
			throw new HttpError(400, "Danh sách cảnh báo đồng bộ chưa hợp lệ.");
		}
		const now = Math.floor(Date.now() / 1000);
		const stmts = [];
		for (const raw of input.incidents) {
			const item = object(raw);
			const id = field(item.id, 160);
			const parsedCreated = typeof item.created_at === "string" ? Math.floor(Date.parse(item.created_at) / 1000) : now;
			const createdAt = Number.isFinite(parsedCreated) && parsedCreated > 0 ? parsedCreated : now;
			const parsedResolved = typeof item.resolved_at === "string" && item.resolved_at.trim()
				? Math.floor(Date.parse(item.resolved_at) / 1000)
				: null;
			const resolvedAt = parsedResolved !== null && Number.isFinite(parsedResolved) && parsedResolved > 0 ? parsedResolved : null;
			const camera = typeof item.camera === "string" && item.camera.trim() ? field(item.camera, 120) : "Camera";
			const host = typeof item.host === "string" && item.host.trim() ? field(item.host, 128) : undefined;
			const observation = typeof item.observation === "string" && item.observation.trim() ? field(item.observation, 64) : "fall_detected";
			const event_id = typeof item.event_id === "string" && item.event_id.trim() ? field(item.event_id, 160) : id;
			const ciphertext = await seal({ camera, ...(host ? { host } : {}), observation, event_id }, env.VAULT_KEY);
			stmts.push(
				env.DB.prepare(
					"INSERT INTO account_shared_incidents(account_id,id,created_at,resolved_at,ciphertext,updated_at) VALUES(?1,?2,?3,?4,?5,?6) " +
					"ON CONFLICT(account_id,id) DO UPDATE SET resolved_at=COALESCE(account_shared_incidents.resolved_at,excluded.resolved_at), updated_at=MAX(account_shared_incidents.updated_at,excluded.updated_at)",
				).bind(account, id, createdAt, resolvedAt, ciphertext, now),
			);
		}
		if (stmts.length) await env.DB.batch(stmts);
		return response({ ok: true });
	}
	if (path === "/api/shared-incidents/resolve" && request.method === "POST") {
		const input = object(await boundedJson(request, 2048));
		return resolveSharedIncident(account, field(input.id, 160));
	}
	throw new HttpError(405, "Phương thức không hợp lệ.");
}

async function webIncidents(account: string) {
	return response(await listSharedIncidents(account, false));
}

async function html(request: Request, url: URL) {
	if (request.method !== "GET" && request.method !== "HEAD") return new Response(null, { status: 405 });
	if (url.pathname === "/" && !sessionCookie(request)) return Response.redirect(new URL("/auth", url).href, 302);
	const result = await env.ASSETS.fetch(new Request(new URL(url.pathname === "/" ? "/" : "/auth", url), { method: request.method }));
	const headers = new Headers(result.headers);
	headers.set("Cache-Control", "private, no-store");
	headers.set("Content-Security-Policy", "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' blob: data:; font-src 'self'; media-src 'self' blob:; connect-src 'self' " +
		(url.protocol === "https:" ? "wss://" : "ws://") + url.host + "; base-uri 'none'; frame-ancestors 'none'; form-action 'self'; manifest-src 'self'");
	headers.set("Permissions-Policy", "camera=(self), microphone=(), geolocation=()");
	headers.set("Referrer-Policy", "no-referrer");
	headers.set("X-Content-Type-Options", "nosniff");
	return new Response(result.body, { status: result.status, headers });
}

export async function website(request: Request, url: URL): Promise<Response | null> {
	const path = url.pathname;
	if (path === "/" || path === "/auth" || path === "/auth.html") return html(request, url);
	if (path.startsWith("/api/auth/")) return authenticate(request, url, path.slice(10));
	if (path === "/api/shared-monitor" || path === "/api/shared-settings/ui" || path === "/api/shared-settings/ai" || path === "/api/shared-cameras" || path === "/api/shared-incidents" || path === "/api/shared-incidents/resolve") {
		const session = request.headers.get("Authorization")?.replace(/^Bearer /, "") ?? "";
		if (request.headers.has("Origin") || !SESSION.test(session) || !request.headers.get("Authorization")?.startsWith("Bearer "))
			throw new HttpError(401, "Thiếu phiên xác thực.");
		const account = accountView(await identity("session", {session})).account_id;
		if (path === "/api/shared-monitor") {
			if (request.method !== "POST") throw new HttpError(405, "Phương thức không hợp lệ.");
			const { enabled } = object(await boundedJson(request, 128));
			if (typeof enabled !== "boolean") throw new HttpError(400, "Trạng thái không hợp lệ.");
			return handoff(account, session, url.origin, enabled);
		}
		if (path === "/api/shared-cameras") return sharedCameras(request, account);
		if (path === "/api/shared-incidents" || path === "/api/shared-incidents/resolve") return sharedIncidents(request, account, path);
		return accountSettings(request, account, path.endsWith("/ui") ? "ui" : "ai");
	}
	const integration = /^\/api\/integrations\/zalo\/(links|pair|unlink|test)$/.exec(path)?.[1];
	const voiceIntegration = /^\/api\/integrations\/(?:voice|twilio)\/(status|calls|test)$/.exec(path)?.[1];
	const smsIntegration = /^\/api\/integrations\/sms\/(status|messages|test)$/.exec(path)?.[1];
	const camera = path === "/api/web-cameras" || path.startsWith("/api/web-cameras/");
	const videoAnalysis = path === "/api/web-video-analysis";
	if (!camera && !videoAnalysis && !integration && !voiceIntegration && !smsIntegration && !["/api/ui-settings", "/api/ai-settings", "/api/web-monitor", "/api/web-video-key", "/api/web-incidents", "/api/web-incidents/resolve"].includes(path))
		return null;
	const session = sessionCookie(request);
	if (!session) throw new HttpError(401, "Vui lòng đăng nhập.");
	if (request.method !== "GET") await requireWrite(request, url, session);
	const account = accountView(await identity("session", { session })).account_id;
	if (path === "/api/web-monitor") {
		if (request.method === "GET") return monitorStatus(account);
		if (request.method !== "POST") throw new HttpError(405, "Phương thức không hợp lệ.");
		const {enabled} = object(await boundedJson(request,128));
		if (typeof enabled !== "boolean") throw new HttpError(400, "Trạng thái không hợp lệ.");
		return handoff(account,session,url.origin,enabled);
	}
	if (camera) return browserCamera(request, url, session, account);
	if (videoAnalysis) return browserVideoAnalysis(request, url, account);
	if (voiceIntegration) {
		if (voiceIntegration === "status" && request.method === "GET") {
			return response(voiceStatus());
		}
		if (voiceIntegration === "calls" && request.method === "GET") {
			return response({ calls: await voiceDeliveries(account, url.searchParams.get("incident_id")) });
		}
		if (voiceIntegration === "test" && request.method === "POST") {
			await limit(request, "voice-test", 5, account);
			return response(await voiceTest(object(await boundedJson(request, 8192)), account));
		}
	}
	if (smsIntegration) {
		if (smsIntegration === "status" && request.method === "GET") {
			return response(await smsProviderStatus(url.origin));
		}
		if (smsIntegration === "messages" && request.method === "GET") {
			return response({
				messages: await smsDeliveries(
					account,
					url.searchParams.get("incident_id"),
					url.searchParams.get("refresh") === "1",
				),
			});
		}
		if (smsIntegration === "test" && request.method === "POST") {
			await limit(request, "sms-test", 5, account);
			return response(await smsTest(object(await boundedJson(request, 8192)), account, url.origin));
		}
	}
	if (integration) {
		if (request.method === "POST") await limit(request, "zalo-" + integration, integration === "test" ? 5 : 20, account);
		if (integration === "pair" && request.method === "POST") {
			const pair = await createPair(url.origin, account);
			const qr = qrCode(0, "M");
			qr.addData(pair.qr_url);
			qr.make();
			const qr_matrix = Array.from({ length: qr.getModuleCount() }, (_, row) =>
				Array.from({ length: qr.getModuleCount() }, (_, column) => qr.isDark(row, column) ? "1" : "0").join(""));
			return response({ ...pair, qr_matrix });
		}
		const target = new URL("/api/zalo/" + integration + url.search, url);
		return await zalo(request, target, account) ?? response({ error: "Phương thức không hợp lệ." }, 405);
	}
	if (path === "/api/ui-settings") return accountSettings(request, account, "ui");
	if (path === "/api/ai-settings") return accountSettings(request, account, "ai");
	if (path === "/api/web-video-key" && request.method === "POST") return response({ key: await scopedSecret("video", account) });
	if (path === "/api/web-incidents" && request.method === "GET") return webIncidents(account);
	if (path === "/api/web-incidents/resolve" && request.method === "POST") {
		const input = object(await boundedJson(request, 2048));
		return resolveSharedIncident(account, field(input.id, 160));
	}
	throw new HttpError(405, "Phương thức không hợp lệ.");
}
