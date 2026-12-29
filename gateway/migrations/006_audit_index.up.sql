CREATE INDEX IF NOT EXISTS idx_audit_logs_action_id ON audit_logs(action,id DESC);
