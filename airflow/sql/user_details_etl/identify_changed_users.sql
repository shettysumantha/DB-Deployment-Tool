INSERT INTO public.etl_user_flag AS existing_flag (user_id, flag)
SELECT source_user.user_id, FALSE
FROM app_security.users AS source_user
LEFT JOIN public.etl_user AS target_user
    ON target_user.user_id = source_user.user_id
WHERE target_user.user_id IS NULL
   OR source_user.updated_at IS DISTINCT FROM target_user.updated_at
ON CONFLICT (user_id) DO UPDATE
SET flag = FALSE
WHERE existing_flag.flag IS DISTINCT FROM FALSE;
