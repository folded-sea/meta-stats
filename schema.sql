CREATE TABLE IF NOT EXISTS videos (
    platform TEXT NOT NULL,
    video_id TEXT NOT NULL,
    account_id TEXT NOT NULL,
    caption TEXT,
    permalink TEXT,
    published_at TEXT,
    length_sec REAL,
    first_seen_at TEXT NOT NULL,
    PRIMARY KEY (platform, video_id)
);

CREATE TABLE IF NOT EXISTS metric_snapshots (
    platform TEXT NOT NULL,
    video_id TEXT NOT NULL,
    snapshot_date TEXT NOT NULL,
    metric TEXT NOT NULL,
    value_num REAL,
    value_json TEXT,
    fetched_at TEXT NOT NULL,
    PRIMARY KEY (platform, video_id, snapshot_date, metric)
);

CREATE INDEX IF NOT EXISTS idx_metric_snapshots_date
    ON metric_snapshots (snapshot_date, platform);

CREATE TABLE IF NOT EXISTS video_utm (
    platform TEXT NOT NULL,
    video_id TEXT NOT NULL,
    utm_content TEXT NOT NULL,
    PRIMARY KEY (platform, video_id)
);

CREATE TABLE IF NOT EXISTS umami_daily (
    website_id TEXT NOT NULL,
    date TEXT NOT NULL,
    utm_content TEXT NOT NULL,
    visitors INTEGER,
    visits INTEGER,
    views INTEGER,
    PRIMARY KEY (website_id, date, utm_content)
);

CREATE INDEX IF NOT EXISTS idx_umami_daily_utm_date
    ON umami_daily (utm_content, date);

CREATE TABLE IF NOT EXISTS umami_range (
    website_id TEXT NOT NULL,
    start_date TEXT NOT NULL,
    end_date TEXT NOT NULL,
    utm_content TEXT NOT NULL,
    visitors INTEGER,
    visits INTEGER,
    views INTEGER,
    PRIMARY KEY (website_id, start_date, end_date, utm_content)
);

CREATE INDEX IF NOT EXISTS idx_umami_range_utm
    ON umami_range (utm_content, start_date, end_date);

CREATE TABLE IF NOT EXISTS runs (
    run_id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL,
    videos_ok INTEGER NOT NULL DEFAULT 0,
    videos_failed INTEGER NOT NULL DEFAULT 0,
    error_summary TEXT
);
