//! Pure settings and provider route decisions from Vellium 49be0c0.
//! The host authorizes the owner, protects fields, commits settings and performs I/O.
use super::{
    configuration::{FieldProtection, Operation, ProtectedValueError, Slot, open_stored},
    inference::{normalize_llama_cpp_server_base_url, normalize_runtime_tuning_settings},
    retrieval::text,
    transport::ProviderRequest,
};
use serde_json::{Value, json};
use std::collections::HashSet;
use url::{Host, Url};

fn limit(s: &str, n: usize) -> String {
    String::from_utf16_lossy(&s.encode_utf16().take(n).collect::<Vec<_>>())
}

fn snapshot(raw: &Value, defaults: &Value) -> Value {
    let mut result = json!({});
    for (key, default) in defaults.as_object().into_iter().flatten() {
        let candidate = &raw[key];
        result[key] = match default {
            Value::Number(_) if candidate.is_number() => candidate.clone(),
            Value::Bool(_) if candidate.is_boolean() => candidate.clone(),
            Value::String(_) if candidate.is_string() => {
                Value::String(limit(text(candidate), 20000))
            }
            Value::Array(fallback) => Value::Array(
                candidate
                    .as_array()
                    .unwrap_or(fallback)
                    .iter()
                    .filter(|v| v.is_number() || v.is_string())
                    .take(256)
                    .cloned()
                    .collect(),
            ),
            Value::Null | Value::Object(_) => continue,
            _ => default.clone(),
        };
    }
    result
}

pub fn normalize_sampler_presets(raw: &Value, defaults: &Value) -> Value {
    let mut ids = HashSet::new();
    let mut presets = Vec::new();
    for (index, item) in raw.as_array().into_iter().flatten().enumerate() {
        if presets.len() == 64 {
            break;
        }
        let name = limit(text(&item["name"]).trim(), 80);
        if name.is_empty() {
            continue;
        }
        let mut id = limit(text(&item["id"]).trim(), 120);
        if id.is_empty() || ids.contains(&id) {
            id = format!("sampler-preset-{}", index + 1);
        }
        while !ids.insert(id.clone()) {
            id = format!("{id}-{}", presets.len() + 1);
        }
        let provider = limit(text(&item["providerId"]).trim(), 500);
        let model = limit(text(&item["modelId"]).trim(), 500);
        let bound = !provider.is_empty() && !model.is_empty();
        presets.push(json!({"name":name,"id":id,"providerId":bound.then_some(provider),"modelId":bound.then_some(model),
            "samplerConfig":snapshot(&item["samplerConfig"],defaults)}));
    }
    Value::Array(presets)
}

/// Applies the runtime and sampler subset only. The caller provides the trusted sampler schema.
pub fn patch_runtime(current: &Value, patch: &Value, defaults: &Value) -> Value {
    let mut next = Value::Object(current.as_object().cloned().unwrap_or_default());
    let mut tuning = next.clone();
    if let (Some(target), Some(source)) = (tuning.as_object_mut(), patch.as_object()) {
        target.extend(source.clone());
    }
    for (key, value) in normalize_runtime_tuning_settings(&tuning)
        .as_object()
        .into_iter()
        .flatten()
    {
        next[key] = value.clone();
    }
    next["rpReasoningEnabled"] = json!(tuning["rpReasoningEnabled"] == true);
    next["samplerPresets"] = normalize_sampler_presets(
        if patch["samplerPresets"].is_null() {
            &current["samplerPresets"]
        } else {
            &patch["samplerPresets"]
        },
        defaults,
    );
    let mut sampler = snapshot(&current["samplerConfig"], defaults);
    if let (Some(dest), Some(changes)) =
        (sampler.as_object_mut(), patch["samplerConfig"].as_object())
    {
        dest.extend(changes.clone());
    }
    next["samplerConfig"] = snapshot(&sampler, defaults);
    next
}

pub fn activate_model(settings: &mut Value, provider: &str, model: &str) {
    let (provider, model) = (provider.trim(), model.trim());
    settings["activeProviderId"] = json!(provider);
    settings["activeModel"] = json!(model);
    if let Some(preset) = settings["samplerPresets"].as_array().and_then(|rows| {
        rows.iter()
            .rev()
            .find(|p| p["providerId"] == provider && p["modelId"] == model)
    }) {
        settings["samplerConfig"] = preset["samplerConfig"].clone();
    }
}

#[derive(Debug, PartialEq, Eq)]
pub enum CatalogRoute<'a> {
    PreviewModels,
    PreviewTest,
    SavedModels(&'a str),
}
pub fn catalog_route<'a>(method: &str, path: &'a str) -> Option<CatalogRoute<'a>> {
    match (method, path) {
        ("POST", "/api/providers/preview/models") => Some(CatalogRoute::PreviewModels),
        ("POST", "/api/providers/preview/test") => Some(CatalogRoute::PreviewTest),
        ("GET", path) => {
            let id = path
                .strip_prefix("/api/providers/")?
                .strip_suffix("/models")?;
            (!id.is_empty() && !id.contains('/')).then_some(CatalogRoute::SavedModels(id))
        }
        _ => None,
    }
}

fn local(raw: &str) -> bool {
    let Ok(url) = Url::parse(raw) else {
        return false;
    };
    match url.host() {
        Some(Host::Domain(host)) => host == "localhost" || host.ends_with(".local"),
        Some(Host::Ipv4(ip)) => {
            ip.is_private() || ip.is_loopback() || ip.is_link_local() || ip.octets()[0] == 0
        }
        Some(Host::Ipv6(ip)) => {
            ip.is_loopback() || ip.is_unique_local() || ip.segments()[0] == 0xfe80
        }
        None => false,
    }
}

pub struct ProviderProfile {
    pub id: String,
    pub base_url: String,
    pub manual_models: Vec<String>,
    pub full_local_only: bool,
    pub llama_cpp_management_enabled: bool,
}

impl ProviderProfile {
    pub fn from_body(body: &Value) -> Self {
        let mut seen = HashSet::new();
        let manual_models = body["manualModels"]
            .as_array()
            .into_iter()
            .flatten()
            .map(|id| text(id).trim())
            .filter(|id| !id.is_empty() && seen.insert(*id))
            .map(str::to_owned)
            .collect();
        Self {
            id: text(&body["id"]).trim().to_owned(),
            base_url: text(&body["baseUrl"]).trim().to_owned(),
            manual_models,
            full_local_only: body["fullLocalOnly"] == true || body["fullLocalOnly"] == 1,
            llama_cpp_management_enabled: body["llamaCppManagementEnabled"] == true,
        }
    }

    fn allowed(&self, full_local: bool) -> Result<(), &'static str> {
        if !local(&self.base_url) {
            if full_local {
                return Err("Provider blocked by Full Local Mode");
            }
            if self.full_local_only {
                return Err("Provider is set to Local-only. Disable Local-only for external URLs.");
            }
        }
        Ok(())
    }

    /// Discovery is deferred until the local-only policy has passed.
    pub fn catalog(
        &self,
        route: CatalogRoute<'_>,
        full_local: bool,
        discover: impl FnOnce() -> Result<Vec<Value>, String>,
    ) -> (u16, Value) {
        if let CatalogRoute::SavedModels(id) = route
            && id != self.id
        {
            return (200, json!([]));
        }
        let result = self
            .allowed(full_local)
            .map_err(str::to_owned)
            .and_then(|()| {
                let mut rows = match discover() {
                    Ok(rows) => rows,
                    Err(_) if !self.manual_models.is_empty() => vec![],
                    Err(error) => return Err(error),
                };
                for id in &self.manual_models {
                    if !rows.iter().any(|row| row["id"] == id.as_str()) {
                        rows.push(json!({"id":id}));
                    }
                }
                Ok(rows)
            });
        match (route, result) {
            (CatalogRoute::PreviewTest, Ok(_)) => (200, json!({"ok":true})),
            (CatalogRoute::PreviewTest, Err(error)) => (200, json!({"ok":false,"error":error})),
            (_, Ok(rows)) => (200, Value::Array(rows)),
            (_, Err(error)) => (400, json!({"error":error})),
        }
    }

    pub fn model_change(
        &self,
        model: &str,
        load: bool,
        full_local: bool,
    ) -> Result<ModelChange, (u16, &'static str)> {
        if !self.llama_cpp_management_enabled {
            return Err((
                409,
                "Enable llama.cpp API management for this provider first",
            ));
        }
        self.allowed(full_local).map_err(|e| (400, e))?;
        let model = limit(model.trim(), 512);
        if model.is_empty() {
            return Err((400, "Model id is required"));
        }
        let base = normalize_llama_cpp_server_base_url(&self.base_url);
        let op = if load { "load" } else { "unload" };
        Ok(ModelChange {
            url: format!("{base}/models/{op}"),
            body: json!({"model":model}),
        })
    }
}

pub struct ModelChange {
    pub url: String,
    pub body: Value,
}
impl ModelChange {
    pub fn request(&self) -> ProviderRequest<'_> {
        let mut req = ProviderRequest::new(&self.url);
        req.method = "POST";
        req.delays_ms = &[0];
        req.retry_statuses = &[];
        req.headers
            .insert("content-type".into(), "application/json".into());
        req
    }
}

/// Host-only envelope. Neither raw keys nor authorization headers enter a profile.
/// The exact registered provider id and endpoint must both match before opening.
pub struct SavedProviderKey {
    id: String,
    endpoint: String,
    envelope: String,
    pub masked: String,
}
impl SavedProviderKey {
    pub fn seal(
        service: &mut impl FieldProtection,
        provider: &ProviderProfile,
        raw: &str,
    ) -> Result<Self, ProtectedValueError> {
        if provider.id.is_empty() || provider.base_url.is_empty() {
            return Err(ProtectedValueError);
        }
        let raw = if raw.is_empty() { "local-key" } else { raw };
        let envelope = service.transform(Operation::Seal, Slot::ProviderKey(&provider.id), raw)?;
        if !(envelope.starts_with("vlt1:") || envelope.starts_with("enc:v1:")) || envelope == raw {
            return Err(ProtectedValueError);
        }
        Ok(Self {
            id: provider.id.clone(),
            endpoint: provider.base_url.clone(),
            envelope,
            masked: super::configuration::mask(raw),
        })
    }

    pub fn envelope(&self) -> &str {
        &self.envelope
    }

    pub fn with_authorization<T>(
        &self,
        service: &mut impl FieldProtection,
        provider_id: &str,
        endpoint: &str,
        use_header: impl FnOnce(Option<&str>) -> T,
    ) -> Result<T, ProtectedValueError> {
        if self.id != provider_id || self.endpoint != endpoint.trim() {
            return Ok(use_header(None));
        }
        let key = open_stored(service, Slot::ProviderKey(&self.id), Some(&self.envelope))?;
        if key.is_empty() || key.chars().any(char::is_control) {
            return Err(ProtectedValueError);
        }
        Ok(use_header(Some(&format!("Bearer {key}"))))
    }
}
