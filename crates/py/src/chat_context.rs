//! Vellium 49be0c0 chat context (contextHandlers.ts, replySuggestions.ts) for the
//! host. Python supplies one authorized conversation; nothing here touches storage.
use aoitalk_core::vellium::{chat_context as cc, reasoning};
use pyo3::{exceptions::PyValueError, prelude::*};
use serde_json::{Value, json};

fn rows(v: &Value) -> Vec<Value> {
    v.as_array().cloned().unwrap_or_default()
}

fn branch(input: &Value) -> cc::Branch {
    cc::Branch {
        chat_id: input["chat"].as_str().unwrap_or_default().into(),
        branch_id: input["branch"].as_str().unwrap_or_default().into(),
        timeline: rows(&input["timeline"]),
        config: input["config"].clone(),
    }
}

/// `{"status": n}` reports the original route's HTTP status for a rejected input.
#[pyfunction]
pub fn vellium_chat_context(op: &str, input: &str) -> PyResult<String> {
    let input: Value = serde_json::from_str(input)
        .map_err(|_| PyValueError::new_err("invalid chat context input"))?;
    let status = |code: u16| json!({ "status": code });
    let result = match op {
        "authorize" => match branch(&input).authorize(
            input["chat"].as_str().unwrap_or_default(),
            &input["requested"],
        ) {
            Ok(()) => json!({}),
            Err(code) => status(code),
        },
        "configure" => {
            let mut target = branch(&input);
            match target.configure(
                &input["patch"],
                input["reset"] == true,
                input["generating"] == true,
            ) {
                Ok(()) => json!({ "config": target.config }),
                Err(code) => status(code),
            }
        }
        "fork" => {
            let ids = input["ids"]
                .as_object()
                .map(|map| {
                    map.iter()
                        .filter_map(|(k, v)| Some((k.clone(), v.as_str()?.to_owned())))
                        .collect()
                })
                .unwrap_or_default();
            match branch(&input).fork(
                input["branch_id"].as_str().unwrap_or_default(),
                input["parent"].as_str().unwrap_or_default(),
                &ids,
            ) {
                Ok(fork) => json!({ "config": fork.config }),
                Err(code) => status(code),
            }
        }
        "normalize" => cc::normalize_config(&input),
        "budget" => branch(&input).budget(&input["settings"]),
        "select" => cc::select_speaker_history(&input),
        "account" => {
            let pairs = |key: &str| -> Vec<(String, String)> {
                rows(&input[key])
                    .iter()
                    .filter_map(|pair| {
                        Some((pair[0].as_str()?.to_owned(), pair[1].as_str()?.to_owned()))
                    })
                    .collect()
            };
            cc::account_messages(&rows(&input["messages"]), &pairs("hints"), &pairs("files"))
        }
        "suggestion_settings" => cc::suggestion_settings(&input["current"], &input["patch"]),
        "plan_suggestions" => match reasoning::plan_reply_suggestions(
            &input["settings"],
            Some(&input["provider"]),
            input["local"] == true,
            &rows(&input["timeline"]),
            input["user"].as_str().unwrap_or_default(),
        ) {
            Ok(plan) => plan,
            Err((code, _)) => status(code),
        },
        "parse_suggestions" => json!(reasoning::parse_reply_suggestions(
            input["raw"].as_str().unwrap_or_default()
        )),
        "first_responder" => {
            let names: Vec<&str> = input["names"]
                .as_array()
                .into_iter()
                .flatten()
                .filter_map(Value::as_str)
                .collect();
            json!(cc::first_responder_by_mention(
                input["content"].as_str().unwrap_or_default(),
                &names
            ))
        }
        "persona" => json!(cc::persona(
            &input["persona"],
            input["user"].as_str().unwrap_or("User")
        )),
        "attachments" => json!(cc::attachment_text(&input)),
        "generation_stats" => {
            let mut tracker = cc::GenerationTracker::default();
            tracker.observe(
                &json!({"usage":input["usage"],"timings":input["timings"]}),
                "",
                0,
            );
            let at = |key: &str| input[key].as_u64().unwrap_or_default();
            tracker.finish(
                input["content"].as_str().unwrap_or_default(),
                at("started"),
                at("completed"),
            )
        }
        _ => return Err(PyValueError::new_err("unknown chat context operation")),
    };
    Ok(result.to_string())
}
