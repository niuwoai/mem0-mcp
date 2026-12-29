CREATE INDEX IF NOT EXISTS idx_export_jobs_status_updated_at ON export_jobs(status,updated_at);
