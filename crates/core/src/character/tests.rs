use super::*;
use serde_json::{Value, json};

fn scenario(changes: Value) -> ProjectionRequest {
    let scope = json!({"owner_id":"owner","conversation_id":"chat","branch_id":"main"});
    serde_json::from_value(json!({
        "scope":scope, "enabled":true,
        "profile":{"character_id":"a","persona":"落ち着いた司書","traits":{"openness":50},
                   "locked_traits":["agreeableness"],"development_enabled":true},
        "turns":[{
            "scope":scope,"message_id":"msg1","revision":1,"minute":0,"status":"accepted","present":["a","b"],
            "analyses":[{"character_id":"a","source_revision":1,"changes":changes}]
        }]
    })).unwrap()
}

fn memory(text: &str) -> Value {
    json!({"kind":"memory","text":text,"category":"episodic","confidence":85,"importance":35})
}

fn next(input: &mut ProjectionRequest, minute: u32, changes: Value, depends_on: &[usize]) {
    let mut turn = scenario(changes).turns.remove(0);
    turn.message_id = format!("msg{}", input.turns.len() + 1);
    turn.minute = minute;
    turn.analyses[0].depends_on = depends_on
        .iter()
        .map(|i| input.turns[*i].source())
        .collect();
    input.turns.push(turn);
}

fn attach_summary(input: &mut ProjectionRequest) {
    input.summary = Some(Summary {
        scope: input.scope.clone(),
        sources: input.turns.iter().map(Turn::source).collect(),
    });
}

#[test]
fn state_replays_into_private_japanese_context_without_mutating_the_profile() {
    let mut input = scenario(json!([
        memory("海辺で鍵を拾った"),
        {"kind":"emotion","emotion":"joy","delta":70},
        {"kind":"relationship","target":"b","attitude":"trust","delta":25},
        {"kind":"goal","id":"return","text":"鍵を返す","completed":false},
        {"kind":"belief","basis":"suspicion","text":"管理人が持ち主かもしれない","confidence":35}
    ]));
    next(&mut input, 1, json!([memory("図書館の刻印")]), &[]);
    next(
        &mut input,
        2,
        json!([
            {"kind":"reflection","text":"見慣れたものにも手掛かりがある"},
            {"kind":"development","trait_name":"openness","delta":5},
            {"kind":"development","trait_name":"agreeableness","delta":3}
        ]),
        &[0, 1],
    );
    let result = project(&input).unwrap();
    let restored = serde_json::from_slice(&serde_json::to_vec(&input).unwrap()).unwrap();
    assert_eq!(result, project(&restored).unwrap());
    for text in [
        "司書",
        "海辺",
        "喜び",
        "信頼",
        "鍵を返す",
        "疑念",
        "手掛かり",
        "以前より強まった",
    ] {
        assert!(result.notes.contains(text), "missing {text}");
    }
    assert_eq!(input.profile.traits[&Trait::Openness], 50);
    assert_eq!(result.state.traits[&Trait::Openness], 55);
    assert!(!result.state.traits.contains_key(&Trait::Agreeableness));
    assert_eq!(result.state.memories[1].source, input.turns[1].source());
    assert_eq!(result.state.reflections[0].source, input.turns[2].source());

    next(
        &mut input,
        3,
        json!([
            {"kind":"goal","id":"return","text":"鍵を返した","completed":true}
        ]),
        &[],
    );
    let completed = project(&input).unwrap();
    assert!(!completed.notes.contains("未解決"));
    assert_eq!(completed.state.goals["return"].source.message_id, "msg4");
}

#[test]
fn recorded_attendance_limits_messages_summaries_attachments_and_helper_dependencies() {
    let mut input = scenario(json!([
        memory("扉の暗証番号"),
        {"kind":"belief","basis":"secret","text":"地下室","confidence":100}
    ]));
    next(&mut input, 1, json!([memory("地下室の地図")]), &[0]);
    next(&mut input, 2, json!([memory("地下室の本")]), &[1]);
    next(&mut input, 3, json!([memory("公園に着いた")]), &[]);
    attach_summary(&mut input);
    assert!(project(&input).unwrap().may_use_shared_summary);
    for presence in [vec![], vec!["b".to_owned()]] {
        input.turns[0].present = presence;
        let result = project(&input).unwrap();
        assert!(!result.may_use_shared_summary);
        assert_eq!(result.visible_message_ids, ["msg4"]);
        assert!(!result.notes.contains("地下室"));
        assert_eq!(result.state.memories.len(), 1);
        assert!(result.state.beliefs.is_empty());
    }
}

#[test]
fn simultaneous_witnesses_do_not_share_subjective_state() {
    let mut input = scenario(json!([
        {"kind":"relationship","target":"b","attitude":"trust","delta":45},
        {"kind":"belief","basis":"secret","text":"鍵の隠し場所","confidence":100}
    ]));
    input.profile.character_id = "b".into();
    let result = project(&input).unwrap();
    assert_eq!(result.visible_message_ids, ["msg1"]);
    assert!(result.state.relationships.is_empty());
    assert!(!result.notes.contains("隠し場所"));
}

#[test]
fn fork_keeps_the_prefix_and_invalidates_stale_dependencies_after_edit_or_removal() {
    let mut parent = scenario(json!([memory("海辺")]));
    next(&mut parent, 1, json!([memory("潮風")]), &[0]);
    next(&mut parent, 2, json!([memory("舟")]), &[1]);
    attach_summary(&mut parent);
    let mut branch = parent.fork("山".into(), &parent.turns[1].source()).unwrap();
    assert!(!project(&branch).unwrap().notes.contains("舟"));
    assert!(project(&branch).unwrap().notes.contains("潮風"));
    branch.turns[0].revision = 2;
    assert!(project(&branch).unwrap().state.memories.is_empty());
    assert!(project(&parent).unwrap().notes.contains("舟"));
    branch.turns[0].revision = 1;
    branch.turns[0].analyses[0].forgotten = true;
    assert!(project(&branch).unwrap().visible_message_ids.is_empty());
    for status in [
        Status::Pending,
        Status::Interrupted,
        Status::Deleted,
        Status::Masked,
    ] {
        parent.turns[0].status = status;
        let result = project(&parent).unwrap();
        assert!(result.state.memories.is_empty());
        assert!(!result.may_use_shared_summary);
    }
}

#[test]
fn summary_requires_matching_provenance_and_disabled_engine_produces_no_background() {
    let mut input = scenario(json!([memory("秘密")]));
    assert!(!project(&input).unwrap().may_use_shared_summary);
    attach_summary(&mut input);
    input.turns[0].revision += 1;
    assert!(!project(&input).unwrap().may_use_shared_summary);
    input.turns[0].revision = 1;
    input.enabled = false;
    let result = project(&input).unwrap();
    assert!(!result.may_use_shared_summary);
    assert!(result.notes.is_empty());
    assert_eq!(result.state, CharacterState::default());
}

#[test]
fn short_emotions_and_mood_decay_at_distinct_rates() {
    let mut input = scenario(json!([
        {"kind":"emotion","emotion":"embarrassment","delta":80},
        {"kind":"emotion","emotion":"affection","delta":60}
    ]));
    next(&mut input, 60, json!([]), &[]);
    let state = project(&input).unwrap().state;
    assert!(state.emotions[&Emotion::Embarrassment] < 2.0);
    assert!(state.emotions[&Emotion::Affection] > 50.0);
    assert!((-4.0..-3.0).contains(&state.mood));
}

#[test]
fn retrieval_is_bounded_deduplicated_and_respects_manual_pins() {
    let mut input = scenario(json!([memory("古い切符")]));
    next(&mut input, 10, json!([memory("駅前の桜")]), &[]);
    input.turns[1].analyses[0].pinned = true;
    next(
        &mut input,
        60 * 24 * 40,
        json!([memory("駅前の桜"), memory("満月の夜"), memory("最近")]),
        &[],
    );
    input.query = "満月".into();
    input.profile.persona.clear();
    let result = project(&input).unwrap();
    assert!(result.state.memories[0].archived);
    assert!(!result.state.memories[1].archived);
    assert!(!result.notes.contains("切符"));
    assert_eq!(result.notes.matches("駅前の桜").count(), 1);
    assert!(result.notes.find("満月").unwrap() < result.notes.find("最近").unwrap());
    input.budget_chars = "記憶 \"駅前の桜\"".chars().count();
    assert_eq!(project(&input).unwrap().notes, "記憶 \"駅前の桜\"");
    input.budget_chars = 0;
    assert!(project(&input).unwrap().notes.is_empty());
}

#[test]
fn scope_duplicates_and_untrusted_output_fail_without_a_partial_projection() {
    let mut input = scenario(json!([memory("秘密")]));
    for field in ["owner_id", "conversation_id", "branch_id"] {
        let mut bad = serde_json::to_value(&input).unwrap();
        bad["turns"][0]["scope"][field] = json!("other");
        assert_eq!(
            project(&serde_json::from_value(bad).unwrap()),
            Err(CharacterError::Scope)
        );
    }
    input.turns.push(input.turns[0].clone());
    assert_eq!(project(&input), Err(CharacterError::Timeline));
    input.turns.pop();
    let duplicate = input.turns[0].analyses[0].clone();
    input.turns[0].analyses.push(duplicate);
    assert_eq!(project(&input), Err(CharacterError::Conflict));
    let invalid =
        scenario(json!([memory("事実"),{"kind":"emotion","emotion":"anger","delta":101}]));
    assert_eq!(project(&invalid), Err(CharacterError::Invalid));
    let mut injected = memory("未確認");
    injected["pinned"] = json!(true);
    assert!(serde_json::from_value::<Change>(injected).is_err());
}

#[test]
fn analysis_receives_only_witnessed_sources_and_revalidates_before_applying() {
    let mut input = scenario(json!([memory("庭先")]));
    next(&mut input, 1, json!([memory("私室")]), &[]);
    input.turns[1].present.clear();
    next(&mut input, 2, json!([]), &[]);
    input.turns[2].analyses.clear();
    let ticket = input.prepare_analysis(7, 10).unwrap();
    assert_eq!(
        ticket
            .sources()
            .map(|s| s.message_id.as_str())
            .collect::<Vec<_>>(),
        ["msg1", "msg3"]
    );
    assert_eq!(
        input.accept_analysis(8, ticket, vec![]),
        Err(CharacterError::Stale)
    );
    let ticket = input.prepare_analysis(8, 10).unwrap();
    input.turns[0].revision += 1;
    assert_eq!(
        input.accept_analysis(8, ticket, vec![]),
        Err(CharacterError::Stale)
    );
    let ticket = input.prepare_analysis(9, 10).unwrap();
    let invalid = vec![Change::Emotion {
        emotion: Emotion::Joy,
        delta: 105,
    }];
    assert_eq!(
        input.accept_analysis(9, ticket, invalid),
        Err(CharacterError::Invalid)
    );
    assert!(input.turns[2].analyses.is_empty());
    let ticket = input.prepare_analysis(9, 10).unwrap();
    let view = input
        .accept_analysis(
            9,
            ticket,
            vec![serde_json::from_value(memory("鳥の声")).unwrap()],
        )
        .unwrap();
    assert!(view.notes.contains("鳥の声"));
    assert_eq!(
        input.prepare_analysis(10, 10),
        Err(CharacterError::Conflict)
    );
    input.turns[0].status = Status::Deleted;
    assert!(project(&input).unwrap().state.memories.is_empty());
}

#[test]
fn development_requires_distinct_evidence_and_remains_bounded() {
    let mut input = scenario(json!([memory("森")]));
    next(&mut input, 1, json!([memory("海")]), &[]);
    let growth = json!([{"kind":"development","trait_name":"openness","delta":5}]);
    next(&mut input, 2, growth.clone(), &[0, 0]);
    assert!(project(&input).unwrap().state.development.is_empty());
    for minute in 3..20 {
        next(&mut input, minute, growth.clone(), &[0, 1]);
    }
    assert_eq!(project(&input).unwrap().state.traits[&Trait::Openness], 70);
    input.profile.development_enabled = false;
    assert_eq!(project(&input).unwrap().state.traits[&Trait::Openness], 50);
}

#[test]
fn forgotten_analysis_cannot_advance_subjective_time() {
    let mut input = scenario(json!([{"kind":"emotion","emotion":"joy","delta":70}]));
    let expected = project(&input).unwrap();
    next(&mut input, 10_000, json!([memory("古いメモ")]), &[]);
    input.turns[1].analyses[0].forgotten = true;
    assert_eq!(project(&input).unwrap(), expected);
}

#[test]
fn long_history_keeps_private_context_bounded_and_retrieves_a_single_character() {
    let mut input = scenario(json!([memory("紛失した鍵")]));
    input.query = "鍵".into();
    input.profile.persona.clear();
    for i in 1..1024 {
        next(
            &mut input,
            i,
            json!([memory(&format!("本棚の整理 {i}"))]),
            &[],
        );
    }
    input.turns[1023].analyses.clear();
    let window = input.prepare_analysis(1, usize::MAX).unwrap();
    assert_eq!(window.sources().count(), 65);
    assert_eq!(window.sources().next().unwrap().message_id, "msg960");
    let view = project(&input).unwrap();
    assert!(view.notes.starts_with("記憶 \"紛失した鍵\""));
    assert_eq!(
        view.state.memories.iter().filter(|m| m.recalled).count(),
        12
    );
}

proptest::proptest! {
    #[test]
    fn absent_turns_cannot_change_the_speakers_state(
        new_text in ".{1,40}", minute in 0..=u32::MAX, budget in 0..4096usize
    ) {
        let mut input = scenario(json!([memory("図書館")]));
        input.budget_chars = budget;
        let before = project(&input).unwrap();
        next(&mut input, minute, json!([memory(&new_text)]), &[]);
        input.turns[1].present = vec!["b".into()];
        let after = project(&input).unwrap();
        proptest::prop_assert!(after.notes.chars().count() <= budget);
        proptest::prop_assert_eq!(before, after);
    }
}
