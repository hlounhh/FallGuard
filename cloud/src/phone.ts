export type EmergencyContact = { name: string; phone: string };

export function normalizeE164Phone(raw: string): string | null {
	const cleaned = raw.trim().replace(/[\s().-]+/g, "");
	if (!cleaned) return null;
	if (cleaned.startsWith("+")) {
		let digits = cleaned.slice(1);
		if (digits.startsWith("840") && digits.length >= 11 && digits.length <= 13) {
			digits = "84" + digits.slice(3);
		}
		if (!/^[1-9]\d{7,14}$/.test(digits)) return null;
		return "+" + digits;
	}
	if (!/^\d{8,15}$/.test(cleaned)) return null;
	if (cleaned.startsWith("0")) {
		const digits = "84" + cleaned.slice(1);
		if (!/^84[1-9]\d{7,10}$/.test(digits)) return null;
		return "+" + digits;
	}
	let digits = cleaned;
	if (digits.startsWith("840") && digits.length >= 11 && digits.length <= 13) {
		digits = "84" + digits.slice(3);
	}
	if (!/^[1-9]\d{7,14}$/.test(digits)) return null;
	return "+" + digits;
}

export function maskPhoneNumber(phone: string): string {
	const digits = phone.replace(/\D+/g, "");
	if (digits.length <= 4) return "****";
	return "*".repeat(digits.length - 3) + digits.slice(-3);
}
