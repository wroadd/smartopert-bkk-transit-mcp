CREATE TABLE IF NOT EXISTS mcp_rate_hits (
    id bigserial PRIMARY KEY,
    identity text NOT NULL,
    hit_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS mcp_rate_hits_identity_hit_at
    ON mcp_rate_hits (identity, hit_at);

CREATE TABLE IF NOT EXISTS mcp_concurrency_leases (
    id uuid PRIMARY KEY,
    identity text NOT NULL,
    expires_at timestamptz NOT NULL
);

CREATE INDEX IF NOT EXISTS mcp_concurrency_leases_expires_at
    ON mcp_concurrency_leases (expires_at);

CREATE INDEX IF NOT EXISTS mcp_concurrency_leases_identity
    ON mcp_concurrency_leases (identity);
