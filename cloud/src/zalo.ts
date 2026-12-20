import type { EmergencyContact } from "./phone";
import { emergencyContacts } from "./emergency-contacts";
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
import linkHtml from "./zalo-link.html?raw";
import { now, providerConfig, zaloApi } from "./providers";
import { photoUrl, uploadPhoto } from "./alert-photos";

function alertMessages(
	body: Record<string, unknown>,
	test: boolean,
	camera: string,
	time: string,
): string[] {
	const parts = [
		test
			? "FallGuard: TIN NHẮN THỬ — không có sự cố ngã."
			: `FallGuard: PHÁT HIỆN NGÃ\nCamera: ${camera}\nThời gian: ${time}\nVui lòng kiểm tra người được giám sát ngay.`,
	];
	const contacts = body.contacts === undefined ? [] : body.contacts;
	if (body.photo_missing === true) parts[0] += "\nẢnh camera chưa sẵn sàng.";
	if (!Array.isArray(contacts) || contacts.length > 64)
		throw new HttpError(400, "Danh bạ khẩn cấp không hợp lệ.");
	const lines = contacts.map((value) => {
		const contact = object(value);
		return (
			Array.from(field(contact.name, 256).replace(/[\r\n]+/g, " "))
				.slice(0, 48)
				.join("") +
			": " +
			field(contact.phone, 64).replace(/[\r\n]+/g, " ")
		);
	});
	if (lines.length) {
		parts[0] += "\n\nLiên hệ khẩn cấp:";
		for (const line of lines) {
			if (parts.at(-1)!.length + line.length + 1 > 1900) parts.push("Liên hệ khẩn cấp (tiếp):");
			parts[parts.length - 1] += "\n" + line;
		}
	} else {
		parts[0] += "\n\nLiên hệ khẩn cấp: Chưa thiết lập.";
	}
	return parts;
}

type Recipient = { chat_id: string; name: string };
export async function links(account = "owner") {
	const config = await providerConfig();
	const rows = await env.DB.prepare(
		"SELECT id,ciphertext,linked_at FROM account_zalo_recipients WHERE account_id=?1 ORDER BY linked_at",
	)
		.bind(account)
		.all<{ id: string; ciphertext: string; linked_at: number }>();
	return {
		configured: !!config.zalo?.bot_token,
		bot_url: config.zalo?.bot_url || null,
		recipients: await Promise.all(
			rows.results.map(async (r) => ({
				id: r.id,
				name: (await unseal<Recipient>(r.ciphertext, env.VAULT_KEY)).name,
				linked_at: r.linked_at,
			})),
		),
	};
}
export async function createPair(origin: string, account = "owner") {
	const config = await providerConfig();
	if (!config.zalo?.bot_token || !config.zalo.bot_url)
		throw new HttpError(503, "Chưa cấu hình link Zalo Bot.");
	const code = "FG-" + randomToken().slice(0, 12).toUpperCase(),
		expires_at = now() + 300;
	await env.DB.batch([
		env.DB.prepare("DELETE FROM zalo_pairings WHERE expires_at<?1").bind(now()),
		env.DB.prepare(
			"INSERT INTO zalo_pairings(code_hash,expires_at,account_id) VALUES(?1,?2,?3)",
		).bind(await digest(code), expires_at, account),
	]);
	return { code, expires_at, bot_url: config.zalo.bot_url, qr_url: origin + "/link/zalo#" + code };
}
export async function pairStatus(code: string, account = "owner") {
	const row = await env.DB.prepare(
		"SELECT expires_at,claimed_at FROM zalo_pairings WHERE code_hash=?1 AND account_id=?2",
	)
		.bind(await digest(code), account)
		.first<{ expires_at: number; claimed_at: number | null }>();
	return {
		state: !row
			? "expired"
			: row.claimed_at
				? "linked"
				: row.expires_at <= now()
					? "expired"
					: "pending",
		...(await links(account)),
	};
}
export async function receivePair(body: Record<string, unknown>) {
	if (body.event_name !== "message.text.received") return;
	if (!body.message || typeof body.message !== "object") return;
	const message = object(body.message);
	if (!message.from || !message.chat) return;
	const from = object(message.from),
		chat = object(message.chat);
	if (from.is_bot !== false || chat.chat_type !== "PRIVATE" || chat.id !== from.id) return;
	const text =
		typeof message.text === "string"
			? message.text
					.trim()
					.toUpperCase()
					.replace(/^(XÁC NHẬN|XAC NHAN)\s+/, "")
			: "";
	if (!/^FG-[A-F0-9]{12}$/.test(text)) return;
	const chat_id = field(chat.id, 256),
		id = await digest(chat_id);
	const window = Math.floor(now() / 60);
	const limit = await env.DB.prepare(
		"INSERT INTO callback_limits(id,count,expires_at) VALUES(?1,1,?2) ON CONFLICT(id) DO UPDATE SET count=count+1 RETURNING count",
	)
		.bind("zalo:" + id + ":" + window, now() + 120)
		.first<{ count: number }>();
	if (!limit || limit.count > 10) return;
	const name =
		typeof from.display_name === "string" ? from.display_name.slice(0, 120) : "Tài khoản Zalo";
	const hash = await digest(text);
	
	await env.DB.batch([
		env.DB.prepare(
			"INSERT INTO account_zalo_recipients(account_id,id,ciphertext,linked_at) SELECT account_id,?1,?2,?3 FROM zalo_pairings WHERE code_hash=?4 AND claimed_at IS NULL AND expires_at>?3 ON CONFLICT(account_id,id) DO UPDATE SET ciphertext=excluded.ciphertext,linked_at=excluded.linked_at",
		).bind(id, await seal({ chat_id, name }, env.VAULT_KEY), now(), hash),
		env.DB.prepare(
			"UPDATE zalo_pairings SET claimed_at=?1,recipient_hash=?2 WHERE code_hash=?3 AND claimed_at IS NULL AND expires_at>?1",
		).bind(now(), id, hash),
	]);
	const pairing = await env.DB.prepare(
		"SELECT account_id FROM zalo_pairings WHERE code_hash=?1 AND recipient_hash=?2 AND claimed_at IS NOT NULL",
	)
		.bind(hash, id)
		.first<{ account_id: string }>();
	return pairing?.account_id;
}
export async function alerts(
	body: Record<string, unknown>,
	test = false,
	desktop = false,
	account = "owner",
	origin = "",
	savedContacts?: EmergencyContact[],
	allowPhotoFallback = false,
) {
	const incident_id = test
		? field(body.incident_id ?? "test:" + crypto.randomUUID(), 160)
		: field(body.incident_id, 160);
	if (test && !incident_id.startsWith("test:"))
		throw new HttpError(400, "Mã tin thử không hợp lệ.");
	const camera = test ? "Thông báo thử" : field(body.camera, 160);
	const time = test ? "" : field(body.created_at, 80);
	const messages = alertMessages({ ...body, contacts: savedContacts ?? await emergencyContacts(account) }, test, camera, time);
	const photo = await photoUrl(origin, account, incident_id, body.photo_token);
	const rows = await env.DB.prepare(
		"SELECT id,ciphertext FROM account_zalo_recipients WHERE account_id=?1",
	)
		.bind(account)
		.all<{
			id: string;
			ciphertext: string;
		}>();
	let sent = 0,
		failed = 0,
		skipped = 0;
	const jobs: {
		incident_id: string;
		recipient_id: string;
		chat_id: string;
		text: string;
		extra_texts: string[];
		photo?: string;
	}[] = [];
	for (const row of rows.results) {
		const claimed = await env.DB.prepare(
			"INSERT INTO account_zalo_deliveries(incident_id,recipient_id,state,created_at,account_id) VALUES(?1,?2,'sending',?3,?4) ON CONFLICT DO NOTHING RETURNING incident_id",
		)
			.bind(incident_id, row.id, now(), account)
			.first();
		if (!claimed) {
			skipped++;
			continue;
		}
		const recipient = await unseal<Recipient>(row.ciphertext, env.VAULT_KEY);
		const text = messages[0],
			extra_texts = messages.slice(1);
		if (desktop) {
			jobs.push({
				incident_id,
				recipient_id: row.id,
				chat_id: recipient.chat_id,
				text,
				extra_texts,
				...(photo ? { photo } : {}),
			});
			continue;
		}
		try {
			let state = "sent";
			if (photo) {
				try {
					await zaloApi("sendPhoto", { chat_id: recipient.chat_id, photo, caption: text });
				} catch (error) {
					if (!allowPhotoFallback) throw error;
					await zaloApi("sendMessage", { chat_id: recipient.chat_id, text });
					state = "sent_without_photo";
				}
			} else {
				await zaloApi("sendMessage", { chat_id: recipient.chat_id, text });
			}
			for (const extra of extra_texts)
				await zaloApi("sendMessage", { chat_id: recipient.chat_id, text: extra });
			await env.DB.prepare(
				"UPDATE account_zalo_deliveries SET state=?4 WHERE incident_id=?1 AND recipient_id=?2 AND account_id=?3",
			)
				.bind(incident_id, row.id, account, state)
				.run();
			sent++;
		} catch {
			await env.DB.prepare(
				"UPDATE account_zalo_deliveries SET state='failed' WHERE incident_id=?1 AND recipient_id=?2 AND account_id=?3",
			)
				.bind(incident_id, row.id, account)
				.run();
			failed++;
		}
	}
	return desktop ? { jobs, skipped } : { sent, failed, skipped };
}
export async function routes(
	request: Request,
	url: URL,
	account = "owner",
): Promise<Response | null> {
	const path = url.pathname;
	if (path === "/api/zalo/media" && request.method === "POST") return uploadPhoto(request, account);
	if (path === "/api/zalo/delivery/prepare" && request.method === "POST") {
		const body = object(await boundedJson(request));
		return response(await alerts(body, body.test === true, true, account, url.origin));
	}
	if (path === "/api/zalo/delivery/complete" && request.method === "POST") {
		const body = object(await boundedJson(request));
		if (!["sent", "sent_without_photo", "failed"].includes(String(body.state)))
			throw new HttpError(400, "Trạng thái gửi chưa hợp lệ.");
		await env.DB.prepare(
			"UPDATE account_zalo_deliveries SET state=?1 WHERE incident_id=?2 AND recipient_id=?3 AND state='sending' AND account_id=?4",
		)
			.bind(body.state, field(body.incident_id, 160), field(body.recipient_id, 64), account)
			.run();
		return response({ ok: true });
	}
	if (path === "/api/zalo/links" && request.method === "GET") return response(await links(account));
	if (path === "/api/zalo/pair" && request.method === "POST")
		return response(await createPair(url.origin, account));
	if (path === "/api/zalo/pair" && request.method === "GET")
		return response(await pairStatus(field(url.searchParams.get("code"), 32), account));
	if (path === "/api/zalo/unlink" && request.method === "POST") {
		const id = field(object(await boundedJson(request)).id, 64);
		await env.DB.prepare("DELETE FROM account_zalo_recipients WHERE id=?1 AND account_id=?2")
			.bind(id, account)
			.run();
		return response({ state: "unlinked", ...(await links(account)) });
	}
	if (path === "/api/zalo/test" && request.method === "POST")
		return response(await alerts({}, true, false, account, url.origin));
	if (path === "/api/zalo/alerts" && request.method === "POST") {
		return response(
			await alerts(object(await boundedJson(request)), false, false, account, url.origin),
		);
	}
	return null;
}
export async function landing(): Promise<Response> {
	const config = await providerConfig();
	const bot = config.zalo?.bot_url;
	if (!bot) throw new HttpError(503, "Chưa có link bot.");
	const nonce = randomToken();
	return new Response(linkHtml.replaceAll("__BOT_URL__", bot).replaceAll("__NONCE__", nonce), {
		headers: {
			"Content-Type": "text/html; charset=utf-8",
			"Cache-Control": "no-store",
			"Referrer-Policy": "no-referrer",
			"Content-Security-Policy": `default-src 'none';style-src 'unsafe-inline';script-src 'nonce-${nonce}';base-uri 'none';frame-ancestors 'none';form-action 'none'`,
		},
	});
}
