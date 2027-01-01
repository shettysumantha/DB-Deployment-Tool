UPDATE public.etl_user_flag AS control
SET flag = TRUE,
    pushed_at = CURRENT_TIMESTAMP
FROM public.etl_user_stage AS stage
WHERE stage.run_id = %(run_id)s
  AND control.user_id = stage.user_id
  AND control.flag = FALSE;
