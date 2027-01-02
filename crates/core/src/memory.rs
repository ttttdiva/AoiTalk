//! Personal memory is a projection of authorized evidence. The source row and
//! its revision chain stay with the writer. No clock or database in this crate.
use chrono::NaiveDateTime;
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::HashSet;
use thiserror::Error;

#[derive(Debug, Deserialize)]
pub struct Memory {
    pub id: String,
    pub user_id: Option<String>,
    pub scope_type: String,
    pub scope_id: Option<String>,
    pub status: String,
    pub source_type: String,
    pub memory_type: String,
    pub title: Option<String>,
    pub content: String,
    pub updated_at: String,
    pub expires_at: Option<NaiveDateTime>,
    pub version: u64,
    pub structured_data: Value,
    pub supersedes_id: Option<String>,
}

#[derive(Debug, Deserialize, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
#[schemars(rename = "MemoryCorrection")]
pub struct Correction {
    pub content: String,
    pub version: u64,
}

#[derive(Debug, Error, PartialEq)]
pub enum MemoryError {
    #[error("対象の記憶を確認できません")]
    Hidden,
    #[error("記憶が更新されています")]
    Conflict,
    #[error("訂正内容または記憶の形式を確認してください")]
    Invalid,
}

impl Memory {
    pub fn current_for(&self, actor: &str, now: NaiveDateTime) -> bool {
        !actor.trim().is_empty()
            && self.user_id.as_deref() == Some(actor)
            && self.scope_type == "user"
            && self.scope_id.as_deref() == Some(actor)
            && self.status == "active"
            && self.expires_at.is_none_or(|end| end > now)
    }

    pub fn editable_version(&self) -> Option<u64> {
        let data = self.structured_data.as_object()?;
        (self.version > 0
            && !data.contains_key("personal_fact")
            && !data.contains_key("experience"))
        .then_some(self.version)
    }

    pub fn check_correction(
        &self,
        actor: &str,
        now: NaiveDateTime,
        correction: &Correction,
    ) -> Result<(), MemoryError> {
        if self.user_id.as_deref() == Some(actor)
            && self.scope_type == "user"
            && self.scope_id.as_deref() == Some(actor)
            && self.status == "superseded"
        {
            return Err(MemoryError::Conflict);
        }
        if !self.current_for(actor, now) {
            return Err(MemoryError::Hidden);
        }
        if self.editable_version().is_none()
            || correction.content.trim().is_empty()
            || correction.content.contains('\0')
        {
            return Err(MemoryError::Invalid);
        }
        if self.version != correction.version {
            return Err(MemoryError::Conflict);
        }
        Ok(())
    }
}

/// Input order is the writer's pinned / importance / recency order. Never
/// collapse two facts just because their texts or labels happen to match.
pub fn personal<'a>(
    rows: &'a [Memory],
    actor: &str,
    now: NaiveDateTime,
    query: &str,
    limit: usize,
) -> Vec<&'a Memory> {
    let mut seen = HashSet::new();
    let query = query.trim().to_lowercase();
    rows.iter()
        .filter(|r| r.current_for(actor, now))
        .filter(|r| seen.insert(&r.id))
        .filter(|r| {
            query.is_empty()
                || r.title
                    .as_deref()
                    .is_some_and(|v| v.to_lowercase().contains(&query))
                || r.content.to_lowercase().contains(&query)
                || r.memory_type.to_lowercase().contains(&query)
        })
        .take(limit)
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    use proptest::prelude::*;
    use serde_json::json;

    fn instant() -> NaiveDateTime {
        "2026-12-13T00:00:00".parse().unwrap()
    }
    fn row() -> Memory {
        serde_json::from_value(json!({"id":"a","user_id":"u","scope_type":"user","scope_id":"u","status":"active",
            "source_type":"manual","memory_type":"fact","content":"AoiTalk のメモ","updated_at":"t","version":2,"structured_data":{}})).unwrap()
    }

    #[test]
    fn provenance_and_order_survive_search() {
        let mut other = row();
        other.id = "b".into();
        let rows = [row(), row(), other];
        let selected = personal(&rows, "u", instant(), " AOITALK ", 10);
        assert_eq!(
            selected.iter().map(|r| r.id.as_str()).collect::<Vec<_>>(),
            ["a", "b"]
        );
        assert_eq!(personal(&rows, "u", instant(), "メモ", 1).len(), 1);
        assert!(personal(&rows, "u", instant(), "なし", 1).is_empty());
    }

    #[test]
    fn supersession_expiry_and_structured_records() {
        let mut m = row();
        let c = Correction {
            content: "訂正".into(),
            version: 2,
        };
        assert_eq!(m.check_correction("u", instant(), &c), Ok(()));
        m.version += 1;
        assert_eq!(
            m.check_correction("u", instant(), &c),
            Err(MemoryError::Conflict)
        );
        m.structured_data = json!({"personal_fact":{}});
        assert_eq!(m.editable_version(), None);
        m.structured_data = json!({"experience":{"place":"東京"}});
        assert_eq!(m.editable_version(), None);
        m.expires_at = Some(instant());
        assert!(!m.current_for("u", instant()));
        m.expires_at = None;
        for value in ["candidate", "superseded", "forgotten", "rejected"] {
            m.status = value.into();
            assert!(!m.current_for("u", instant()));
        }
    }

    proptest! {
        #[test]
        fn cannot_cross_owners_or_scopes(owner in "[a-z]{0,8}", scope in "[a-z]{0,8}", kind in "[a-z]{0,8}") {
            let mut m=row();
            m.user_id=Some(owner.clone());
            m.scope_id=Some(scope.clone());
            m.scope_type=kind.clone();
            prop_assert_eq!(m.current_for("u",instant()),owner=="u" && scope=="u" && kind=="user");
        }
    }
}
