//! Vellium 49be0c0 の server/db/schema.ts にある Character Engine の11表。
//! messages の索引と SQLite FTS5 は対象外。41 の binding や会話表とは結合しない。

/// 合成データ専用の PostgreSQL 接続で、明示的なトランザクション内で一括実行する。
/// 検証クエリも同じ接続で pg_temp.ce_* を明示し、終わったらロールバックする。
/// 同名の一時表が既にあれば失敗する。永続マイグレーションには使用しない。
pub const SYNTHETIC_SCHEMA_SQL: &str = include_str!("schema.sql");

#[cfg(test)]
mod tests {
    use super::SYNTHETIC_SCHEMA_SQL;

    const TABLE_KEYS: [(&str, &str); 11] = [
        ("ce_profiles", "character_id TEXT PRIMARY KEY"),
        ("ce_sessions", "chat_id TEXT PRIMARY KEY"),
        ("ce_memories", "id TEXT PRIMARY KEY"),
        ("ce_embeddings", "PRIMARY KEY (content_hash, model_key)"),
        (
            "ce_events",
            "seq BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY",
        ),
        ("ce_beliefs", "id TEXT PRIMARY KEY"),
        ("ce_goals", "id TEXT PRIMARY KEY"),
        (
            "ce_snapshots",
            "PRIMARY KEY (chat_id, branch_id, character_id)",
        ),
        ("ce_analysis_log", "message_id TEXT PRIMARY KEY"),
        ("ce_runs", "id TEXT PRIMARY KEY"),
        ("ce_retrievals", "message_id TEXT PRIMARY KEY"),
    ];

    #[test]
    fn only_transaction_local_tables_and_their_indexes() {
        let mut statements = SYNTHETIC_SCHEMA_SQL
            .split_terminator(';')
            .map(str::trim)
            .filter(|s| !s.is_empty());
        for (name, key) in TABLE_KEYS {
            let ddl = statements.next().unwrap_or_default();
            assert!(
                ddl.starts_with(&format!("CREATE TEMP TABLE pg_temp.{name} (")),
                "{name}"
            );
            assert!(ddl.ends_with(") ON COMMIT DROP"));
            assert!(
                ddl.lines()
                    .any(|line| line.trim().trim_end_matches(',') == key),
                "{name}"
            );
            assert!(!ddl.contains("REFERENCES"));
        }
        let mut count = 0;
        for index in statements {
            assert!(index.starts_with("CREATE INDEX idx_ce_"));
            assert!(
                TABLE_KEYS
                    .iter()
                    .any(|(name, _)| index.contains(&format!(" ON pg_temp.{name} (")))
            );
            count += 1;
        }
        assert_eq!(count, 13);
    }

    #[test]
    fn preserves_event_identity_and_embedding_encoding() {
        let table = |name: &str| {
            SYNTHETIC_SCHEMA_SQL
                .split(';')
                .find(|s| {
                    s.trim_start()
                        .starts_with(&format!("CREATE TEMP TABLE pg_temp.{name} ("))
                })
                .unwrap_or_default()
        };
        let events = table("ce_events");
        assert!(events.contains("id TEXT NOT NULL UNIQUE,"));
        assert!(events.contains("idempotency_key TEXT NOT NULL UNIQUE,"));
        assert!(events.contains("reverted BOOLEAN NOT NULL DEFAULT FALSE"));
        assert!(events.contains("created_at TIMESTAMPTZ NOT NULL"));
        let embeddings = table("ce_embeddings");
        assert!(embeddings.contains("vector_blob BYTEA NOT NULL"));
        assert!(embeddings.contains("octet_length(vector_blob) = dim::bigint * 4"));
        let memories = table("ce_memories");
        assert!(memories.contains("source_message_ids_json JSONB NOT NULL DEFAULT '[]'::jsonb"));
        assert!(memories.contains("confidence DOUBLE PRECISION NOT NULL DEFAULT 0.9"));
    }
}
