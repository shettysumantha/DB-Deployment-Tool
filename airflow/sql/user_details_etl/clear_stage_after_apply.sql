DELETE FROM public.etl_user_stage
WHERE run_id = %(run_id)s;
