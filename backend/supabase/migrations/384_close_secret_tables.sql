-- Only the server may use these three tables.
--
-- Supabase gives every table its own web address. The rules from migrations 114/115 let any team member
-- read their business's rows there, saved keys and passwords included, and let an owner change settings
-- without going through the app's checks. The app itself reads these tables only with the server's key,
-- which this does not touch.
--
-- Two locks on purpose: REVOKE removes the permission, and with no rule left a permission handed back
-- by mistake still shows no rows. The restrictive SMS rules from migration 237 stay.

REVOKE ALL ON TABLE public.app_settings FROM anon, authenticated;
DROP POLICY IF EXISTS app_settings_tenant_member_select ON public.app_settings;
DROP POLICY IF EXISTS app_settings_tenant_owner_insert ON public.app_settings;
DROP POLICY IF EXISTS app_settings_tenant_owner_update ON public.app_settings;
DROP POLICY IF EXISTS app_settings_tenant_owner_delete ON public.app_settings;

REVOKE ALL ON TABLE public.callers FROM anon, authenticated;
DROP POLICY IF EXISTS callers_tenant_member_select ON public.callers;

REVOKE ALL ON TABLE public.phone_numbers FROM anon, authenticated;
DROP POLICY IF EXISTS phone_numbers_tenant_member_select ON public.phone_numbers;
