export class HttpError extends Error {
	constructor(
		public status: number,
		message: string,
	) {
		super(message);
	}
}
export function randomToken(): string {
	return Array.from(crypto.getRandomValues(new Uint8Array(32)), (b) =>
		b.toString(16).padStart(2, "0"),
	).join("");
}
export async function digest(text: string): Promise<string> {
	return Array.from(
		new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text))),
		(b) => b.toString(16).padStart(2, "0"),
	).join("");
}
export async function sameSecret(actual: string, expected: string): Promise<boolean> {
	if (!expected || actual.length > 1024) return false;
	const key = await crypto.subtle.importKey(
		"raw",
		new TextEncoder().encode(expected),
		{ name: "HMAC", hash: "SHA-256" },
		false,
		["sign", "verify"],
	);
	const signature = await crypto.subtle.sign("HMAC", key, new TextEncoder().encode(actual));
	return crypto.subtle.verify("HMAC", key, signature, new TextEncoder().encode(expected));
}
function b64(bytes: Uint8Array): string {
	const chunks: string[] = [];
	for (let offset = 0; offset < bytes.length; offset += 32768)
		chunks.push(String.fromCharCode(...bytes.subarray(offset, offset + 32768)));
	return btoa(chunks.join(""));
}
function unb64(value: string): Uint8Array {
	return Uint8Array.from(atob(value), (c) => c.charCodeAt(0));
}
async function vaultKey(secret: string) {
	return crypto.subtle.importKey("raw", unb64(secret), "AES-GCM", false, ["encrypt", "decrypt"]);
}
export async function seal(value: unknown, secret: string): Promise<string> {
	const iv = crypto.getRandomValues(new Uint8Array(12));
	const bytes = new TextEncoder().encode(JSON.stringify(value));
	const encrypted = await crypto.subtle.encrypt(
		{ name: "AES-GCM", iv, additionalData: new TextEncoder().encode("fallguard:v1") },
		await vaultKey(secret),
		bytes,
	);
	return b64(iv) + "." + b64(new Uint8Array(encrypted));
}
export async function unseal<T>(value: string, secret: string): Promise<T> {
	const [iv, encrypted] = value.split(".");
	const plain = await crypto.subtle.decrypt(
		{ name: "AES-GCM", iv: unb64(iv), additionalData: new TextEncoder().encode("fallguard:v1") },
		await vaultKey(secret),
		unb64(encrypted),
	);
	return JSON.parse(new TextDecoder().decode(plain)) as T;
}
export async function boundedJson(request: Request | Response, limit = 65536): Promise<unknown> {
	if (Number(request.headers.get("Content-Length")) > limit)
		throw new HttpError(413, "Nội dung quá lớn.");
	if (!request.body) throw new HttpError(400, "Thiếu nội dung JSON.");
	const reader = request.body.getReader();
	const chunks: Uint8Array[] = [];
	let size = 0;
	try {
		while (true) {
			const { done, value } = await reader.read();
			if (done) break;
			size += value.byteLength;
			if (size > limit) throw new HttpError(413, "Nội dung quá lớn.");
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
	try {
		return JSON.parse(new TextDecoder().decode(bytes));
	} catch {
		throw new HttpError(400, "JSON không hợp lệ.");
	}
}
export function object(value: unknown): Record<string, unknown> {
	if (!value || typeof value !== "object" || Array.isArray(value))
		throw new HttpError(400, "Dữ liệu không hợp lệ.");
	return value as Record<string, unknown>;
}
export function field(value: unknown, max = 4096): string {
	if (typeof value !== "string" || !value.trim() || value.length > max)
		throw new HttpError(400, "Thông tin bắt buộc chưa hợp lệ.");
	return value.trim();
}
export function response(value: unknown, status = 200): Response {
	return Response.json(value, {
		status,
		headers: {
			"Cache-Control": "no-store",
			"X-Content-Type-Options": "nosniff",
			"Referrer-Policy": "no-referrer",
		},
	});
}
