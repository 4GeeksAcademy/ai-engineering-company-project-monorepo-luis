CREATE TABLE IF NOT EXISTS public.async_telemetry_outbox (
    task_id UUID PRIMARY KEY,
    created_at TIMESTAMPTZ NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_async_telemetry_outbox_created_at
    ON public.async_telemetry_outbox (created_at);

ALTER TABLE public.async_telemetry_outbox ENABLE ROW LEVEL SECURITY;
