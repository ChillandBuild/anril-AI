-- Puts back the permissions and rules exactly as they were on 2026-12-08, before migration 384.
-- This reopens the hole 384 closed: use it only if the app breaks.

-- app_settings never had TRUNCATE for these two roles; the other two tables did.
GRANT ALL ON TABLE public.app_settings TO anon, authenticated;
REVOKE TRUNCATE ON TABLE public.app_settings FROM anon, authenticated;
CREATE POLICY app_settings_tenant_member_select ON public.app_settings
  FOR SELECT TO authenticated USING (is_tenant_member(tenant_id));
CREATE POLICY app_settings_tenant_owner_insert ON public.app_settings
  FOR INSERT TO authenticated WITH CHECK (is_tenant_owner(tenant_id));
CREATE POLICY app_settings_tenant_owner_update ON public.app_settings
  FOR UPDATE TO authenticated USING (is_tenant_owner(tenant_id)) WITH CHECK (is_tenant_owner(tenant_id));
CREATE POLICY app_settings_tenant_owner_delete ON public.app_settings
  FOR DELETE TO authenticated USING (is_tenant_owner(tenant_id));

GRANT ALL ON TABLE public.callers, public.phone_numbers TO anon, authenticated;
CREATE POLICY callers_tenant_member_select ON public.callers
  FOR SELECT TO authenticated USING (is_tenant_member(tenant_id));
CREATE POLICY phone_numbers_tenant_member_select ON public.phone_numbers
  FOR SELECT TO authenticated USING (is_tenant_member(tenant_id));
