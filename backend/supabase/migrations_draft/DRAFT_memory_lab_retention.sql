-- Maintenance only. Schedule as a standalone daily job under the table owner.
-- Execute outside a transaction block so each batch commits independently.
DO $$
DECLARE
    cutoff timestamptz := now() - interval '7 days';
    affected integer;
    total bigint := 0;
BEGIN
    IF row_security_active('public.anril_memory_lab_events') THEN
        RAISE EXCEPTION 'The retention job requires the maintenance role';
    END IF;
    LOOP
        DELETE FROM public.anril_memory_lab_events
         WHERE id IN (SELECT id FROM public.anril_memory_lab_events
                      WHERE created_at < cutoff ORDER BY created_at LIMIT 5000);
        GET DIAGNOSTICS affected = ROW_COUNT;
        total := total + affected;
        COMMIT;
        EXIT WHEN affected < 5000;
    END LOOP;
    IF EXISTS (SELECT 1 FROM public.anril_memory_lab_events WHERE created_at < cutoff) THEN
        RAISE EXCEPTION 'Expired Memory Lab events remain';
    END IF;
    DELETE FROM public.anril_lab_erased WHERE erased_at < cutoff;
    RAISE NOTICE 'Memory Lab expired events deleted %', total;
END $$;
