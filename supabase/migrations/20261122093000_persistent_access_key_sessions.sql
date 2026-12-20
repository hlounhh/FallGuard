alter table fg_private.sessions
  alter column expires_at set default now() + interval '30 days';

update fg_private.sessions s
set expires_at = greatest(s.expires_at, s.created_at + interval '30 days')
from fg_private.access_keys k
where k.id = s.key_id and k.revoked_at is null and s.revoked_at is null
  and s.expires_at > now() and s.last_seen > now() - interval '24 hours';

do $migration$
declare definition text;
begin
  definition := pg_get_functiondef('public.fg_identity(text,jsonb)'::regprocedure);
  if position('interval ''24 hours''' in definition) = 0 then
    raise exception 'Unexpected FallGuard session policy';
  end if;
  execute replace(definition, 'interval ''24 hours''', 'interval ''30 days''');
end
$migration$;
