-- Migration: 003_job_runs.sql
-- Description: Track nightly job orchestration independently from pipeline execution logs.

CREATE TABLE IF NOT EXISTS public.job_runs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    job_name TEXT NOT NULL,
    target_date DATE NOT NULL,
    status TEXT NOT NULL,
    started_at TIMESTAMPTZ,
    finished_at TIMESTAMPTZ,
    error_message TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT chk_job_runs_status
        CHECK (status IN ('pending', 'processing', 'completed', 'failed')),
    CONSTRAINT chk_job_runs_finished_after_started
        CHECK (finished_at IS NULL OR (started_at IS NOT NULL AND finished_at >= started_at))
);

CREATE INDEX IF NOT EXISTS idx_job_runs_job_name_target_date
    ON public.job_runs (job_name, target_date);

-- A processing row is the distributed lock for this job name.
CREATE UNIQUE INDEX IF NOT EXISTS uq_job_runs_processing_job_name
    ON public.job_runs (job_name)
    WHERE status = 'processing';

-- Prevent a retry from passing the completed-date check during a concurrent finish.
CREATE UNIQUE INDEX IF NOT EXISTS uq_job_runs_active_or_completed_date
    ON public.job_runs (job_name, target_date)
    WHERE status IN ('processing', 'completed');

COMMENT ON TABLE public.job_runs IS
    'Execution state for background job orchestration; separate from reporting.pipeline_execution_logs.';
COMMENT ON COLUMN public.job_runs.status IS
    'Valid states: pending, processing, completed, failed. A processing row is the job lock.';

ALTER TABLE public.job_runs ENABLE ROW LEVEL SECURITY;
