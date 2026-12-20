import { triggerFallSms } from "./contiguity";
import { triggerFallCalls } from "./evoice";
import { uploadPhoto } from "./alert-photos";
import { emergencyContacts } from "./emergency-contacts";
import { field, HttpError } from "./security";
import { alerts as zaloAlerts } from "./zalo";

export const VIDEO_ID = /^(?:[a-f0-9]{32}|[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})$/;
export const VIDEO_ALERT_BODY_LIMIT = 1536 * 1024;

export async function sendVideoFall(body: Record<string, unknown>, account: string, origin: string) {
	const videoId = field(body.video_id, 36);
	const title = field(body.title, 240).replace(/[\r\n]+/g, " ").slice(0, 160);
	const { event, at } = body;
	if (!VIDEO_ID.test(videoId) || typeof event !== "number" || !Number.isSafeInteger(event) ||
		event < 1 || typeof at !== "number" || !Number.isFinite(at) || at < 0 || at > 604800)
		throw new HttpError(400, "Dữ liệu cảnh báo video không hợp lệ.");
	const incidentId = `video:${videoId.replaceAll("-", "")}:${event}`;
	const contacts = await emergencyContacts(account);
	const sendZalo = async () => {
		let photoToken: string | undefined;
		if (typeof body.jpeg === "string") {
			try {
				const request = new Request("https://relay.internal/video-photo", {
					method: "POST", body: JSON.stringify({ incident_id: incidentId, jpeg: body.jpeg }),
				});
				const result = await uploadPhoto(request, account);
				photoToken = (await result.json<{photo_token: string}>()).photo_token;
			} catch {    }
		}
		return zaloAlerts({
			incident_id: incidentId,
			camera: title,
			created_at: new Date().toLocaleString("vi-VN", { timeZone: "Asia/Ho_Chi_Minh" }),
			photo_token: photoToken,
		}, false, false, account, origin, contacts, true);
	};
	const [zalo, sms, voice] = await Promise.allSettled([
		sendZalo(),
		triggerFallSms({ account, incidentId, contacts, origin }),
		triggerFallCalls({ account, incidentId, contacts }),
	]);
	if (zalo.status === "rejected" || sms.status === "rejected" || voice.status === "rejected")
		throw new HttpError(502, "Chưa xử lý xong cảnh báo video.");
	return { zalo: zalo.value, sms: sms.value, voice: voice.value };
}
