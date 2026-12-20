import { DurableObject, env } from "cloudflare:workers";
import { boundedJson, digest, HttpError, object, response, sameSecret, seal, unseal } from "./security";
import { emergencyContacts } from "./emergency-contacts";
import { processDueVoiceChecks, triggerFallCalls } from "./evoice";
import { dispatchSmsBatch, processDueSmsStatusChecks, SMS_DISPATCH_OBJECT, SMS_SEND_INTERVAL_MS, triggerFallSms,
	type SmsDispatchBatch, type SmsDispatchSummary } from "./contiguity";
import { alerts as zaloAlerts } from "./zalo";
import { uploadPhoto } from "./alert-photos";
import { sendVideoFall, VIDEO_ALERT_BODY_LIMIT, VIDEO_ID } from "./video-alerts";
import { ESMS_SEND_INTERVAL_MS } from "./esms";

const CAMERA = "[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}";
const reason: Record<string, string> = {
	device_password_rejected: "Mật khẩu hoặc Safety Code chưa đúng.",
	camera_not_found: "Không tìm thấy camera.",
	too_many_attempts: "Bạn đã thử nhiều lần. Hãy đợi một lúc.",
	bridge_at_capacity: "Bridge đang bận. Hãy thử lại.",
	p2p_unavailable: "Camera chưa phản hồi qua kết nối từ xa.",
	bridge_unavailable: "Bridge camera đang offline.",
};
const offline = () => response({error: reason.bridge_unavailable}, 503);
const relay = () => env.CAMERA_RELAY.get(env.CAMERA_RELAY.idFromName("production-web-camera"));
const VIDEO_CHUNK = 256 * 1024;
const VIDEO_WINDOW = 8 * VIDEO_CHUNK;
const VIDEO_LIMIT = 50 * 1024 * 1024;
const SMS_BATCH_PREFIX = "sms-batch:";
const SMS_RECOVERY_INTERVAL_MS = 10000;
type Viewer = {id:string; account:string; origin?:string; camera:string; name?:string; ai:boolean; preview?:number; allowMp4?:boolean; mp4?:boolean; timed?:boolean; lastSync?:number; shared?:boolean; group?:string; testVideo?:boolean; videoId?:string; file?:{received:number; acknowledged:number; ended:boolean}};

type Monitor = Viewer & { session: string; retry?: ReturnType<typeof setTimeout>; delay?: number; lastFrame?: number; lastResult?: number };

async function evidence(account:string, incident_id:string, frame?:Uint8Array) {
	if (!frame) return undefined;
	let binary = "";
	for (let i=0; i<frame.length; i+=8192) binary += String.fromCharCode(...frame.subarray(i,i+8192));
	const result = await uploadPhoto(new Request("https://relay.internal/photo",{
		method:"POST", headers:{"Content-Type":"application/json"},
		body:JSON.stringify({incident_id, jpeg:btoa(binary)}),
	}),account);
	return (await result.json<{photo_token:string}>()).photo_token;
}

export function handoff(account: string, session: string, origin: string, enabled: boolean) {
	return relay().fetch("https://relay.internal/monitor", {
		method:"POST", headers:{"X-Bridge-Account":account, "X-Bridge-Session":session, "X-FG-Origin":origin},
		body: JSON.stringify({enabled}),
	});
}

export function monitorStatus(account: string) {
	return relay().fetch("https://relay.internal/monitor", {headers:{"X-Bridge-Account":account}});
}

export async function refreshWebAiSettings(account: string) {
	await relay().fetch("https://relay.internal/settings", {method:"POST",headers:{"X-Bridge-Account":account}});
}

export async function connectBridge(request: Request) {
	const token = request.headers.get("Authorization")?.replace(/^Bearer /, "") ?? "";
	if (request.method !== "GET" || request.headers.has("Origin") || request.headers.get("Upgrade") !== "websocket" ||
		request.headers.get("X-FG-Bridge-Protocol") !== "2" ||
		!env.APP_TOKEN || !await sameSecret(token, await digest("fallguard:bridge-web:v1:" + env.APP_TOKEN)))
		throw new HttpError(403, "Kết nối Bridge không hợp lệ.");
	const shared = request.headers.get("X-FG-Shared-Streams") === "1";
	return relay().fetch("https://relay.internal/agent", { headers: {Upgrade:"websocket", "X-FG-Shared-Streams":shared ? "1" : "0"} });
}

export async function connectWebGpu(request: Request) {
	const token = request.headers.get("Authorization")?.replace(/^Bearer /, "") ?? "";
	if (request.method !== "GET" || request.headers.has("Origin") || request.headers.get("Upgrade") !== "websocket" ||
		!env.APP_TOKEN || !await sameSecret(token, await digest("fallguard:web-gpu:v1:" + env.APP_TOKEN)))
		throw new HttpError(403, "Kết nối GPU không hợp lệ.");
	return relay().fetch("https://relay.internal/gpu", {headers:{Upgrade:"websocket",
		"X-FG-Video-File":request.headers.get("X-FG-Video-File") === "1" ? "1" : "0",
		"X-FG-Video-Evidence":request.headers.get("X-FG-Video-Evidence") === "1" ? "1" : "0"}});
}

export async function webGpuStatus() {
	return relay().fetch("https://relay.internal/web-gpu-status");
}

export async function browserVideoAnalysis(request: Request, url: URL, account: string) {
	if (request.method !== "GET" || request.headers.get("Origin") !== url.origin ||
		request.headers.get("Upgrade") !== "websocket") throw new HttpError(403, "Nguồn phát không hợp lệ.");
	const mode = url.searchParams.get("file") === "1" ? "?file=1" : "";
	const id = url.searchParams.get("id");
	const name = url.searchParams.get("name");
	if (id !== null && (!mode || !VIDEO_ID.test(id) || !name?.trim() || name.length > 120))
		throw new HttpError(400, "Thông tin video không hợp lệ.");
	const headers = new Headers({"X-Bridge-Account":account,Upgrade:"websocket"});
	if (id !== null && name !== null) {
		headers.set("X-FG-Video-Id", id);
		headers.set("X-FG-Video-Name", encodeURIComponent(name));
		headers.set("X-FG-Origin", url.origin);
	}
	return relay().fetch("https://relay.internal/video-analysis" + mode, {headers});
}

export async function browserCamera(request: Request, url: URL, session: string, account: string) {
	const match = new RegExp(`^/api/web-cameras(?:/(${CAMERA})(/view)?)?$`).exec(url.pathname);
	if (!match) throw new HttpError(404, "Không tìm thấy camera.");
	const [,camera,view] = match;
	const remoteHeaders = {"X-Bridge-Session":session};
	if (view) {
		if (request.method !== "GET" || request.headers.get("Origin") !== url.origin ||
			request.headers.get("Upgrade") !== "websocket") throw new HttpError(403, "Nguồn phát không hợp lệ.");
		const requested = url.searchParams.get("quality");
		const quality = requested === "low" || requested === "high" ? requested : "balanced";
		const format = url.searchParams.get("format") === "mp4" ? "mp4" : "jpeg";
		const timed = url.searchParams.get("timed") === "1" ? "1" : "0";
		return relay().fetch("https://relay.internal/view/" + camera + "?quality=" + quality + "&format=" + format + "&timed=" + timed, { headers:{ ...remoteHeaders, "X-Bridge-Account":account, "X-FG-Origin":url.origin, Upgrade:"websocket" } });
	}
	const action = camera ? ({ PATCH:"rename", DELETE:"delete" } as Record<string,string>)[request.method]
		: ({ GET:"list", POST:"add" } as Record<string,string>)[request.method];
	if (!action) throw new HttpError(405, "Phương thức không hợp lệ.");
	const value = action === "add" || action === "rename" ? object(await boundedJson(request, 2048)) : {};
	return relay().fetch("https://relay.internal/command", {
		method:"POST", headers:{...remoteHeaders, "Content-Type":"application/json"},
		body:JSON.stringify({action,camera,value}),
	});
}

export class CameraRelay extends DurableObject {
	private pending = new Map<string,(reply:Response)=>void>();
	private inFlight = new Map<string,{sequence:number;sent:number;jpeg?:Uint8Array}[]>();
	private lastTestFrame = new Map<string,number>();
	private monitors = new Map<string,Monitor>();
	private mediaViewers = new Map<string,Set<WebSocket>>();
	private smsTail: Promise<void> = Promise.resolve();
	private smsBatches = new Map<string, Promise<SmsDispatchSummary>>();

	private isSmsDispatch() {
		return this.ctx.id.equals(env.CAMERA_RELAY.idFromName(SMS_DISPATCH_OBJECT));
	}

	private async sendSmsInTurn(send: () => Promise<Response>, interval = SMS_SEND_INTERVAL_MS) {
		const next = await this.ctx.storage.get<number | "sending">("sms-next-send");
		const wait = next === "sending" ? Math.max(ESMS_SEND_INTERVAL_MS, interval) : (next ?? 0) - Date.now();
		if (wait > 0) await new Promise(resolve => setTimeout(resolve, wait));
		await this.ctx.storage.put("sms-next-send", "sending");
		try {
			return await send();
		} finally {
			await this.ctx.storage.put("sms-next-send", Date.now() + interval);
		}
	}

	private runSmsBatch(key: string, ciphertext: string) {
		const active = this.smsBatches.get(key);
		if (active) return active;
		const job = this.smsTail.then(async () => {
			const batch = await unseal<SmsDispatchBatch>(ciphertext, env.VAULT_KEY);
			const result = await dispatchSmsBatch(batch, (send, interval) => this.sendSmsInTurn(send, interval));
			await this.ctx.storage.delete(key);
			return result;
		}).finally(() => this.smsBatches.delete(key));
		this.smsBatches.set(key, job);
		this.smsTail = job.then(() => {}, () => {});
		return job;
	}

	private async enqueueSmsBatch(batch: SmsDispatchBatch) {
		const key = SMS_BATCH_PREFIX + Date.now() + ":" + crypto.randomUUID();
		const ciphertext = await seal(batch, env.VAULT_KEY);
		await this.ctx.storage.transaction(async txn => {
			await txn.put(key, ciphertext);
			if (await txn.getAlarm() === null) await txn.setAlarm(Date.now() + SMS_RECOVERY_INTERVAL_MS);
		});
		const job = this.runSmsBatch(key, ciphertext);
		this.ctx.waitUntil(job);
		return response(await job);
	}

	private agent() {
		return this.ctx.getWebSockets("agent").find(peer => peer.readyState === WebSocket.OPEN);
	}

	private viewersFor(group: string) {
		let members = this.mediaViewers.get(group);
		if (!members) {
			members = new Set(this.ctx.getWebSockets("viewer").filter(viewer => viewer.deserializeAttachment()?.group === group));
			if (members.size) this.mediaViewers.set(group,members);
		}
		return members;
	}

	private forgetViewer(viewer: WebSocket, group?: string) {
		if (!group) return;
		const members = this.mediaViewers.get(group);
		members?.delete(viewer);
		if (!members?.size) this.mediaViewers.delete(group);
	}

	private stopBackground(account?: string, camera?: string) {
		for (const [id, state] of this.monitors) {
			if (account && (state.account !== account || camera && state.camera !== camera)) continue;
			this.monitors.delete(id);
			clearTimeout(state.retry ?? null);
			this.inFlight.delete(id);
			for (const agent of this.ctx.getWebSockets("agent")) {
				if (agent.readyState === WebSocket.OPEN) agent.send(JSON.stringify({action:"stop",id}));
			}
			this.gpu()?.send(JSON.stringify({type:"close",id}));
		}
	}

	private startBackground(state: Monitor) {
		if (!this.gpu() || this.monitors.get(state.id) !== state) return;
		clearTimeout(state.retry ?? null);
		const agent = this.agent();
		if (!agent) return;
		state.shared = agent.deserializeAttachment()?.shared === true;
		state.group = undefined;
		agent.send(JSON.stringify({action:"view",id:state.id,session:state.session,camera:state.camera,quality:"balanced",
			format:state.shared ? "mp4" : "jpeg",shared:state.shared,monitor:state.shared}));
		if (!state.shared) agent.send(JSON.stringify({action:"analysis:on",id:state.id}));
		this.watchBackground(state);
		this.ctx.waitUntil(this.configure(undefined,state).catch(() => this.retryBackground(state)));
	}

	private watchBackground(state: Monitor) {
		clearTimeout(state.retry ?? null);
		state.lastFrame = Date.now();
		const check = () => {
			if (this.monitors.get(state.id) !== state) return;
			if (!this.gpu()) return;
			if (Date.now() - (state.lastFrame ?? 0) > 25000) {
				for (const agent of this.ctx.getWebSockets("agent")) {
					if (agent.readyState === WebSocket.OPEN) agent.send(JSON.stringify({action:"stop",id:state.id}));
				}
				this.retryBackground(state);
			} else state.retry = setTimeout(check,10000);
		};
		state.retry = setTimeout(check,10000);
	}

	private retryBackground(state: Monitor) {
		if (this.monitors.get(state.id) !== state) return;
		clearTimeout(state.retry ?? null);
		state.delay = Math.min(15000,(state.delay || 500)*2);
		state.retry = setTimeout(() => this.startBackground(state),state.delay);
	}

	private watching(account: string, camera: string, except?: string) {
		return this.ctx.getWebSockets("viewer").some(peer => {
			const other: Viewer | undefined = peer.deserializeAttachment();
			return peer.readyState === WebSocket.OPEN && other?.ai && other.id !== except &&
				other.account === account && other.camera === camera;
		}) || [...this.monitors.values()].some(s => s.account === account && s.camera === camera);
	}

	private gpu() { return this.ctx.getWebSockets("gpu").find(socket => socket.readyState === WebSocket.OPEN); }

	private async configure(viewer: WebSocket | undefined, state: Viewer) {
		const gpu = this.gpu();
		if (!gpu) { viewer?.send(JSON.stringify({type:"gpu",online:false})); return; }
		const encrypted = await env.DB.prepare("SELECT ciphertext FROM web_account_settings WHERE account_id=?1 AND kind='ai'")
			.bind(state.account).first<string>("ciphertext");
		if (gpu.readyState !== WebSocket.OPEN || (viewer ? viewer.readyState !== WebSocket.OPEN || !viewer.deserializeAttachment()?.ai : !this.monitors.has(state.id))) return;
		const settings = encrypted ? await unseal(encrypted, env.VAULT_KEY) : null;
		gpu.send(JSON.stringify({type:"open",id:state.id,settings,video:state.testVideo,file:!!state.file}));
		if (state.testVideo) viewer?.send(JSON.stringify({type:"gpu",online:true}));
	}

	async alarm() {
		if (this.isSmsDispatch()) {
			const remaining = await this.ctx.storage.list<string>({ prefix: SMS_BATCH_PREFIX });
			if (remaining.size) {
				await this.ctx.storage.setAlarm(Date.now() + SMS_RECOVERY_INTERVAL_MS);
				await Promise.allSettled([...remaining].map(([key, ciphertext]) => this.runSmsBatch(key, ciphertext)));
			}
			return;
		}
		const [callNext, smsNext] = await Promise.allSettled([
			processDueVoiceChecks(),
			processDueSmsStatusChecks(),
		]);
		const candidates = [
			callNext.status === "fulfilled" ? callNext.value : null,
			smsNext.status === "fulfilled" ? smsNext.value : null,
		].filter((ts): ts is number => ts !== null);
		if (candidates.length) {
			await this.ctx.storage.setAlarm(Math.max(Date.now() + 1000, Math.min(...candidates) * 1000));
		}
	}

	async fetch(request: Request): Promise<Response> {
		const url = new URL(request.url);
		const path = url.pathname;
		if (this.isSmsDispatch()) {
			if (path === "/dispatch-sms" && request.method === "POST")
				return this.enqueueSmsBatch(await request.json<SmsDispatchBatch>());
			return response({error: "Not found"}, 404);
		}
		if (path === "/monitor" && request.method === "GET") {
			const account = request.headers.get("X-Bridge-Account");
			const monitors = [...this.monitors.values()].filter(state => state.account === account);
			return response({enabled:monitors.length > 0, monitoring:monitors.length,
				active:monitors.filter(state => Date.now() - (state.lastResult ?? 0) < 4000).length,
				connected:!!this.gpu()});
		}
		if (path === "/monitor") {
			const account = request.headers.get("X-Bridge-Account")!;
			const session = request.headers.get("X-Bridge-Session")!;
			const origin = request.headers.get("X-FG-Origin")!;
			if (!(await request.json<{enabled:boolean}>()).enabled) {
				this.stopBackground(account);
				return response({monitoring:0});
			}
			const result = await this.fetch(new Request("https://relay.internal/command", {
				method:"POST", headers:request.headers, body:JSON.stringify({action:"list"}),
			}));
			if (!result.ok) return result;
			const {cameras} = await result.json<{cameras:{id:string;name:string}[]}>();
			const cameraIds = new Set(cameras.map(camera => camera.id));
			for (const state of this.monitors.values()) {
				if (state.account === account && !cameraIds.has(state.camera)) this.stopBackground(account,state.camera);
			}
			for (const camera of cameras) {
				const existing = [...this.monitors.values()].find(state => state.account === account && state.camera === camera.id);
				if (existing) {
					
					if (existing.session !== session) {
						this.stopBackground(account,camera.id);
					} else continue;
				}
				if (this.watching(account,camera.id) || this.monitors.size >= 120) continue;
				const state: Monitor = {account,session,origin,ai:true,id:crypto.randomUUID(),camera:camera.id,name:camera.name};
				this.monitors.set(state.id,state);
				this.startBackground(state);
			}
			return response({monitoring:cameras.filter(c=>this.watching(account,c.id)).length});
		}
		if (path === "/schedule-voice-check" || path === "/schedule-sms-check") {
			const delaySeconds = Math.max(1, Number(request.headers.get("X-FG-Delay") || "15"));
			const targetAt = Date.now() + delaySeconds * 1000;
			const existing = await this.ctx.storage.getAlarm();
			if (!existing || targetAt < existing) await this.ctx.storage.setAlarm(targetAt);
			return new Response(null, { status: 204 });
		}
		if (path === "/settings") {
			const account = request.headers.get("X-Bridge-Account");
			for (const state of this.monitors.values()) {
				if (state.account === account) await this.configure(undefined,state);
			}
			await Promise.allSettled([...this.ctx.getWebSockets("viewer"),...this.ctx.getWebSockets("test-video")].map(async viewer => {
				const state: Viewer = viewer.deserializeAttachment();
				if (state?.ai && state.account === account && !state.file) await this.configure(viewer,state);
			}));
			return new Response(null,{status:204});
		}
		if (path === "/web-gpu-status") {
			return response({
				connected: !!this.gpu(),
				monitoring: this.monitors.size,
				active: [...this.monitors.values()].filter(state => Date.now() - (state.lastResult ?? 0) < 4000).length,
				viewers: this.ctx.getWebSockets("viewer").length,
			});
		}
		if (path === "/video-analysis") {
			const account = request.headers.get("X-Bridge-Account");
			const gpu = this.gpu();
			const file = url.searchParams.get("file") === "1";
			if (!account || !gpu || file && !gpu.deserializeAttachment()?.videoFile)
				return response({error:"GPU chưa sẵn sàng."},503);
			const videos = this.ctx.getWebSockets("test-video").filter(socket => socket.readyState === WebSocket.OPEN);
			if (videos.length >= 4 || this.ctx.getWebSockets("viewer").length + videos.length >= 24 ||
				videos.some(socket => socket.deserializeAttachment()?.account === account))
				return response({error:"GPU đang bận."},429);
			const id = crypto.randomUUID();
			const [client,host] = Object.values(new WebSocketPair());
			this.ctx.acceptWebSocket(host,["test-video",id]);
			const state: Viewer = {id,account,camera:"",ai:true,testVideo:true};
			if (file) state.file = {received:0,acknowledged:0,ended:false};
			const videoId = request.headers.get("X-FG-Video-Id");
			if (file && videoId) {
				state.videoId = videoId;
				state.name = decodeURIComponent(request.headers.get("X-FG-Video-Name") ?? "");
				state.origin = request.headers.get("X-FG-Origin") ?? undefined;
			}
			host.serializeAttachment(state);
			this.ctx.waitUntil(this.configure(host,state).catch(() => host.close(1011,"GPU unavailable")));
			return new Response(null,{status:101,webSocket:client});
		}
		if (path === "/agent" || path === "/gpu") {
			const tag = path.slice(1);
			if (tag === "agent") {
				if (this.ctx.getWebSockets(tag).some(socket => socket.readyState === WebSocket.OPEN))
					return new Response(null, {status:409});
			} else {
				for (const old of this.ctx.getWebSockets("gpu")) {
					try { old.close(1012, "Replaced by new GPU"); } catch {    }
				}
			}
			const [client,host] = Object.values(new WebSocketPair());
			this.ctx.acceptWebSocket(host, [tag]);
			if (tag === "agent") {
				host.serializeAttachment({shared:request.headers.get("X-FG-Shared-Streams") === "1"});
				for (const state of this.monitors.values()) this.startBackground(state);
			}
			if (tag === "gpu") {
				host.serializeAttachment({
					videoFile:request.headers.get("X-FG-Video-File") === "1",
					videoEvidence:request.headers.get("X-FG-Video-Evidence") === "1",
				});
				this.inFlight.clear();
				for (const state of this.monitors.values()) {
					if (state.group) this.ctx.waitUntil(this.configure(undefined,state).catch(() => {}));
					else this.startBackground(state);
				}
				for (const viewer of this.ctx.getWebSockets("viewer")) {
					if (viewer.readyState !== WebSocket.OPEN) continue;
					try { viewer.send(JSON.stringify({type:"gpu",online:true})); } catch {    }
					const state: Viewer = viewer.deserializeAttachment();
					if (state?.ai) this.ctx.waitUntil(this.configure(viewer,state).catch(() => {}));
				}
			}
			return new Response(null,{status:101,webSocket:client});
		}
		const agent = this.ctx.getWebSockets("agent").find(socket => socket.readyState === WebSocket.OPEN);
		if (!agent) return offline();
		const session = request.headers.get("X-Bridge-Session");
		const id = crypto.randomUUID();
		if (path.startsWith("/view/")) {
			const shared = agent.deserializeAttachment()?.shared === true;
			if (this.ctx.getWebSockets("viewer").length >= (shared ? 120 : 24))
				return response({error:reason.bridge_at_capacity},429);
			const [client,host] = Object.values(new WebSocketPair());
			this.ctx.acceptWebSocket(host, ["viewer",id]);
			const allowMp4 = url.searchParams.get("format") === "mp4";
			host.serializeAttachment({id,session,account:request.headers.get("X-Bridge-Account") ?? "",origin:request.headers.get("X-FG-Origin") ?? undefined,camera:path.slice(6),ai:false,allowMp4,shared,timed:url.searchParams.get("timed")==="1"});
			try { host.send(JSON.stringify({type:"gpu",online:!!this.gpu(),shared})); } catch {    }
			try {agent.send(JSON.stringify({action:"view",id,session,camera:path.slice(6),quality:url.searchParams.get("quality"),format:allowMp4 ? "mp4" : "jpeg",shared}));}
			catch {host.close(1011,"Bridge offline");}
			return new Response(null,{status:101,webSocket:client});
		}
		if (this.pending.size >= 24) return response({error:reason.bridge_at_capacity},429);
		const command = await request.json<Record<string,unknown>>();
		return new Promise<Response>(resolve => {
			const timer = setTimeout(() => {this.pending.delete(id);resolve(offline());}, command.action === "add" ? 105000 : 12000);
			this.pending.set(id, reply => {clearTimeout(timer);this.pending.delete(id);resolve(reply);});
			try {agent.send(JSON.stringify({...command,id,session}));}
			catch {this.pending.get(id)?.(offline());}
		});
	}

	async webSocketMessage(socket: WebSocket, message: string | ArrayBuffer) {
		const tags = this.ctx.getTags(socket);
		if (tags.includes("test-video")) {
			const gpu = this.gpu();
			if (!gpu) { socket.close(1012,"GPU offline"); return; }
			const state: Viewer = socket.deserializeAttachment();
			if (state.file) {
				const upload = state.file;
				if (upload.ended) return;
				if (message === "video:end" && upload.received > 0) {
					upload.ended = true;
					socket.serializeAttachment(state);
					gpu.send(JSON.stringify({type:"video-end",id:state.id, size:upload.received}));
					return;
				}
				if (typeof message === "string" || !message.byteLength || message.byteLength > VIDEO_CHUNK ||
					upload.received + message.byteLength > VIDEO_LIMIT ||
					upload.received + message.byteLength - upload.acknowledged > VIDEO_WINDOW) {
					socket.close(1008,"Invalid video upload");
					return;
				}
				const packet = new Uint8Array(36 + message.byteLength);
				packet.set(new TextEncoder().encode(state.id));
				packet.set(new Uint8Array(message),36);
				upload.received += message.byteLength;
				socket.serializeAttachment(state);
				gpu.send(packet);
				return;
			}
			if (typeof message === "string" || message.byteLength < 16 || message.byteLength > 250000) return;
			const view = new DataView(message);
			if (view.getUint16(12) !== 0xffd8 || !Number.isFinite(view.getFloat64(4)) || view.getFloat64(4) < 0) return;
			const {id} = state;
			const now = Date.now(), previous = this.inFlight.get(id)?.[0];
			if (previous && now - previous.sent < 2500) return;
			if (now - (this.lastTestFrame.get(id) ?? 0) < 125) return;
			this.lastTestFrame.set(id,now);
			const packet = new Uint8Array(36 + message.byteLength);
			packet.set(new TextEncoder().encode(id));
			packet.set(new Uint8Array(message),36);
			this.inFlight.set(id,[{sequence:view.getUint32(0),sent:now}]);
			gpu.send(packet);
			return;
		}
		if (tags.includes("viewer")) {
			const state: Viewer = socket.deserializeAttachment();
			if (!state) return;
			if (message === "mp4:sync") {
				const now = Date.now();
				if (state.mp4 && state.preview !== -1 && now-(state.lastSync ?? 0) >= 1000) {
					state.lastSync = now;
					if (state.shared) state.mp4 = false;
					socket.serializeAttachment(state);
					const agent = this.ctx.getWebSockets("agent").find(peer => peer.readyState === WebSocket.OPEN);
					try {agent?.send(JSON.stringify({action:"mp4:sync",id:state.id}));} catch {    }
				}
				return;
			}
			if (message === "view:pause" || message === "view:resume" || message === "view:seen") {
				if (message === "view:seen") {
					if (state.preview === undefined || state.preview < 4) return;
					state.preview -= 4;
				} else {
					state.preview = message === "view:pause" ? -1 : 0;
					if (state.preview === 0 && socket.readyState === WebSocket.OPEN) {
						try {
							socket.send(JSON.stringify({type:"view-ready",at:Date.now()}));
							socket.send(JSON.stringify({type:"gpu",online:!!this.gpu(),shared:state.shared}));
						} catch {
							return;
						}
					}
				}
				socket.serializeAttachment(state);
				return;
			}
			if (message !== "ai:on" && message !== "ai:off") return;
			if (state.shared) return;
			state.ai = message === "ai:on";
			this.stopBackground(state.account,state.ai ? state.camera : undefined);
			socket.serializeAttachment(state);
			const agent = this.ctx.getWebSockets("agent").find(peer => peer.readyState === WebSocket.OPEN);
			try {agent?.send(JSON.stringify({action:state.ai ? "analysis:on" : "analysis:off",id:state.id}));} catch {    }
			if (state.ai) await this.configure(socket,state);
			else {
				this.inFlight.delete(state.id);
				this.gpu()?.send(JSON.stringify({type:"close",id:state.id}));
			}
			return;
		}
		if (tags.includes("gpu")) {
			if (typeof message !== "string" || message.length > VIDEO_ALERT_BODY_LIMIT) return;
			try {
				const data = JSON.parse(message);
				if (typeof data.id !== "string" || message.length > 60000 && data.type !== "video-evidence") return;
				if (["video-upload","video-frames","video-done","video-error","video-evidence"].includes(data.type)) {
					const viewer = this.ctx.getWebSockets(data.id)[0];
					const state: Viewer | undefined = viewer?.deserializeAttachment();
					if (!state?.file || viewer.readyState !== WebSocket.OPEN) return;
					if (data.type === "video-upload") {
						if (!Number.isSafeInteger(data.loaded) || data.loaded <= state.file.acknowledged ||
							data.loaded > state.file.received) return;
						state.file.acknowledged = data.loaded;
						viewer.serializeAttachment(state);
					} else if (data.type !== "video-error" && !state.file.ended) return;
					const evidenceCapable = socket.deserializeAttachment()?.videoEvidence === true;
					const alertFrames: unknown[] = evidenceCapable && data.type === "video-evidence"
						? [[data.at, null, data.falls]]
						: !evidenceCapable && data.type === "video-frames" && Array.isArray(data.frames)
							? data.frames : [];
					if (state.videoId && state.origin && alertFrames.length) {
						const alerts = alertFrames.flatMap(frame => {
							if (!Array.isArray(frame) || !Number.isFinite(frame[0]) || !Array.isArray(frame[2])) return [];
							return frame[2].flatMap((id: unknown) => {
								const event = typeof id === "string" && /^instant-\d{1,9}$/.test(id) ? Number(id.slice(8)) : 0;
								return event > 0 ? [{video_id:state.videoId, title:state.name, event, at:frame[0],
									jpeg:data.type === "video-evidence" ? data.jpeg : undefined}] : [];
							});
						});
						if (alerts.length) this.ctx.waitUntil(Promise.allSettled(
							alerts.map(body => sendVideoFall(body, state.account, state.origin!)),
						));
					}
					if (data.type !== "video-evidence") viewer.send(message);
					return;
				}
				if (data.type !== "analysis") return;
				const frames = this.inFlight.get(data.id);
				const received = frames?.findIndex(frame => frame.sequence === data.sequence) ?? -1;
				if (!frames || received < 0) return;
				const sent = frames[received].sent;
				const evidenceFrame = frames[received].jpeg;
				frames.splice(0,received+1);
				const viewer = this.ctx.getWebSockets(data.id)[0];
				const monitor = this.monitors.get(data.id);
				const state: Viewer | undefined = monitor ?? viewer?.deserializeAttachment();
				if (!state?.ai) return;
				if (monitor && data.ok === true) monitor.lastResult = Date.now();
				const targets = monitor?.shared
					? [...this.viewersFor(monitor.group ?? "")].filter(peer => {
						const view: Viewer | undefined = peer.deserializeAttachment();
						return view?.account === monitor.account && view.camera === monitor.camera;
					})
					: viewer ? [viewer] : [];
				const payload = JSON.stringify({...data,relay_ms:Date.now()-sent});
				for (const target of targets) {
					if (target.readyState === WebSocket.OPEN && target.deserializeAttachment()?.preview !== -1)
						target.send(payload);
				}
				if (state.testVideo) return;
				const falls: string[] = Array.isArray(data.falls)
					? data.falls.slice(0,8).filter((id:unknown) => typeof id === "string" && /^[\w:-]{1,100}$/.test(id))
						.map((id:string) => /^instant-\d{1,12}$/.test(id) ? state.id+":"+id : id)
					: [];
				if (falls.length) this.ctx.waitUntil((async () => {
					const ciphertext = await seal({camera:state.name || "Camera", host:state.camera, observation:"fall_detected"},env.VAULT_KEY);
					const now = Math.floor(Date.now()/1000);
					const records = await env.DB.batch(falls.map((id:string) =>
						env.DB.prepare("INSERT OR IGNORE INTO web_incidents(account_id,id,created_at,ciphertext) VALUES(?1,?2,?3,?4)")
							.bind("web:"+state.account,state.camera+":"+id,now,ciphertext)));
					if (records.some(record => record.meta.changes)) {
						await env.DB.batch(falls.map((id:string) =>
							env.DB.prepare("INSERT OR IGNORE INTO account_shared_incidents(account_id,id,created_at,resolved_at,ciphertext,updated_at) VALUES(?1,?2,?3,NULL,?4,?3)")
								.bind(state.account,state.camera+":"+id,now,ciphertext))).catch(() => {});
						for (const target of targets) {
							if (target.readyState === WebSocket.OPEN) target.send(JSON.stringify({type:"incident"}));
						}
						if (state.origin) {
							const contacts = await emergencyContacts(state.account);
							this.ctx.waitUntil(Promise.allSettled(falls.map(async id => {
								const incident_id = state.camera+":"+id;
								const photo_token = await evidence(state.account,incident_id,evidenceFrame).catch(()=>undefined);
								return zaloAlerts({
									incident_id, camera:state.name || "Camera", photo_token,
									created_at:new Date(now*1000).toLocaleString("vi-VN",{timeZone:"Asia/Ho_Chi_Minh"}),
								},false,false,state.account,state.origin,contacts);
							})));
							if (contacts.length) {
								await Promise.allSettled(
									falls.flatMap((id: string) => {
										const incidentId = state.camera + ":" + id;
										return [
											triggerFallCalls({
												account: state.account,
												incidentId,
												contacts,
											}),
											triggerFallSms({
												account: state.account,
												incidentId,
												contacts,
												origin: state.origin!,
											}),
										];
									}),
								);
							}
						}
					}
				})().catch(() => {}));
			} catch {    }
			return;
		}
		if (!tags.includes("agent")) return;
		if (typeof message !== "string") {
			if (message.byteLength < 40 || message.byteLength > 600000) return;
			const id = new TextDecoder().decode(message.slice(0,36));
			const directViewer = this.ctx.getWebSockets(id)[0];
			const directMonitor = this.monitors.get(id);
			if (directViewer || directMonitor) {
				this.routeMedia(message, directViewer, directMonitor);
				return;
			}
			for (const viewer of this.viewersFor(id)) {
				try {
					this.routeMedia(message, viewer);
				} catch {
					this.forgetViewer(viewer,id);
					if (viewer.readyState === WebSocket.OPEN) viewer.close(1011,"Media delivery failed");
				}
			}
			for (const monitor of this.monitors.values()) {
				if (monitor.group === id) this.routeMedia(message, undefined, monitor);
			}
			return;
		}
		if (message.length > 80000) return;
		try {
			const data = JSON.parse(message);
			if (typeof data.id !== "string") return;
			if (data.type === "source-group" && typeof data.group === "string" && new RegExp("^"+CAMERA+"$").test(data.group)) {
				const monitor = this.monitors.get(data.id);
				if (monitor?.shared) monitor.group = data.group;
				const viewer = this.ctx.getWebSockets(data.id)[0];
				const state: Viewer | undefined = viewer?.deserializeAttachment();
				if (state?.shared && viewer.readyState === WebSocket.OPEN) {
					this.forgetViewer(viewer,state.group);
					const members = this.viewersFor(data.group);
					state.group = data.group;
					viewer.serializeAttachment(state);
					members.add(viewer);
					this.mediaViewers.set(data.group,members);
				}
				return;
			}
			if (data.type === "mp4-format" || data.type === "mp4-reset") {
				const viewer = this.ctx.getWebSockets(data.id)[0];
				const state: Viewer | undefined = viewer?.deserializeAttachment();
				if (!state?.allowMp4 || viewer.readyState !== WebSocket.OPEN) return;
				if (data.type === "mp4-format" && (typeof data.mime !== "string" || !/^video\/mp4; codecs="[a-zA-Z0-9.]{1,90}"$/.test(data.mime))) return;
				state.mp4 = data.type === "mp4-format";
				viewer.serializeAttachment(state);
				viewer.send(JSON.stringify({type:data.type,mime:data.mime}));
				return;
			}
			if (data.type === "source" && typeof data.name === "string") {
				const viewer = this.ctx.getWebSockets(data.id)[0];
				const state: Viewer | undefined = viewer?.deserializeAttachment();
				if (state) viewer.serializeAttachment({...state,name:data.name.slice(0,100)});
				return;
			}
			const finish = this.pending.get(data.id);
			if (finish) {
				if (data.ok) finish(response(data.value));
				else finish(response({error:reason[data.error] || "Không mở được kết nối camera."},
					data.error === "unauthorized" ? 401 : data.error === "camera_not_found" ? 404 : 422));
			} else if (data.end) {
				const monitor = this.monitors.get(data.id);
				if (monitor) {
					monitor.group = undefined;
					monitor.lastResult = undefined;
					if (["unauthorized","camera_not_found","device_password_rejected"].includes(data.error))
						this.stopBackground(monitor.account,monitor.camera);
					else this.retryBackground(monitor);
					return;
				}
				const viewer = this.ctx.getWebSockets(data.id)[0];
				if (viewer?.readyState === WebSocket.OPEN) viewer.close(
					data.error === "unauthorized" ? 1008 : 1011, reason[data.error] || "Camera offline");
			}
		} catch {    }
	}

	private routeMedia(message: ArrayBuffer, viewer?: WebSocket, monitor?: Monitor) {
		const now = Date.now();
		const view = new DataView(message);
		if (!monitor && viewer?.readyState !== WebSocket.OPEN) return;
		const state: Viewer | undefined = monitor ?? viewer?.deserializeAttachment();
		if (!state) return;
		const {id} = state;
		const type = view.getUint32(36);
		if (type === 0x46474d31 || type === 0x46474d32) {
			if (monitor || !state.allowMp4 || !state.mp4 || state.timed && state.preview === -1) return;
			if (type === 0x46474d32 && !state.timed && message.byteLength > 48) {
				const old = new Uint8Array(message.byteLength-44);
				new DataView(old.buffer).setUint32(0,0x46474d31);
				old.set(new Uint8Array(message,48),4);
				viewer!.send(old);
			} else viewer!.send(new Uint8Array(message,36));
			return;
		}
		const timed = message.byteLength >= 52 && view.getUint32(36) === 0x46475431;
		const captured = timed ? view.getFloat64(40) : now;
		if (!Number.isFinite(captured) || now - captured > 500) return;
		const jpeg = new Uint8Array(message,timed ? 48 : 36);
		if (monitor) { monitor.delay = 0; monitor.lastFrame = now; }
		if (state.preview !== -1 || state.ai) {
			if (!monitor && state.preview !== -1 && !state.mp4 && (state.preview === undefined || state.preview < 8)) {
				if (state.preview !== undefined) {
					const packet = new Uint8Array(jpeg.byteLength+8);
					new DataView(packet.buffer).setFloat64(0,Math.min(captured,now));
					packet.set(jpeg,8);
					viewer!.send(packet);
					state.preview++;
					viewer!.serializeAttachment(state);
				} else viewer!.send(jpeg);
			}
			const gpu = state.ai ? this.gpu() : undefined;
			if (gpu) {
				const now = Date.now();
				const frames = (this.inFlight.get(id) ?? []).filter(frame => now - frame.sent < 1500);
				if (frames.length >= 4 || now-(frames.at(-1)?.sent ?? 0) < 90) return;
				const sequence = Math.max(now, (frames.at(-1)?.sequence ?? 0) + 1) >>> 0;
				const packet = new Uint8Array(jpeg.byteLength+40);
				packet.set(new TextEncoder().encode(id));
				new DataView(packet.buffer).setUint32(36,sequence);
				packet.set(jpeg,40);
				frames.push({sequence,sent:now,jpeg});
				this.inFlight.set(id,frames);
				gpu.send(packet);
			}
		}
	}

	webSocketClose(socket: WebSocket, code?: number) {
		const tags = this.ctx.getTags(socket);
		if (socket.readyState === WebSocket.CLOSING) socket.close();
		if (tags.includes("gpu")) {
			if (!this.gpu()) {
				for (const state of this.monitors.values()) {
					if (!state.shared) {
						this.stopBackground(state.account,state.camera);
					} else {
						clearTimeout(state.retry ?? null);
						state.lastResult = undefined;
					}
				}
			}
			this.inFlight.clear();
			for (const viewer of this.ctx.getWebSockets("test-video")) {
				if (viewer.readyState === WebSocket.OPEN) viewer.close(1012,"GPU offline");
			}
			for (const viewer of this.ctx.getWebSockets("viewer")) {
				if (viewer.readyState === WebSocket.OPEN) viewer.send(JSON.stringify({type:"gpu",online:false}));
			}
		} else if (tags.includes("agent")) {
			for (const finish of this.pending.values()) finish(offline());
			for (const viewer of this.ctx.getWebSockets("viewer")) viewer.close(1011,"Bridge offline");
		} else {
			this.forgetViewer(socket,socket.deserializeAttachment()?.group);
			const agent = this.ctx.getWebSockets("agent").find(peer => peer.readyState === WebSocket.OPEN);
			const id = tags.find(tag => tag !== "viewer" && tag !== "test-video");
			if (id && code !== 1008 && tags.includes("viewer") && this.gpu()) {
				const state: Monitor | undefined = socket.deserializeAttachment();
				if (this.monitors.has(id)) return;
				if (state?.ai && state.session && !this.watching(state.account,state.camera,id)) {
					this.monitors.set(id,state);
					this.watchBackground(state);
					return;
				}
			}
			if (id) {
				this.inFlight.delete(id);
				this.lastTestFrame.delete(id);
				try { this.gpu()?.send(JSON.stringify({type:"close",id})); } catch {    }
			}
			if (tags.includes("viewer")) {
				try { agent?.send(JSON.stringify({action:"stop",id})); } catch {    }
			}
		}
	}

	webSocketError(socket: WebSocket) { this.webSocketClose(socket); }
}
