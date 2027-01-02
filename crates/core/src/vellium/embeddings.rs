//! Vellium 49be0c0 characterEngine/embeddings.ts. A scoped host resolves the
//! allowed provider, runs the helper and owns the durable vector cache.
//! This module never opens a connection or reads credentials from storage.
use super::lifecycle::AbortSignal;
use super::settings::trim_js;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::collections::{HashMap, VecDeque};
use std::time::Duration;

const TIMEOUT: Duration = Duration::from_secs(15);

/// The host must resolve and authorize the endpoint before constructing the key.
/// Input is the resolved {provider,model} object, never an untrusted provider ID.
pub fn embedding_model_key(target: &Value, dimension: Option<usize>) -> Option<String> {
    let provider = target.get("provider")?;
    let model = target["model"].as_str()?;
    if model.is_empty() || !provider.is_object() {
        return None;
    }
    let input = json!([
        provider["id"],
        provider["base_url"],
        provider["provider_type"],
        provider["api_key_cipher"],
        model,
        "ce-text-v2:2000"
    ]);
    let fingerprint = Sha256::digest(input.to_string().as_bytes());
    let key = fingerprint.iter().fold(String::from("ce:"), |mut s, b| {
        use std::fmt::Write;
        let _ = write!(s, "{b:02x}");
        s
    });
    Some(match dimension {
        Some(dim) => format!("{key}:dim={dim}"),
        None => key,
    })
}

#[derive(Clone, Debug, Serialize, Deserialize, PartialEq)]
pub struct MemoryVector {
    pub vector: Vec<f32>,
    pub norm: f64,
}

impl MemoryVector {
    fn encode(raw: &[f64]) -> Self {
        Self {
            vector: raw.iter().map(|x| *x as f32).collect(),
            norm: raw.iter().map(|x| x * x).sum::<f64>().sqrt(),
        }
    }
}

pub fn cosine(a: &MemoryVector, b: &MemoryVector) -> f64 {
    if a.norm <= 0.0
        || b.norm <= 0.0
        || !a.norm.is_finite()
        || !b.norm.is_finite()
        || a.vector.len() != b.vector.len()
    {
        return 0.0;
    }
    let dot = a
        .vector
        .iter()
        .zip(&b.vector)
        .map(|(&x, &y)| f64::from(x) * f64::from(y))
        .sum::<f64>();
    let score = dot / (a.norm * b.norm);
    if score.is_finite() {
        score.clamp(-1.0, 1.0)
    } else {
        0.0
    }
}

fn valid(raw: &[f64], dimension: usize) -> bool {
    (1..=65536).contains(&raw.len())
        && raw.len() == dimension
        && raw.iter().all(|v| v.is_finite() && v.abs() <= 1e30)
        && raw.iter().any(|v| *v != 0.0)
}

fn prefix(text: &str) -> String {
    String::from_utf16_lossy(&text.encode_utf16().take(2000).collect::<Vec<_>>())
}

#[derive(Clone, Debug, PartialEq)]
pub struct CachedRow {
    pub hash: String,
    pub dim: usize,
    pub blob: Vec<u8>,
    pub norm: f64,
}

impl CachedRow {
    fn decode(&self, dimension: usize) -> Option<MemoryVector> {
        if self.dim != dimension
            || self.dim.checked_mul(4) != Some(self.blob.len())
            || self.norm <= 0.0
            || !self.norm.is_finite()
        {
            return None;
        }
        let vector: Vec<_> = self
            .blob
            .as_chunks::<4>()
            .0
            .iter()
            .map(|b| f32::from_le_bytes(*b))
            .collect();
        if !vector.iter().all(|x| x.is_finite()) {
            return None;
        }
        Some(MemoryVector {
            vector,
            norm: self.norm,
        })
    }
}

#[derive(Default, Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct Metrics {
    pub embedding_cache_hits: usize,
    pub embedding_cache_misses: usize,
    pub embedding_batches: usize,
    pub embedding_vectors: usize,
}

#[derive(Debug, PartialEq, Eq, thiserror::Error)]
pub enum EmbeddingError {
    #[error("AbortError")]
    Aborted,
    #[error("Embedding response count mismatch")]
    Count,
    #[error("Incompatible embedding dimensions or invalid vector")]
    Incompatible,
    #[error("Invalid query embedding")]
    InvalidQuery,
    #[error("Embedding request timed out")]
    Timeout,
    #[error("Embedding provider unavailable")]
    Provider,
    #[error("Embedding cache failure")]
    Storage,
}
type Result<T> = std::result::Result<T, EmbeddingError>;

/// The host supplies a clock and a repository scoped to one authorized model.
/// `embed` must own the helper lane through completion or timeout and cancel
/// queued work via `work`. Once started it observes only `transport`, which
/// stays live for local inference even if the caller has been superseded.
pub trait EmbeddingHost {
    fn now_ms(&self) -> u64;
    fn current(&self) -> bool;
    fn lookup(&self, model_key: &str, hashes: &[&str]) -> Result<Vec<CachedRow>>;
    /// Recheck the work revision in the transaction before inserting any rows.
    fn store(&mut self, model_key: &str, rows: &[CachedRow], work: &AbortSignal) -> Result<()>;
    fn embed(
        &mut self,
        texts: Vec<String>,
        work: AbortSignal,
        transport: AbortSignal,
        timeout: Duration,
    ) -> impl Future<Output = Result<Vec<Vec<f64>>>>;
}

#[derive(Default)]
pub struct VectorOptions {
    pub dimension: Option<usize>,
    pub max_new: Option<usize>,
    pub signal: AbortSignal,
    pub local: bool,
}

/// A FIFO cache with the same insertion order and non-refreshing reads as a JS Map.
struct Fifo<T, const N: usize> {
    keys: VecDeque<String>,
    values: HashMap<String, T>,
}
impl<T, const N: usize> Default for Fifo<T, N> {
    fn default() -> Self {
        Self {
            keys: VecDeque::new(),
            values: HashMap::new(),
        }
    }
}
impl<T, const N: usize> Fifo<T, N> {
    fn remember(&mut self, key: String, value: T) {
        if self.keys.len() >= N
            && let Some(first) = self.keys.pop_front()
        {
            self.values.remove(&first);
        }
        if !self.values.contains_key(&key) {
            self.keys.push_back(key.clone())
        }
        self.values.insert(key, value);
    }
}

#[derive(Default)]
pub struct EmbeddingCache {
    decoded: Fifo<MemoryVector, 2048>,
    queries: Fifo<(MemoryVector, u64), 64>,
    dimensions: HashMap<String, usize>,
    pub metrics: Metrics,
}

fn check(host: &impl EmbeddingHost, options: &VectorOptions) -> Result<()> {
    if options.signal.aborted() || !host.current() {
        Err(EmbeddingError::Aborted)
    } else {
        Ok(())
    }
}

impl EmbeddingCache {
    async fn request(
        &mut self,
        host: &mut impl EmbeddingHost,
        texts: Vec<String>,
        options: &VectorOptions,
    ) -> Result<Vec<Vec<f64>>> {
        check(host, options)?;
        let transport = if options.local {
            AbortSignal::default()
        } else {
            options.signal.clone()
        };
        self.metrics.embedding_batches += 1;
        self.metrics.embedding_vectors += texts.len();
        let response = host
            .embed(texts, options.signal.clone(), transport, TIMEOUT)
            .await?;
        check(host, options)?;
        Ok(response)
    }

    /// A query is distinct from a persisted memory, including when the text is equal.
    pub async fn embed_query(
        &mut self,
        host: &mut impl EmbeddingHost,
        base: Option<&str>,
        text: &str,
        options: &VectorOptions,
    ) -> Result<Option<MemoryVector>> {
        check(host, options)?;
        let Some(base) = base else { return Ok(None) };
        let value = prefix(trim_js(text));
        if value.is_empty() {
            return Ok(None);
        }
        if let Some(dim) = self.dimensions.get(base)
            && let Some((cached, at)) = self
                .queries
                .values
                .get(&format!("{base}:dim={dim}|{value}"))
            && host.now_ms().saturating_sub(*at) < 60_000
        {
            self.metrics.embedding_cache_hits += 1;
            return Ok(Some(cached.clone()));
        }
        self.metrics.embedding_cache_misses += 1;
        let vectors = self.request(host, vec![value.clone()], options).await?;
        let raw = vectors
            .first()
            .filter(|v| valid(v, v.len()))
            .ok_or(EmbeddingError::InvalidQuery)?;
        let encoded = MemoryVector::encode(raw);
        self.dimensions.insert(base.into(), raw.len());
        self.queries.remember(
            format!("{base}:dim={}|{value}", raw.len()),
            (encoded.clone(), host.now_ms()),
        );
        Ok(Some(encoded))
    }

    fn cached(
        &mut self,
        host: &impl EmbeddingHost,
        key: &str,
        dim: usize,
        items: &[(&str, &str)],
    ) -> Result<HashMap<String, MemoryVector>> {
        let mut out = HashMap::new();
        let mut missing = Vec::new();
        for &(hash, _) in items {
            if let Some(value) = self.decoded.values.get(&format!("{key}|{hash}")) {
                out.insert(hash.to_owned(), value.clone());
            } else {
                missing.push(hash)
            }
        }
        for page in missing.chunks(400) {
            for row in host.lookup(key, page)? {
                if page.contains(&row.hash.as_str())
                    && let Some(value) = row.decode(dim)
                {
                    self.decoded
                        .remember(format!("{key}|{}", row.hash), value.clone());
                    out.insert(row.hash, value);
                }
            }
        }
        Ok(out)
    }

    /// Items are (content hash, text). Repeated hashes keep their first position
    /// and last text. Validate a whole response before its first durable write.
    pub async fn ensure_vectors(
        &mut self,
        host: &mut impl EmbeddingHost,
        base: Option<&str>,
        items: &[(&str, &str)],
        options: &VectorOptions,
    ) -> Result<HashMap<String, MemoryVector>> {
        check(host, options)?;
        let Some(base) = base.filter(|_| !items.is_empty()) else {
            return Ok(HashMap::new());
        };
        let mut unique = Vec::new();
        let mut positions = HashMap::new();
        for &(hash, text) in items {
            if let Some(&index) = positions.get(hash) {
                unique[index] = (hash, text)
            } else {
                positions.insert(hash, unique.len());
                unique.push((hash, text))
            }
        }
        let dimension = options
            .dimension
            .or_else(|| self.dimensions.get(base).copied());
        let mut out = if let Some(dim) = dimension {
            self.cached(host, &format!("{base}:dim={dim}"), dim, &unique)?
        } else {
            HashMap::new()
        };
        self.metrics.embedding_cache_hits += out.len();
        self.metrics.embedding_cache_misses += unique.len() - out.len();
        let pending: Vec<_> = unique
            .into_iter()
            .filter(|(hash, _)| !out.contains_key(*hash))
            .take(options.max_new.unwrap_or(24).min(24))
            .collect();
        if pending.is_empty() {
            return Ok(out);
        }
        let texts = pending.iter().map(|(_, s)| prefix(s)).collect();
        let vectors = self.request(host, texts, options).await?;
        if vectors.len() != pending.len() {
            return Err(EmbeddingError::Count);
        }
        let dim = dimension.unwrap_or(vectors[0].len());
        if vectors.iter().any(|v| !valid(v, dim)) {
            return Err(EmbeddingError::Incompatible);
        }
        let key = format!("{base}:dim={dim}");
        let mut rows = Vec::with_capacity(pending.len());
        let mut encoded = Vec::with_capacity(pending.len());
        for ((hash, _), raw) in pending.into_iter().zip(vectors) {
            let vector = MemoryVector::encode(&raw);
            rows.push(CachedRow {
                hash: hash.into(),
                dim,
                blob: vector.vector.iter().flat_map(|x| x.to_le_bytes()).collect(),
                norm: vector.norm,
            });
            encoded.push(vector);
        }
        check(host, options)?;
        host.store(&key, &rows, &options.signal)?;
        for (row, value) in rows.into_iter().zip(encoded) {
            self.decoded
                .remember(format!("{key}|{}", row.hash), value.clone());
            out.insert(row.hash, value);
        }
        self.dimensions.insert(base.into(), dim);
        Ok(out)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{
        cell::Cell,
        future::poll_fn,
        pin::pin,
        rc::Rc,
        task::{Context, Poll, Waker},
    };

    #[derive(Default)]
    struct Host {
        now: u64,
        calls: Vec<Vec<String>>,
        rows: HashMap<(String, String), CachedRow>,
        reply: Option<Vec<Vec<f64>>>,
        stale: bool,
        invalidate_on_reply: bool,
        block: Rc<Cell<bool>>,
        transport: Rc<Cell<Option<AbortSignal>>>,
    }

    impl EmbeddingHost for Host {
        fn now_ms(&self) -> u64 {
            self.now
        }
        fn current(&self) -> bool {
            !self.stale
        }
        fn lookup(&self, key: &str, hashes: &[&str]) -> Result<Vec<CachedRow>> {
            Ok(hashes
                .iter()
                .filter_map(|hash| self.rows.get(&(key.into(), (*hash).into())).cloned())
                .collect())
        }
        fn store(&mut self, key: &str, rows: &[CachedRow], signal: &AbortSignal) -> Result<()> {
            if signal.aborted() || !self.current() {
                return Err(EmbeddingError::Aborted);
            }
            for row in rows {
                self.rows
                    .insert((key.to_owned(), row.hash.clone()), row.clone());
            }
            Ok(())
        }
        async fn embed(
            &mut self,
            texts: Vec<String>,
            work: AbortSignal,
            transport: AbortSignal,
            timeout: Duration,
        ) -> Result<Vec<Vec<f64>>> {
            assert!(!work.aborted());
            assert_eq!(timeout, Duration::from_secs(15));
            self.transport.set(Some(transport.clone()));
            let count = texts.len();
            self.calls.push(texts);
            poll_fn(|_| {
                if self.block.get() && !transport.aborted() {
                    Poll::Pending
                } else {
                    Poll::Ready(())
                }
            })
            .await;
            self.stale = self.invalidate_on_reply;
            Ok(self
                .reply
                .take()
                .unwrap_or_else(|| vec![vec![1.0, 0.0]; count]))
        }
    }

    fn complete<T>(future: impl Future<Output = T>) -> T {
        let Poll::Ready(value) = pin!(future).poll(&mut Context::from_waker(Waker::noop())) else {
            panic!("unexpected pending request")
        };
        value
    }
    fn target(model: &str) -> Value {
        json!({"model":model,"provider":{"id":"local","base_url":"http://localhost:7777","provider_type":"openai","api_key_cipher":""}})
    }
    const ITEMS: [(&str, &str); 1] = [("a", "A memory")];

    #[test]
    fn model_endpoint_and_dimension_partition_reuse() -> Result<()> {
        let (mut cache, mut host) = (EmbeddingCache::default(), Host::default());
        let settings = target("model-a");
        let key = embedding_model_key(&settings, None);
        let mut options = VectorOptions {
            dimension: Some(2),
            ..Default::default()
        };
        complete(cache.ensure_vectors(&mut host, key.as_deref(), &ITEMS, &options))?;
        let hit = complete(cache.ensure_vectors(&mut host, key.as_deref(), &ITEMS, &options))?;
        assert_eq!(hit["a"].vector.len(), 2);
        assert_eq!(host.calls.len(), 1);
        assert_ne!(
            embedding_model_key(&settings, Some(2)),
            embedding_model_key(&settings, Some(3))
        );
        assert_ne!(key, embedding_model_key(&target("model-b"), None));
        let mut other = settings;
        other["provider"]["base_url"] = "http://localhost:8888".into();
        assert_ne!(key, embedding_model_key(&other, None));
        host.reply = Some(vec![vec![1.0, 0.0, 0.0]]);
        options.dimension = Some(3);
        let switched = complete(cache.ensure_vectors(&mut host, key.as_deref(), &ITEMS, &options))?;
        assert_eq!(switched["a"].vector.len(), 3);
        let restored = complete(EmbeddingCache::default().ensure_vectors(
            &mut host,
            key.as_deref(),
            &ITEMS,
            &options,
        ))?;
        assert_eq!(restored, switched);
        assert_eq!(host.calls.len(), 2);
        Ok(())
    }

    #[test]
    fn invalid_batches_never_persist() {
        let (mut cache, mut host) = (EmbeddingCache::default(), Host::default());
        let options = VectorOptions {
            dimension: Some(2),
            ..Default::default()
        };
        for vector in [
            vec![1.0, 0.0, 0.0],
            vec![f64::NAN, 1.0],
            vec![f64::INFINITY, 1.0],
            vec![0.0, 0.0],
        ] {
            host.reply = Some(vec![vector]);
            assert_eq!(
                complete(cache.ensure_vectors(&mut host, Some("bad"), &ITEMS, &options)),
                Err(EmbeddingError::Incompatible)
            );
        }
        host.reply = Some(vec![vec![1.0], vec![1.0, 0.0]]);
        assert_eq!(
            complete(cache.ensure_vectors(
                &mut host,
                Some("mixed"),
                &[("a", "A"), ("b", "B")],
                &VectorOptions::default()
            )),
            Err(EmbeddingError::Incompatible)
        );
        assert!(host.rows.is_empty());
        let a = MemoryVector::encode(&[1.0, 0.0]);
        assert_eq!(cosine(&a, &MemoryVector::encode(&[1.0, 0.0, 0.0])), 0.0);
        assert_eq!(
            cosine(&a, &MemoryVector::encode(&[f64::INFINITY, 0.0])),
            0.0
        );
    }

    #[test]
    fn bounded_batch_and_query_isolation() -> Result<()> {
        let (mut cache, mut host) = (EmbeddingCache::default(), Host::default());
        let options = VectorOptions {
            dimension: Some(2),
            max_new: Some(5),
            ..Default::default()
        };
        let source: Vec<_> = (0..60)
            .map(|i| (format!("batch-{i}"), format!("Memory {i}")))
            .collect();
        let items: Vec<_> = source
            .iter()
            .map(|(k, v)| (k.as_str(), v.as_str()))
            .collect();
        let vectors = complete(cache.ensure_vectors(&mut host, Some("bounded"), &items, &options))?;
        assert_eq!(vectors.len(), 5);
        for model in ["query-a", "query-a", "query-b"] {
            complete(cache.embed_query(&mut host, Some(model), "a unique query", &options))?;
        }
        assert_eq!(host.calls.len(), 3);
        host.now = 60_000;
        complete(cache.embed_query(&mut host, Some("query-a"), "a unique query", &options))?;
        assert_eq!(host.calls.len(), 4);
        Ok(())
    }

    #[test]
    fn invalidated_result_is_not_cached() {
        let mut cache = EmbeddingCache::default();
        let mut host = Host {
            invalidate_on_reply: true,
            ..Default::default()
        };
        assert_eq!(
            complete(cache.ensure_vectors(
                &mut host,
                Some("stale"),
                &ITEMS,
                &VectorOptions::default()
            )),
            Err(EmbeddingError::Aborted)
        );
        assert!(host.rows.is_empty() && cache.decoded.values.is_empty());
    }

    #[test]
    fn local_abort_drains_and_discards() {
        let (mut cache, mut host) = (EmbeddingCache::default(), Host::default());
        let options = VectorOptions {
            local: true,
            dimension: Some(2),
            ..Default::default()
        };
        let block = host.block.clone();
        let transport = host.transport.clone();
        block.set(true);
        {
            let mut pending =
                pin!(cache.ensure_vectors(&mut host, Some("local-drain"), &ITEMS, &options));
            let mut cx = Context::from_waker(Waker::noop());
            assert!(pending.as_mut().poll(&mut cx).is_pending());
            options.signal.abort();
            assert!(pending.as_mut().poll(&mut cx).is_pending());
            assert!(transport.take().is_some_and(|s| !s.aborted()));
            block.set(false);
            assert_eq!(
                pending.as_mut().poll(&mut cx),
                Poll::Ready(Err(EmbeddingError::Aborted))
            );
        }
        assert_eq!(host.calls.len(), 1);
        assert!(host.rows.is_empty() && cache.decoded.values.is_empty());
    }

    #[test]
    fn actual_batches_and_cache_metrics() -> Result<()> {
        let (mut cache, mut host) = (EmbeddingCache::default(), Host::default());
        let options = VectorOptions {
            dimension: Some(2),
            ..Default::default()
        };
        for _ in 0..2 {
            complete(cache.ensure_vectors(&mut host, Some("metrics"), &ITEMS, &options))?;
        }
        for _ in 0..2 {
            complete(cache.embed_query(&mut host, Some("metrics"), "measured query", &options))?;
        }
        assert_eq!(
            cache.metrics,
            Metrics {
                embedding_cache_hits: 2,
                embedding_cache_misses: 2,
                embedding_batches: 2,
                embedding_vectors: 2
            }
        );
        assert_eq!(host.calls.len(), 2);
        Ok(())
    }
}
