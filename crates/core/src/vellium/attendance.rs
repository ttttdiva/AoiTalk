//! Vellium 49be0c0, server/modules/characterEngine/attendance.ts.
//! Attendance filters an already authorized timeline. It cannot grant access.

use crate::character::{self, CharacterError, Projection, ProjectionRequest, Scope};

/// Source semantics for legacy history and drafts. Only a missing snapshot
/// consults current attendance. A stored JSON null is a malformed snapshot.
pub fn was_present(
    recorded: Option<&str>,
    character_id: &str,
    absent_character_ids: &[String],
) -> bool {
    match recorded {
        None => !absent_character_ids.iter().any(|id| id == character_id),
        Some(raw) => serde_json::from_str::<Vec<serde_json::Value>>(raw)
            .is_ok_and(|ids| ids.iter().any(|id| id.as_str() == Some(character_id))),
    }
}

/// Bind a private replay to the independently resolved scope and speaker.
/// AoiTalk accepted turns require recorded presence even for legacy data.
/// Keep the full timeline for dependency and shared summary checks.
pub fn project_for(
    scope: &Scope,
    character_id: &str,
    input: &ProjectionRequest,
) -> Result<Projection, CharacterError> {
    if scope != &input.scope || character_id != input.profile.character_id {
        return Err(CharacterError::Scope);
    }
    character::project(input)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn recorded_attendance_survives_departure_and_return() {
        for absent in [vec!["P".to_owned()], vec!["A".to_owned()], vec![]] {
            let recorded = Some(r#"[1, null, "A", ["P"]]"#);
            assert!(was_present(recorded, "A", &absent));
            assert!(!was_present(recorded, "P", &absent));
            assert!(!was_present(recorded, "1", &absent));
        }
        assert!(was_present(None, "A", &["P".into()]));
        assert!(!was_present(None, "P", &["P".into()]));
        for raw in ["", "null", "[]", r#""A""#, r#"{"A":true}"#, r#"["A","#] {
            assert!(!was_present(Some(raw), "A", &[]));
        }
    }

    #[test]
    fn private_replay_is_bound_to_one_speaker_and_scope() -> Result<(), Box<dyn std::error::Error>>
    {
        let scope = json!({"owner_id":"u","conversation_id":"c","branch_id":"b"});
        let mut input: ProjectionRequest = serde_json::from_value(json!({
            "scope":scope,"enabled":true,"profile":{"character_id":"A","persona":""},
            "turns":[
                {"scope":scope,"message_id":"one","revision":1,"minute":0,"status":"accepted",
                 "present":["A"],"analyses":[{"character_id":"A","source_revision":1,
                   "changes":[{"kind":"memory","category":"episodic","confidence":95,"importance":80,"text":"A私記"}]}]},
                {"scope":scope,"message_id":"two","revision":1,"minute":1,"status":"accepted",
                 "present":["P"]},
                {"scope":scope,"message_id":"unknown","revision":1,"minute":2,"status":"accepted"}
            ]
        }))?;
        let scope = input.scope.clone();
        let a = project_for(&scope, "A", &input)?;
        assert_eq!(a.visible_message_ids, ["one"]);
        assert!(a.notes.contains("A私記"));
        let replay = serde_json::from_slice(&serde_json::to_vec(&input)?)?;
        assert_eq!(project_for(&scope, "A", &replay)?, a);
        assert_eq!(
            project_for(&scope, "P", &replay),
            Err(CharacterError::Scope)
        );
        for other in [
            Scope {
                owner_id: "v".into(),
                ..scope.clone()
            },
            Scope {
                conversation_id: "d".into(),
                ..scope.clone()
            },
            Scope {
                branch_id: "f".into(),
                ..scope.clone()
            },
        ] {
            assert_eq!(
                project_for(&other, "A", &replay),
                Err(CharacterError::Scope)
            );
        }
        input.profile.character_id = "P".into();
        let p = project_for(&scope, "P", &input)?;
        assert_eq!(p.visible_message_ids, ["two"]);
        assert!(!p.notes.contains("A私記"));
        Ok(())
    }
}
