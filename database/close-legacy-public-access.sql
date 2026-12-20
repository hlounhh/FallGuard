
revoke all on table public.cameras, public.cloud_incidents, public.cloud_settings, public.cloud_status from public, anon, authenticated;
drop policy if exists cameras_app_access on public.cameras;
drop policy if exists cloud_incidents_anon_all on public.cloud_incidents;
drop policy if exists cloud_settings_anon_all on public.cloud_settings;
drop policy if exists cloud_status_anon_all on public.cloud_status;
revoke execute on function public.rls_auto_enable() from public, anon, authenticated;
create policy identity_service_accounts on fg_private.accounts to service_role using (true) with check (true);
create policy identity_service_keys on fg_private.access_keys to service_role using (true) with check (true);
create policy identity_service_sessions on fg_private.sessions to service_role using (true) with check (true);
create policy identity_service_limits on fg_private.rate_limits to service_role using (true) with check (true);
