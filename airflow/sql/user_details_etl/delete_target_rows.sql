DELETE FROM public.etl_user AS target
USING public.etl_user_stage AS stage
WHERE stage.run_id = %(run_id)s
  AND target.user_id = stage.user_id;
