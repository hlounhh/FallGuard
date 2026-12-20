import "jsr:@supabase/functions-js/edge-runtime.d.ts";

const headers = {"Content-Type":"application/json", "Cache-Control":"no-store", "X-Content-Type-Options":"nosniff"};
const reply = (body: unknown, status=200) => new Response(JSON.stringify(body), {status,headers});
const random = (prefix: string) => prefix + btoa(String.fromCharCode(...crypto.getRandomValues(new Uint8Array(32)))).replaceAll("+","-").replaceAll("/","_").replaceAll("=","");
async function hash(kind: string, value: string) {
  return Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256",new TextEncoder().encode(`fallguard:${kind}:v1:${value}`))),b=>b.toString(16).padStart(2,"0")).join("");
}

Deno.serve(async req => {
  if(req.method!=="POST") return reply({error:"method_not_allowed"},405);
  if(!req.headers.get("content-type")?.startsWith("application/json")) return reply({error:"invalid_request"},415);
  try {
    const reader=req.body?.getReader();if(!reader)return reply({error:"invalid_request"},400);
    let total=0;const chunks:Uint8Array[]=[];
    while(true){const {value,done}=await reader.read();if(done)break;total+=value.length;if(total>2048){await reader.cancel();return reply({error:"invalid_request"},413);}chunks.push(value);}
    const bytes=new Uint8Array(total);let offset=0;for(const chunk of chunks){bytes.set(chunk,offset);offset+=chunk.length;}
    const input=JSON.parse(new TextDecoder().decode(bytes));
    const action=input.action;
    if(!["register","login","session","logout","revoke"].includes(action)) return reply({error:"invalid_request"},400);
    const key=action==="register"?random("FGK_"):input.key;
    const session=["register","login"].includes(action)?random("FGS_"):input.session;
    if(!/^FGS_[A-Za-z0-9_-]{43}$/.test(session||"")) return reply({error:"unauthorized"},401);
    const payload: Record<string,string>={session_hash:await hash("session",session)};
    if(action==="register"||action==="login") {
      if(!/^FGK_[A-Za-z0-9_-]{43}$/.test(key||"")) return reply({error:"invalid_key"},401);
      payload.key_hash=await hash("key",key);
      payload.hint="FGK_…"+key.slice(-6);
      
      const ip=(req.headers.get("x-forwarded-for")||"unknown").split(",").at(-1)!.trim();
      payload.rate_hash=await hash("rate",ip);
    }
    const result=await fetch(Deno.env.get("SUPABASE_URL")+"/rest/v1/rpc/fg_identity",{
      method:"POST",headers:{"Content-Type":"application/json",apikey:Deno.env.get("SUPABASE_SERVICE_ROLE_KEY")!,Authorization:"Bearer "+Deno.env.get("SUPABASE_SERVICE_ROLE_KEY")!},
      body:JSON.stringify({action,payload}),signal:AbortSignal.timeout(8000)
    });
    if(!result.ok) return reply({error:"service_unavailable"},503);
    const data=await result.json();
    if(data.error) return reply(data,data.error==="rate_limited"?429:401);
    if(action==="register") data.key=key;
    if(action==="register"||action==="login") data.session=session;
    return reply(data);
  } catch {return reply({error:"service_unavailable"},503);}
});
