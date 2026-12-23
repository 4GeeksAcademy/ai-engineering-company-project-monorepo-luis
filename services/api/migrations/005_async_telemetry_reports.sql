CREATE TABLE IF NOT EXISTS public.async_telemetry_reports (
    task_id UUID PRIMARY KEY,
    start_utc TIMESTAMPTZ NOT NULL,
    end_utc TIMESTAMPTZ NOT NULL,
    attempts INTEGER NOT NULL,
    lease_token UUID,
    lease_until TIMESTAMPTZ,
    result JSON,
    CONSTRAINT chk_async_report_range CHECK (end_utc > start_utc),
    CONSTRAINT chk_async_report_attempts CHECK (attempts >= 0 AND attempts <= 4),
    CONSTRAINT chk_async_report_lease CHECK (
        (lease_token IS NULL AND lease_until IS NULL) OR
        (lease_token IS NOT NULL AND lease_until IS NOT NULL)
    )
);

ALTER TABLE public.async_telemetry_reports ENABLE ROW LEVEL SECURITY;
