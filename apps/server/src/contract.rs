//! The same Rust types that cross the wire supply the native OpenAPI fragment.
use crate::{Correction, Page, memories::CorrectionReceipt};
use schemars::generate::SchemaSettings;
use serde_json::{Value, json};

fn schema<T: schemars::JsonSchema>(models: &mut Value, name: &str, serialize: bool) {
    let mut settings = SchemaSettings::draft2020_12();
    settings.definitions_path = "/components/schemas".into();
    settings.meta_schema = None;
    if serialize {
        settings = settings.for_serialize()
    }
    let schema = settings.into_generator().into_root_schema_for::<T>();
    let mut root = Value::Object(schema.to_value().as_object().cloned().unwrap_or_default());
    if let Some(defs) = root
        .pointer("/components/schemas")
        .and_then(Value::as_object)
    {
        for (key, definition) in defs {
            models[key] = definition.clone();
        }
    }
    if let Some(obj) = root.as_object_mut() {
        obj.remove("components");
    }
    models[name] = root;
}

pub fn http_contract() -> Value {
    let mut models = json!({});
    schema::<Page>(&mut models, "WorkspacePage", true);
    schema::<Correction>(&mut models, "MemoryCorrection", false);
    schema::<CorrectionReceipt>(&mut models, "CorrectionReceipt", true);
    json!({
        "components":{"schemas":models},
        "paths":{
            "/api/v2/health":{"get":{
                "operationId":"workspace_liveness",
                "summary":"Native listener liveness",
                "responses":{"200":{"description":"Listener is running"}}}},
            "/api/v2/workspace/{kind}":{"get":{
                "operationId":"read_workspace_page",
                "summary":"Read a bounded authorized workspace view",
                "parameters":[
                    {"name":"kind","in":"path","required":true,"schema":{"type":"string","enum":["memories","conversations","tasks","projects","docs","cards"]}},
                    {"name":"q","in":"query","required":false,"schema":{"type":"string","maxLength":200}},
                    {"name":"limit","in":"query","required":false,"schema":{"type":"integer","default":50,"minimum":1,"maximum":100}}
                ],
                "responses":{
                    "200":{"description":"Workspace page","content":{"application/json":{"schema":{"$ref":"#/components/schemas/WorkspacePage"}}}},
                    "401":{"description":"Authentication required"},"403":{"description":"Access denied"}
                }
            }},
            "/api/v2/workspace/memories/{id}":{"patch":{
                "operationId":"correct_personal_memory",
                "summary":"Correct a current personal memory without losing its source",
                "parameters":[
                    {"name":"id","in":"path","required":true,"schema":{"type":"string","format":"uuid"}},
                    {"name":"X-AoiTalk-Client","in":"header","required":true,"schema":{"type":"string","enum":["workspace"]}}
                ],
                "requestBody":{"required":true,"content":{"application/json":{"schema":{"$ref":"#/components/schemas/MemoryCorrection"}}}},
                "responses":{
                    "200":{"description":"Replacement version","content":{"application/json":{"schema":{"$ref":"#/components/schemas/CorrectionReceipt"}}}},
                    "400":{"description":"Invalid correction"},"401":{"description":"Authentication required"},
                    "403":{"description":"Access denied"},"404":{"description":"Memory unavailable"},"409":{"description":"Stale version"}
                }
            }},
            "/{frontend_path}":{"get":{
                "operationId":"get_frontend_path__frontend_path__get",
                "summary":"Serve the Web client or open its canonical location",
                "parameters":[{"name":"frontend_path","in":"path","required":true,"schema":{"type":"string"}}],
                "responses":{"200":{"description":"Web client","content":{"text/html":{"schema":{"type":"string"}}}},
                    "303":{"description":"Canonical client location"},"404":{"description":"Unknown route"}}
            }}
        }
    })
}

#[cfg(test)]
mod tests {
    #[test]
    fn page_references_the_serde_output_model() {
        let schema = super::http_contract();
        let schemas = &schema["components"]["schemas"];
        assert_eq!(
            schemas["WorkspacePage"]["properties"]["items"]["items"]["$ref"],
            "#/components/schemas/WorkspaceEntry"
        );
        assert!(schemas["WorkspaceEntry"]["properties"]["id"].is_object());
        assert_eq!(schemas["MemoryCorrection"]["additionalProperties"], false);
    }
}
