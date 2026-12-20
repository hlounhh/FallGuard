import { env } from "cloudflare:workers";
import {
	boundedJson,
	digest,
	field,
	HttpError,
	object,
	randomToken,
	response,
	seal,
	unseal,
} from "./security";
import { now } from "./providers";

const MAX_JPEG = 1024 * 1024;
type Photo = { jpeg: string; token: string };

export async function uploadPhoto(request: Request, account: string): Promise<Response> {
	const body = object(await boundedJson(request, 1536 * 1024));
	const incident = field(body.incident_id, 160),
		jpeg = field(body.jpeg, 1400000);
	if (!/^[A-Za-z0-9+/]+={0,2}$/.test(jpeg) || jpeg.length % 4 !== 0)
		throw new HttpError(400, "Ảnh JPEG không hợp lệ.");
	const bytes = Uint8Array.from(atob(jpeg), (c) => c.charCodeAt(0));
	if (
		bytes.length > MAX_JPEG ||
		bytes.length < 4 ||
		bytes[0] !== 255 ||
		bytes[1] !== 216 ||
		bytes.at(-2) !== 255 ||
		bytes.at(-1) !== 217
	)
		throw new HttpError(400, "Ảnh JPEG không hợp lệ hoặc quá lớn.");
	await env.DB.prepare("DELETE FROM account_alert_photos WHERE expires_at<=?1").bind(now()).run();
	const token = randomToken(),
		expires = now() + 900;
	await env.DB.prepare(
		"INSERT INTO account_alert_photos(account_id,incident_id,token_hash,ciphertext,expires_at) VALUES(?1,?2,?3,?4,?5) ON CONFLICT(account_id,incident_id) DO NOTHING",
	)
		.bind(
			account,
			incident,
			await digest(token),
			await seal({ jpeg, token }, env.VAULT_KEY),
			expires,
		)
		.run();
	const stored = await env.DB.prepare(
		"SELECT ciphertext,expires_at FROM account_alert_photos WHERE account_id=?1 AND incident_id=?2",
	)
		.bind(account, incident)
		.first<{ ciphertext: string; expires_at: number }>();
	if (!stored) throw new HttpError(503, "Chưa lưu được ảnh cảnh báo.");
	return response({
		photo_token: (await unseal<Photo>(stored.ciphertext, env.VAULT_KEY)).token,
		expires_at: stored.expires_at,
	});
}

export async function photoUrl(
	origin: string,
	account: string,
	incident: string,
	token: unknown,
): Promise<string | undefined> {
	if (token === undefined) return;
	if (typeof token !== "string" || !/^[a-f0-9]{64}$/.test(token))
		throw new HttpError(400, "Ảnh cảnh báo không hợp lệ.");
	const row = await env.DB.prepare(
		"SELECT incident_id FROM account_alert_photos WHERE token_hash=?1 AND account_id=?2 AND incident_id=?3 AND expires_at>?4",
	)
		.bind(await digest(token), account, incident, now())
		.first();
	if (!row) throw new HttpError(400, "Ảnh cảnh báo không thuộc tài khoản hoặc đã hết hạn.");
	return origin + "/media/alerts/" + token + ".jpg";
}

export async function servePhoto(request: Request): Promise<Response> {
	const match = /^\/media\/alerts\/([a-f0-9]{64})\.jpg$/.exec(new URL(request.url).pathname);
	if (!match) throw new HttpError(404, "Không có ảnh.");
	const row = await env.DB.prepare(
		"SELECT ciphertext FROM account_alert_photos WHERE token_hash=?1 AND expires_at>?2",
	)
		.bind(await digest(match[1]), now())
		.first<{ ciphertext: string }>();
	if (!row) throw new HttpError(404, "Ảnh đã hết hạn hoặc không tồn tại.");
	const photo = await unseal<Photo>(row.ciphertext, env.VAULT_KEY);
	const bytes = Uint8Array.from(atob(photo.jpeg), (c) => c.charCodeAt(0));
	return new Response(bytes, {
		headers: {
			"Content-Type": "image/jpeg",
			"Cache-Control": "private, no-store",
			"Referrer-Policy": "no-referrer",
			"X-Content-Type-Options": "nosniff",
			"X-Robots-Tag": "noindex, nofollow, noarchive",
		},
	});
}
