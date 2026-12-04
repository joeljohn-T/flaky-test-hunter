-- Idempotent schema: applied at every api/worker start by app.db.migrate().
CREATE TABLE IF NOT EXISTS test_results (
    id           BIGSERIAL PRIMARY KEY,
    repo         TEXT        NOT NULL,           -- "owner/name"
    run_id       BIGINT      NOT NULL,
    run_attempt  INT         NOT NULL DEFAULT 1,
    commit_sha   TEXT        NOT NULL,
    branch       TEXT,
    test_id      TEXT        NOT NULL,           -- classname::name
    status       TEXT        NOT NULL CHECK (status IN ('passed','failed','skipped')),
    duration_s   DOUBLE PRECISION NOT NULL DEFAULT 0,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- variant: which report a result came from (e.g. one matrix leg's artifact).
ALTER TABLE test_results ADD COLUMN IF NOT EXISTS variant TEXT NOT NULL DEFAULT '';
-- idempotency: re-processing the same report can never double count.
-- (Older databases had this without `variant`; replace that constraint.)
ALTER TABLE test_results DROP CONSTRAINT IF EXISTS test_results_repo_run_id_run_attempt_test_id_key;
CREATE UNIQUE INDEX IF NOT EXISTS uq_tr_result
    ON test_results (repo, run_id, run_attempt, variant, test_id);
CREATE INDEX IF NOT EXISTS idx_tr_repo_test   ON test_results (repo, test_id, variant);
CREATE INDEX IF NOT EXISTS idx_tr_repo_commit ON test_results (repo, commit_sha, test_id);
CREATE INDEX IF NOT EXISTS idx_tr_run         ON test_results (repo, run_id, run_attempt);

-- One row per workflow run attempt, for "CI time wasted" and flake-rate metrics.
CREATE TABLE IF NOT EXISTS ci_runs (
    repo         TEXT        NOT NULL,
    run_id       BIGINT      NOT NULL,
    run_attempt  INT         NOT NULL,
    commit_sha   TEXT        NOT NULL,
    branch       TEXT,
    event        TEXT,
    conclusion   TEXT,
    duration_s   DOUBLE PRECISION NOT NULL DEFAULT 0,
    html_url     TEXT,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (repo, run_id, run_attempt)
);

CREATE TABLE IF NOT EXISTS quarantine (
    repo        TEXT NOT NULL,
    test_id     TEXT NOT NULL,
    pr_url      TEXT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (repo, test_id)
);

-- The single bot comment we keep up to date on each PR.
CREATE TABLE IF NOT EXISTS pr_comments (
    repo        TEXT   NOT NULL,
    pr_number   INT    NOT NULL,
    comment_id  BIGINT NOT NULL,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (repo, pr_number)
);
