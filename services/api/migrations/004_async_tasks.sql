-- Task registry and dead letters are independent of telemetry and pipeline runs.
CREATE TABLE IF NOT EXISTS public.async_tasks (
    task_id UUID PRIMARY KEY,
    task_name VARCHAR(100) NOT NULL,
    visibility VARCHAR(10) NOT NULL,
    owner_id INTEGER,
    created_at TIMESTAMPTZ NOT NULL,
    finished_at TIMESTAMPTZ,
    outcome VARCHAR(10),
    result_expires_at TIMESTAMPTZ,
    purge_at TIMESTAMPTZ,
    CONSTRAINT chk_async_tasks_visibility CHECK (
        (visibility = 'public' AND owner_id IS NULL) OR
        (visibility = 'private' AND owner_id IS NOT NULL AND owner_id > 0)
    ),
    CONSTRAINT chk_async_tasks_completion CHECK (
        (finished_at IS NULL AND outcome IS NULL AND result_expires_at IS NULL AND purge_at IS NULL) OR
        (finished_at IS NOT NULL AND outcome IS NOT NULL AND outcome IN ('success', 'failure') AND
         result_expires_at IS NOT NULL AND purge_at IS NOT NULL AND
         finished_at >= created_at AND result_expires_at > finished_at AND purge_at > result_expires_at)
    )
);

CREATE TABLE IF NOT EXISTS public.async_task_dead_letters (
    task_id UUID PRIMARY KEY,
    attempt_number INTEGER NOT NULL,
    error_message VARCHAR(1024) NOT NULL,
    failed_at TIMESTAMPTZ NOT NULL,
    purge_at TIMESTAMPTZ NOT NULL,
    CONSTRAINT chk_async_dlq_attempt CHECK (attempt_number > 0),
    CONSTRAINT chk_async_dlq_retention CHECK (purge_at > failed_at)
);

CREATE INDEX IF NOT EXISTS idx_async_tasks_purge_at ON public.async_tasks (purge_at);
CREATE INDEX IF NOT EXISTS idx_async_dlq_purge_at ON public.async_task_dead_letters (purge_at);

ALTER TABLE public.async_tasks ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.async_task_dead_letters ENABLE ROW LEVEL SECURITY;
