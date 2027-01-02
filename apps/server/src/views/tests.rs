use super::*;
use serde_json::json;

#[test]
fn task_status_comes_from_the_current_occurrence() -> Result<(), ApiError> {
    let item = task(&json!({
        "id": "recurring", "title": "週次報告", "status": "todo",
        "effective_status": "waiting_next_occurrence", "description_excerpt": "今週の集計",
        "description": "非表示の本文", "project_name": "開発"
    }))?;
    assert_eq!(item.status, "waiting_next_occurrence");
    assert_eq!(item.source, "開発");
    assert_eq!(item.body, "今週の集計");
    assert_eq!(item.version, None);
    assert!(matches!(
        task(&json!({"id":"1","title":"会議","status":"todo"})),
        Err(ApiError::Upstream)
    ));
    assert_eq!(literal_pattern(r"41_AoiTalk 50%\x"), r"41\_AoiTalk 50\%\\x");
    Ok(())
}

#[test]
fn authorized_rows_are_filtered_before_truncation() -> Result<(), ApiError> {
    let rows = [
        json!({"id":"a","name":"別件","is_completed":false,"metadata":{"repo_path":"AOITALK"}}),
        json!({"id":"b","name":"AoiTalk","is_completed":true,"description":null}),
        json!({"id":"c","name":"計画","description":"aoitalk","is_completed":false}),
    ];
    let page = project(&rows, project_item, "AOITALK", 1, false)?;
    assert!(page.has_more);
    assert_eq!(page.items.len(), 1);
    assert_eq!(page.items[0].id, "b");
    assert_eq!(page.items[0].status, "completed");
    let page = project(&rows, project_item, "AOITALK", 2, false)?;
    assert!(!page.has_more);
    assert_eq!(page.items[1].id, "c");
    Ok(())
}

#[test]
fn sparse_chat_pages_advance_by_raw_offset_and_reject_loops() -> Result<(), ApiError> {
    let page = project(&[], session, "", 5, true)?;
    assert!(page.items.is_empty() && page.has_more);
    assert_eq!(next_offset(&json!({"next_offset":10}), 5)?, 10);
    for cursor in [json!(5), json!(-1), json!(null)] {
        assert!(matches!(
            next_offset(&json!({"next_offset":cursor}), 5),
            Err(ApiError::Upstream)
        ));
    }
    Ok(())
}

#[test]
fn chat_search_retains_multiple_hits_and_excludes_internal_context() -> Result<(), ApiError> {
    let rows = [
        json!({"id":"message:m1","session_id":"s","snippet":"本文1","history_status":"working","context":{"secret":true}}),
        json!({"id":"message:m2","session_id":"s","snippet":"本文2","created_at":"2026-02-01","last_activity":"2026-02-02"}),
    ];
    let page = project(&rows, conversation_hit, "", 50, false)?;
    assert_eq!(page.items.len(), 2);
    assert_eq!(page.items[0].status, "working");
    assert_eq!(page.items[0].session_id.as_deref(), Some("s"));
    assert_eq!(page.items[0].body, "本文1");
    assert_eq!(page.items[1].id, "message:m2");
    assert_eq!(page.items[1].updated_at, "2026-02-01");
    let chat = session(
        &json!({"id":"s","title":null,"character_name":"葵","current_summary":"📆".repeat(1025)}),
    )?;
    assert_eq!(chat.title, "無題の会話");
    assert_eq!(chat.source, "葵");
    let page = project(
        &[json!({"id":"s","current_summary":"📆".repeat(1025)})],
        session,
        "",
        1,
        false,
    )?;
    assert_eq!(page.items[0].body, format!("{}…", "📆".repeat(1024)));
    Ok(())
}

#[test]
fn docs_use_only_readable_metadata_and_have_no_fabricated_revision() -> Result<(), ApiError> {
    let doc = document(
        &json!({"id":"node","title":"保留","parent_title":"計画","tags":["試験","QA"],"body":"非表示"}),
    )?;
    assert_eq!(doc.source, "計画");
    assert_eq!(doc.body, "#試験 #QA");
    assert!(doc.status.is_empty() && doc.updated_at.is_empty());
    assert_eq!(doc.version, None);
    Ok(())
}

#[test]
fn card_search_uses_the_summary_and_never_the_body() -> Result<(), ApiError> {
    let rows = [
        json!({"id":"s1","card_id":"j1","title":"先行","status":"failed","updated_at":"2026-12-29","body":"内部の作業内容"}),
        json!({"id":"s2","card_id":"j2","title":"後続","status":"cancelled","updated_at":"2026-12-30","line":"作業中止"}),
    ];
    let page = project(&rows, card, "作業", 1, false)?;
    assert_eq!(page.items.len(), 1);
    assert_eq!(page.items[0].id, "j2");
    assert_eq!(page.items[0].session_id.as_deref(), Some("s2"));
    assert_eq!(page.items[0].body, "作業中止");
    assert_eq!(page.items[0].updated_at, "2026-12-30");
    assert_eq!(page.items[0].status, "cancelled");
    assert!(!page.has_more);
    assert!(matches!(
        array(&json!({"error":"failure"})),
        Err(ApiError::Upstream)
    ));
    Ok(())
}
