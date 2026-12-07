-- 381 (applied live as "374_keeps_stock" on 2026-12-07; renumbered because a teammate took 372-378): "Do you keep stock of goods?" switch (yellow fix P2-54, 2026-12-07). Seed only, no schema change.
-- app_settings key `keeps_stock` = 'true' | 'false'; no row means false (the stock screens, the
-- "Purchases & suppliers" menu and the AI's out-of-stock tool stay hidden until the owner turns it on).
-- So nobody who already tracks stock loses their screens, this seeds 'true' for every tenant with real
-- stock activity. stock_places is NOT a signal: places are also used for branches and QR links, and
-- every tenant on 2026-12-07 had one.
-- Live dry-run 2026-12-07: 0 tenants with a real signal (8 tenants; only stock_places rows exist),
-- so this inserts nothing there today; it is kept for any tenant that starts using stock before deploy.
-- Undo: DELETE FROM public.app_settings WHERE key = 'keeps_stock' AND value = 'true'
--       AND updated_at = <this migration's run time>;  (or simply let owners switch it themselves)
WITH sig AS (
  SELECT tenant_id FROM public.stock_levels
  UNION SELECT tenant_id FROM public.purchase_orders
  UNION SELECT tenant_id FROM public.stock_batches
  UNION SELECT tenant_id FROM public.stock_movements
  UNION SELECT tenant_id FROM public.stock_ins
  UNION SELECT tenant_id FROM public.stock_counts
  UNION SELECT tenant_id FROM public.stock_waitlist
  UNION SELECT tenant_id FROM public.catalog_items
        WHERE stock_quantity IS NOT NULL OR low_stock_at IS NOT NULL
  UNION SELECT i.tenant_id FROM public.catalog_item_variants v
        JOIN public.catalog_items i ON i.id = v.catalog_item_id
        WHERE v.stock_quantity IS NOT NULL
)
INSERT INTO public.app_settings (tenant_id, key, value, is_secret, updated_at)
SELECT tenant_id, 'keeps_stock', 'true', false, now()
FROM sig
WHERE tenant_id IS NOT NULL
ON CONFLICT (tenant_id, key) DO NOTHING;
