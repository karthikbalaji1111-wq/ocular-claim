-- Create LOGIN roles claimreview_api, claimreview_analysis, claimreview_delivery first.
-- Apply as the migration owner after migrations.
GRANT USAGE ON SCHEMA public TO claimreview_api, claimreview_analysis, claimreview_delivery;
GRANT SELECT, INSERT ON claims, photos, dispositions, idempotency, audit TO claimreview_api;
GRANT UPDATE (evidence_revision) ON claims TO claimreview_api;
GRANT SELECT ON assessments, worker_health TO claimreview_api;
GRANT SELECT, INSERT ON jobs TO claimreview_api;
GRANT SELECT ON claims, photos, dispositions TO claimreview_analysis;
GRANT SELECT, INSERT, UPDATE ON worker_health TO claimreview_analysis;
GRANT DELETE ON worker_health TO claimreview_analysis;
GRANT INSERT ON assessments, audit TO claimreview_analysis;
GRANT SELECT ON claims, dispositions, assessments TO claimreview_delivery;
GRANT INSERT ON audit TO claimreview_delivery;
GRANT SELECT, UPDATE ON jobs TO claimreview_analysis, claimreview_delivery;
GRANT USAGE, SELECT ON SEQUENCE audit_id_seq TO claimreview_api, claimreview_analysis, claimreview_delivery;
GRANT UPDATE (status,completed_at,manual_takeover_at,lease_token,lease_until,last_error) ON jobs TO claimreview_api;
GRANT SELECT ON job_attempts TO claimreview_api;
GRANT UPDATE (finished_at,outcome,error_code) ON job_attempts TO claimreview_api;
GRANT SELECT, INSERT, UPDATE ON job_attempts TO claimreview_analysis, claimreview_delivery;
GRANT SELECT ON schema_migrations TO claimreview_api, claimreview_analysis, claimreview_delivery;
