//! Compare every output field against scripts/vellium_golden.mjs.
use super::{
    attendance, emotions as e, lifecycle::*, lorebooks, personality as p, prompt, retrieval,
    settings,
};
use serde_json::{Value, json};

fn compare(path: &str, actual: &Value, expected: &Value) {
    if let Some(decimal) = expected["$f64"].as_str() {
        assert_eq!(
            actual.as_f64(),
            Some(
                decimal
                    .parse::<f64>()
                    .unwrap_or_else(|_| panic!("invalid reference at {path}"))
            ),
            "{path}"
        );
        return;
    }
    match (actual, expected) {
        (Value::Object(a), Value::Object(b)) => {
            assert_eq!(
                a.len(),
                b.len(),
                "{path}: keys {:?} vs {:?}",
                a.keys(),
                b.keys()
            );
            for (key, value) in b {
                assert!(a.contains_key(key), "{path}.{key} missing");
                compare(&format!("{path}.{key}"), &a[key], value);
            }
        }
        (Value::Array(a), Value::Array(b)) => {
            assert_eq!(a.len(), b.len(), "{path}");
            for (k, (x, y)) in a.iter().zip(b).enumerate() {
                compare(&format!("{path}[{k}]"), x, y);
            }
        }
        (Value::Number(a), Value::Number(b)) => assert_eq!(a.as_f64(), b.as_f64(), "{path}"),
        _ => assert_eq!(actual, expected, "{path}"),
    }
}

#[test]
fn pinned_typescript_reference() -> Result<(), Box<dyn std::error::Error>> {
    let fixture: Value = serde_json::from_str(include_str!("golden.json"))?;
    assert_eq!(
        fixture["revision"],
        "49be0c0b3bf6c82b7bd429059db486c9a884d233"
    );
    let input = &fixture["input"];
    let profile = settings::normalize_profile("A", &input["profile"], input["date"].as_str());
    let configs: Vec<_> = input["settings"]
        .as_array()
        .ok_or("settings")?
        .iter()
        .map(settings::normalize_settings)
        .collect();
    let baseline = e::derive_baseline(&profile["traits"], &profile["baseline"]);
    let sensitivity = e::derive_sensitivity(&profile["traits"], &profile["sensitivity"]);
    let frozen: Vec<String> = serde_json::from_value(input["frozen"].clone())?;
    let change = e::apply_emotion_event(
        &e::initial_emotion_state(&baseline),
        &input["event"],
        &json!({"sensitivity":sensitivity,"globalSensitivity":1,"inertia":profile["inertia"],"thinSkin":profile["thinSkin"],"frozen":frozen}),
    );
    let after = e::decay_emotions(&change["state"], 12., &frozen);
    let ctx = p::RelationshipContext::default();
    let relation = p::decay_relationship(
        &p::apply_relationship_event(
            &p::new_relationship("user", "Robin", &json!({})),
            &input["deltas"],
            1.,
            "約束を守った",
            &ctx,
        ),
        8.,
        &ctx,
    );
    let cases: Vec<(Option<String>, String, Vec<String>)> =
        serde_json::from_value(input["recorded"].clone())?;
    let presence: Vec<_> = cases
        .iter()
        .map(|(rec, id, away)| attendance::was_present(rec.as_deref(), id, away))
        .collect();
    let scored = retrieval::score_memories(
        input["memories"].as_array().ok_or("memories")?,
        &input["query"],
    );
    let selected = retrieval::select_memories(&scored, &json!({"topK":2,"promptMessageIds":[]}));
    let order: Vec<String> = serde_json::from_value(input["sceneOrder"].clone())?;
    let system = prompt::build_system_prompt(&input["prompt"], &order);
    let messages = prompt::build_message_array(
        &system,
        input["timeline"].as_array().ok_or("timeline")?,
        "夕方",
        "前回の会話",
        "葵",
        "海",
        "",
    );
    let mut engine = Lifecycle::default();
    let branch = WorkScope {
        chat_id: "chat".into(),
        branch_id: Some("old".into()),
        ..Default::default()
    };
    let old = engine.register(branch.clone(), WorkKind::Background, None);
    let other = engine.register(
        WorkScope {
            branch_id: Some("other".into()),
            ..branch.clone()
        },
        WorkKind::Background,
        None,
    );
    engine.invalidate(&branch);
    let replacement = engine.register(branch, WorkKind::Background, None);
    let active = || {
        [
            old.is_current(),
            other.is_current(),
            replacement.is_current(),
        ]
    };
    let first = active();
    engine.invalidate(&WorkScope::default());
    let lifecycle = [first, active()];
    for job in [&old, &other, &replacement] {
        engine.finish(job);
    }
    let engine_config = settings::normalize_settings(&input["enabled"]);
    let options = json!({"profile":profile,"engine":engine_config,"name":"葵","frozen":frozen});
    let events = input["events"].as_array().ok_or("events")?;
    let deleted: Vec<_> = events
        .iter()
        .filter(|row| row["kind"] != "emotion")
        .cloned()
        .collect();
    let states = [events.as_slice(), &events[..3], deleted.as_slice()]
        .map(|rows| super::fold::compute_character_state("A", &options, rows, 1, None).0);
    let contexts = [120, 700].map(|budget| {
        let mut scene = input["scene"].clone();
        scene["budget"] = budget.into();
        scene["state"] = states[0].clone();
        scene["profile"] = profile.clone();
        scene["subsystems"] = engine_config["subsystems"].clone();
        scene["memories"] = selected["selected"].clone();
        super::context::build_character_context(&scene)
    });
    let mut analyses = Vec::new();
    for full in [false, true] {
        let mut request = input["analysisInput"].clone();
        request["fullSchema"] = full.into();
        analyses.push(json!({
            "user": super::analysis::build_analysis_user_prompt(&request),
            "normalized": super::analysis::normalize_analysis(&input["raw"], &request, &input["resolve"])?,
        }));
    }
    let mut reviews = Vec::new();
    for reflect in [true, false] {
        let mut flags = engine_config["subsystems"].clone();
        flags["reflection"] = reflect.into();
        let params = json!({"name":"葵","userName":"海","state":states[0],"engine":engine_config,
            "subsystems":flags,"sinceMessageIds":input["sinceMessageIds"]});
        reviews.push(
            super::reflection::reflection_request(&input["reviewScope"], &params)
                .ok_or("missing reflection dispatch")?,
        );
    }
    let mut cadences = Vec::new();
    for config in &configs {
        cadences.push(settings::mode_cadence(config));
        let mut custom = config.clone();
        custom["analysisEveryTurns"] = 3.into();
        custom["reflectionEveryMessages"] = 7.into();
        cadences.push(settings::mode_cadence(&custom));
    }
    let lore = &input["lore"];
    let book = lorebooks::parse_character_lore_book(&lore["card"]).ok_or("lore book")?;
    let texts: Vec<String> = serde_json::from_value(lore["texts"].clone())?;
    let triggered =
        lorebooks::get_triggered_lore_entries(book["entries"].as_array().ok_or("entries")?, &texts);
    let blocks =
        lorebooks::inject_lore_blocks(lore["blocks"].as_array().ok_or("blocks")?, &triggered);
    let mut lore_prompt = input["prompt"].clone();
    lore_prompt["blocks"] = json!(blocks);
    let world = lorebooks::serialize_silly_tavern_world_info(&book);
    let lore = json!({"book":book,"triggered":triggered,"blocks":blocks,
        "system":prompt::build_system_prompt(&lore_prompt, &order),"worldInfo":world,
        "reparsed":lorebooks::parse_silly_tavern_world_info(&world)});
    let mut actual = json!({"lore":lore,"cadences":cadences,"reviews":reviews,"analyses":analyses,"states":states,"contexts":contexts,"normalized":profile,"settings":configs,"baseline":baseline,"sensitivity":sensitivity,
        "change":change,"after":after,"description":e::describe_emotion_state(&after),"relation":relation,
        "attendance":presence,"scored":scored,"selected":selected,"system":system,"messages":messages,"lifecycle":lifecycle});
    // The host owns the answer layout. Keep comparing the upstream inputs and reductions.
    let mut expected = fixture["expected"].clone();
    for output in [&mut actual, &mut expected] {
        for group in ["analyses", "reviews"] {
            for row in output[group].as_array_mut().ok_or("helper rows")? {
                let fields = row.as_object_mut().ok_or("helper fields")?;
                fields.remove("system");
                fields.remove("schema");
            }
        }
    }
    compare("expected", &actual, &expected);
    Ok(())
}
