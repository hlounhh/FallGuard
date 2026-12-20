import { env } from "cloudflare:workers";
import type { EmergencyContact } from "./phone";
import { field, HttpError, object, unseal } from "./security";

export async function emergencyContacts(account: string): Promise<EmergencyContact[]> {
	const ciphertext = await env.DB.prepare(
		"SELECT ciphertext FROM web_account_settings WHERE account_id=?1 AND kind='ui'",
	).bind(account).first<string>("ciphertext");
	if (!ciphertext) return [];
	const ui = await unseal<{ alerts?: { contacts?: unknown } }>(ciphertext, env.VAULT_KEY);
	const contacts = ui.alerts?.contacts ?? [];
	if (!Array.isArray(contacts) || contacts.length > 64)
		throw new HttpError(400, "Danh bạ khẩn cấp không hợp lệ.");
	return contacts.map((value) => {
		const contact = object(value);
		return { name: field(contact.name, 256), phone: field(contact.phone, 64) };
	});
}
