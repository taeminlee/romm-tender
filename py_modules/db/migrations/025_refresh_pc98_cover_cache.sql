UPDATE platform_sync_state SET snapshot_json = NULL, snapshot_since = NULL
WHERE lower(replace(replace(platform_slug, '-', ''), '_', '')) IN ('pc98', 'pc9800');
