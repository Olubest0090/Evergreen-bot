-- Guild-level bot settings (recruit / multi-server config).
-- Run once in Supabase SQL editor.

CREATE TABLE IF NOT EXISTS guild_settings (
    guild_id        BIGINT PRIMARY KEY,
    main_server_id  BIGINT,
    milcom_guild_id BIGINT,
    alliance_website_url TEXT,
    milcom_invite_url    TEXT,
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

ALTER TABLE guild_settings ENABLE ROW LEVEL SECURITY;

-- Service role bypasses RLS; no public policies needed.
COMMENT ON TABLE guild_settings IS 'Evergreen bot multi-server + recruit config per guild';
