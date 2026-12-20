import { bindings, defineConfig, exports } from "cf/config";
import * as entrypoint from "./src/index.ts" with { type: "cf-worker" };

export default defineConfig({
	accountId: "46d575dbe1c9d571cf6d4e665c05b809",
	worker: {
		name: "fallguard",
		compatibilityDate: "2026-11-17",
		entrypoint,
		workersDev: true,
		previewUrls: false,
		assets: { htmlHandling: "drop-trailing-slash", runWorkerFirst: ["/", "/auth", "/auth.html"] },
		exports: { CameraRelay: exports.durableObject({ storage: "sqlite" }) },
		observability: {
			enabled: true,
			redactQueryString: true,
			logs: { enabled: true, invocationLogs: false },
			
			traces: { enabled: true, headSamplingRate: 0 },
		},
		env: {
			ASSETS: bindings.assets(),
			CAMERA_RELAY: bindings.durableObject({ worker: "fallguard", exportName: "CameraRelay" }),
			IDENTITY_URL: bindings.text("https://ntvhimiqvddpwlqygcgc.supabase.co/functions/v1/fallguard-identity"),
			DB: bindings.d1({
				name: "fallguard-integrations",
				id: "cdb9d683-7e68-425e-be78-ae384f2b2039",
			}),
			APP_TOKEN: bindings.secret(),
			VAULT_KEY: bindings.secret(),
			ZALO_WEBHOOK_SECRET: bindings.secret(),
			CONTIGUITY_API_KEY: bindings.secret(),
			CONTIGUITY_WEBHOOK_SECRET: bindings.secret(),
			TWILIO_ACCOUNT_SID: bindings.secret(),
			TWILIO_AUTH_TOKEN: bindings.secret(),
			TWILIO_FROM_NUMBER: bindings.secret(),
		},
	},
});
