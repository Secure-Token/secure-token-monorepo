#![forbid(unsafe_code)]

use async_trait::async_trait;
use chrono::Utc;
use qdrant_client::{
    qdrant::{
        point_id, vectors_config, Condition, CreateCollectionBuilder,
        CreateFieldIndexCollectionBuilder, DeletePointsBuilder, Distance, FieldType, Filter,
        PointStruct, PointsIdsList, QueryPointsBuilder, UpsertPointsBuilder, VectorParamsBuilder,
    },
    Qdrant,
};
use reqwest::{Client, Url};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use st_core::{Error, Principal};
use st_store::{workspace::Project, Store};
use std::{collections::HashMap, sync::Arc, time::Duration};
use tree_sitter::{Node, Parser};
use uuid::Uuid;

mod jobs;
mod scoped;

pub use jobs::work_once;
pub use scoped::{find, open, Found, Hit, Semantic};

#[derive(Clone, Copy, Debug, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Collection {
    Context,
    Code,
    Snapshot,
    Model,
}

impl Collection {
    const ALL: [Self; 4] = [Self::Context, Self::Code, Self::Snapshot, Self::Model];

    fn name(self) -> &'static str {
        match self {
            Self::Context => "team_context",
            Self::Code => "code_chunks",
            Self::Snapshot => "snapshots",
            Self::Model => "model_registry",
        }
    }

    fn kind(self) -> &'static str {
        match self {
            Self::Context => "context",
            Self::Code => "code",
            Self::Snapshot => "snapshot",
            Self::Model => "model",
        }
    }
}

#[async_trait]
pub trait EmbeddingProvider: Send + Sync {
    async fn embed(&self, input: &str) -> Result<Vec<f32>, Error>;
    fn model(&self) -> &str;
    /// Whether text stays on servers this installation runs.
    fn local(&self) -> bool {
        true
    }
}

#[derive(Clone)]
pub struct HttpEmbeddings {
    client: Client,
    endpoint: Url,
    model: String,
    secret: Option<String>,
    local: bool,
}

impl HttpEmbeddings {
    pub fn new(
        endpoint: Url,
        model: String,
        secret: Option<String>,
        local: bool,
    ) -> Result<Self, Error> {
        if !(local || endpoint.scheme() == "https")
            || !endpoint.username().is_empty()
            || endpoint.password().is_some()
        {
            return Err(Error::Invalid("invalid embedding endpoint"));
        }
        let client = Client::builder()
            .redirect(reqwest::redirect::Policy::none())
            .timeout(Duration::from_secs(15))
            .build()
            .map_err(|_| Error::Unavailable)?;
        Ok(Self {
            client,
            endpoint,
            model,
            secret,
            local,
        })
    }
}

#[async_trait]
impl EmbeddingProvider for HttpEmbeddings {
    async fn embed(&self, input: &str) -> Result<Vec<f32>, Error> {
        let mut request = self
            .client
            .post(self.endpoint.clone())
            .json(&json!({"model":self.model,"input":input}));
        if let Some(secret) = &self.secret {
            request = request.bearer_auth(secret);
        }
        let response: Value = request
            .send()
            .await
            .map_err(|_| Error::Upstream)?
            .error_for_status()
            .map_err(|_| Error::Upstream)?
            .json()
            .await
            .map_err(|_| Error::Upstream)?;
        let vector = if self.local {
            &response["embeddings"][0]
        } else {
            &response["data"][0]["embedding"]
        };
        serde_json::from_value(vector.clone()).map_err(|_| Error::Upstream)
    }

    fn model(&self) -> &str {
        &self.model
    }

    fn local(&self) -> bool {
        self.local
    }
}

#[derive(Clone)]
pub struct Memory {
    qdrant: Arc<Qdrant>,
    embedding: Arc<dyn EmbeddingProvider>,
    dimensions: usize,
    store: Store,
}

#[derive(Debug, Deserialize)]
pub struct Record {
    pub collection: Collection,
    pub text: String,
    pub path: Option<String>,
    pub language: Option<String>,
}

#[derive(Debug, Serialize)]
pub struct Match {
    pub id: Uuid,
    pub text: String,
    pub path: Option<String>,
    pub commit: String,
    pub score: f64,
}

impl Memory {
    pub fn new(
        store: Store,
        endpoint: &str,
        key: Option<String>,
        embedding: Arc<dyn EmbeddingProvider>,
        dimensions: usize,
    ) -> Result<Self, Error> {
        if !(1..=8192).contains(&dimensions) {
            return Err(Error::Invalid("invalid embedding dimensions"));
        }
        let qdrant = Qdrant::from_url(endpoint)
            .api_key(key)
            .timeout(Duration::from_secs(8))
            .build()
            .map_err(|_| Error::Unavailable)?;
        Ok(Self {
            qdrant: Arc::new(qdrant),
            embedding,
            dimensions,
            store,
        })
    }

    pub async fn ensure_collections(&self) -> Result<(), Error> {
        for (name, kind) in Collection::ALL
            .map(|c| (c.name(), Some(c.kind())))
            .into_iter()
            .chain([(scoped::COLLECTION, None)])
        {
            if !self
                .qdrant
                .collection_exists(name)
                .await
                .map_err(|_| Error::Unavailable)?
            {
                // First, so a crash in between still leads to a complete rebuild from PostgreSQL.
                self.store.forget_vectors(kind).await?;
                let create = self
                    .qdrant
                    .create_collection(CreateCollectionBuilder::new(name).vectors_config(
                        VectorParamsBuilder::new(self.dimensions as u64, Distance::Cosine),
                    ))
                    .await;
                if create.is_err()
                    && !self
                        .qdrant
                        .collection_exists(name)
                        .await
                        .map_err(|_| Error::Unavailable)?
                {
                    return Err(Error::Unavailable);
                }
            }
            let fields: &[&str] = match name {
                scoped::COLLECTION => &["org_id", "project_id", "audience", "document_id"],
                _ => &["org_id", "project_id", "commit_sha"],
            };
            for field in fields {
                self.qdrant
                    .create_field_index(
                        CreateFieldIndexCollectionBuilder::new(name, *field, FieldType::Keyword)
                            .wait(true),
                    )
                    .await
                    .map_err(|_| Error::Unavailable)?;
            }
        }
        Ok(())
    }

    /// Drop the vector of a retired record. The canonical row already blocks retrieval.
    pub async fn forget(&self, kind: &str, id: Uuid) -> Result<(), Error> {
        let collection = Collection::ALL
            .into_iter()
            .find(|collection| collection.kind() == kind)
            .ok_or(Error::Invalid("unknown collection"))?;
        self.qdrant
            .delete_points(
                DeletePointsBuilder::new(collection.name())
                    .points(PointsIdsList {
                        ids: vec![id.to_string().into()],
                    })
                    .wait(true),
            )
            .await
            .map_err(|_| Error::Unavailable)?;
        Ok(())
    }

    /// Compare each collection's stored vector size with the configured one, then embed a fixed word.
    pub async fn health(&self) -> Value {
        let mut collections = Vec::new();
        for (name, kind) in Collection::ALL
            .map(|c| (c.name(), c.kind()))
            .into_iter()
            .chain([(scoped::COLLECTION, "documents")])
        {
            let info = self.qdrant.collection_info(name).await.ok();
            let size = info.as_ref().and_then(|info| {
                let params = info.result.as_ref()?.config.as_ref()?.params.as_ref()?;
                match params.vectors_config.as_ref()?.config.as_ref()? {
                    vectors_config::Config::Params(params) => Some(params.size),
                    vectors_config::Config::ParamsMap(_) => None,
                }
            });
            collections.push(json!({"name":name,"kind":kind,"reachable":info.is_some(),
                "dimensions":size,"matches":size.map(|size| size == self.dimensions as u64)}));
        }
        let started = std::time::Instant::now();
        let embedded = self.embedding.embed("health").await;
        json!({"collections":collections,"embedding":{"model":self.embedding.model(),"expected_dimensions":self.dimensions,
            "reachable":embedded.is_ok(),"dimensions":embedded.map(|v| v.len()).ok(),
            "latency_ms":started.elapsed().as_millis() as u64}})
    }

    async fn vector(&self, input: &str) -> Result<Vec<f32>, Error> {
        let vector = self.embedding.embed(input).await?;
        if vector.len() != self.dimensions || vector.iter().any(|value| !value.is_finite()) {
            return Err(Error::Upstream);
        }
        Ok(vector)
    }

    pub async fn index(
        &self,
        actor: Principal,
        project_id: Uuid,
        record: Record,
    ) -> Result<Vec<Uuid>, Error> {
        self.index_at(actor, project_id, record, None).await
    }

    pub async fn index_at(
        &self,
        actor: Principal,
        project_id: Uuid,
        record: Record,
        expected: Option<&str>,
    ) -> Result<Vec<Uuid>, Error> {
        let project = self.store.project(actor, project_id).await?;
        if expected.is_some_and(|sha| sha != project.current_commit) {
            return Err(Error::Conflict);
        }
        if record.text.trim().is_empty() || record.text.len() > 256_000 {
            return Err(Error::Invalid(
                "memory text must be between 1 and 256000 bytes",
            ));
        }
        if record.path.as_deref().is_some_and(restricted_path) {
            return Err(Error::Forbidden);
        }
        self.store.project_notes_allowed(actor, project_id).await?;
        let mut source = json!(record.text);
        st_core::redact(&mut source);
        let source = source.as_str().ok_or(Error::Unavailable)?;
        let pieces = if matches!(record.collection, Collection::Code) {
            chunks(
                source,
                record
                    .language
                    .as_deref()
                    .ok_or(Error::Invalid("language required for source"))?,
            )?
        } else {
            chunk_text(source)
        };
        let mut ids = Vec::with_capacity(pieces.len());
        for (line, text) in pieces {
            let mut content =
                json!({"text":text,"path":record.path,"language":record.language,"line":line});
            st_core::redact(&mut content);
            let excerpt = content["text"].as_str().ok_or(Error::Unavailable)?;
            let hash = st_core::canonical_hash(&content);
            let id = self
                .store
                .put_memory(actor, &project, record.collection.kind(), &hash, &content)
                .await?;
            let vector = self.vector(excerpt).await?;
            let payload = [
                ("org_id", actor.org_id.to_string().into()),
                ("team_id", project.team_id.to_string().into()),
                ("project_id", project.id.to_string().into()),
                ("commit_sha", project.current_commit.clone().into()),
                ("timestamp", Utc::now().to_rfc3339().into()),
                ("access_scope", "project".into()),
            ];
            self.qdrant
                .upsert_points(
                    UpsertPointsBuilder::new(
                        record.collection.name(),
                        vec![PointStruct::new(id.to_string(), vector, payload)],
                    )
                    .wait(true),
                )
                .await
                .map_err(|_| Error::Unavailable)?;
            self.store
                .mark_embedded(actor.org_id, id, self.embedding.model())
                .await?;
            ids.push(id);
        }
        self.store.bump_memory(actor.org_id, project_id).await?;
        Ok(ids)
    }

    /// Search one project collection. The flag is false when only words could be matched.
    pub async fn search(
        &self,
        actor: Principal,
        project_id: Uuid,
        collection: Collection,
        query: &str,
        take: usize,
    ) -> Result<(Vec<Match>, bool), Error> {
        let project = self.store.project(actor, project_id).await?;
        if query.trim().is_empty() || query.len() > 16_000 || !(1..=20).contains(&take) {
            return Err(Error::Invalid("invalid search size"));
        }
        let mut clean = json!(query);
        st_core::redact(&mut clean);
        let query = clean.as_str().ok_or(Error::Unavailable)?;
        let dense = match self.vector(query).await {
            Ok(vector) => self.dense(actor, &project, collection, &vector).await.ok(),
            Err(_) => None,
        };
        let semantic = dense.is_some();
        let lexical = self
            .store
            .lexical_memory(actor, &project, collection.kind(), query)
            .await?;
        let ranks = fuse([dense.unwrap_or_default(), lexical]);
        let ids: Vec<_> = ranks.iter().map(|entry| entry.0).collect();
        let rows = self
            .store
            .read_memory(actor, &project, collection.kind(), &ids)
            .await?;
        let mut rows: HashMap<_, _> = rows.into_iter().collect();
        let matches = ranks
            .into_iter()
            .filter_map(|(id, score)| {
                let record = rows.remove(&id)?;
                Some(Match {
                    id,
                    score,
                    commit: project.current_commit.clone(),
                    text: record["text"].as_str()?.to_owned(),
                    path: record["path"].as_str().map(str::to_owned),
                })
            })
            .take(take)
            .collect();
        Ok((matches, semantic))
    }

    /// Nearest records that PostgreSQL still serves. Obsolete vectors cost a page, never a result.
    async fn dense(
        &self,
        actor: Principal,
        project: &Project,
        collection: Collection,
        vector: &[f32],
    ) -> Result<Vec<(Uuid, f32)>, Error> {
        let filter = Filter::must([
            Condition::matches("org_id", actor.org_id.to_string()),
            Condition::matches("team_id", project.team_id.to_string()),
            Condition::matches("project_id", project.id.to_string()),
            Condition::matches("commit_sha", project.current_commit.clone()),
            Condition::matches("access_scope", "project".to_string()),
        ]);
        let mut found = Vec::new();
        for page in 0..PAGES {
            let near = self.page(collection.name(), &filter, vector, page).await?;
            let ids: Vec<_> = near.iter().map(|(id, _)| *id).collect();
            let last = (ids.len() as u64) < PAGE;
            let usable: HashMap<_, _> = self
                .store
                .read_memory(actor, project, collection.kind(), &ids)
                .await?
                .into_iter()
                .collect();
            found.extend(near.into_iter().filter(|(id, _)| usable.contains_key(id)));
            if last || found.len() >= ENOUGH {
                break;
            }
        }
        Ok(found)
    }

    async fn page(
        &self,
        collection: &str,
        filter: &Filter,
        vector: &[f32],
        page: u64,
    ) -> Result<Vec<(Uuid, f32)>, Error> {
        let response = self
            .qdrant
            .query(
                QueryPointsBuilder::new(collection)
                    .query(vector.to_vec())
                    .filter(filter.clone())
                    .limit(PAGE)
                    .offset(page * PAGE),
            )
            .await
            .map_err(|_| Error::Unavailable)?;
        Ok(response
            .result
            .into_iter()
            .filter_map(|point| match point.id?.point_id_options? {
                point_id::PointIdOptions::Uuid(id) => {
                    Some((Uuid::parse_str(&id).ok()?, point.score))
                }
                point_id::PointIdOptions::Num(_) => None,
            })
            .collect())
    }
}

/// Candidates are read in pages, so a run of obsolete vectors cannot hide a usable one.
const PAGE: u64 = 50;
const PAGES: u64 = 10;
const ENOUGH: usize = 20;

/// Reciprocal rank fusion of vector and word matches. Vectors always have a nearest text, however far
/// away, so at the same rank a word match goes first. Each list may join several collections, because its
/// scores come from one embedding model or one ranking function. Equal scores share a rank.
fn fuse<T: Ord + Copy + std::hash::Hash>([dense, lexical]: [Vec<(T, f32)>; 2]) -> Vec<(T, f64)> {
    let mut ranks = HashMap::<T, f64>::new();
    for (list, offset) in [(dense, 61.0), (lexical, 60.5)] {
        let mut list = list;
        list.sort_by(|(a, x), (b, y)| y.total_cmp(x).then_with(|| a.cmp(b)));
        let mut place = (0, f32::INFINITY);
        for (rank, (id, score)) in list.into_iter().enumerate() {
            if score < place.1 {
                place = (rank, score);
            }
            *ranks.entry(id).or_default() += 1.0 / (offset + place.0 as f64);
        }
    }
    let mut ranks: Vec<_> = ranks.into_iter().collect();
    ranks.sort_by(|(a, x), (b, y)| y.total_cmp(x).then_with(|| a.cmp(b)));
    ranks
}

/// Read a staged file into the pieces that will be stored. Fails for a path that must never be indexed.
pub fn extract(
    path: &str,
    language: Option<&str>,
    text: &str,
) -> Result<Vec<st_store::memory::Extract>, Error> {
    if restricted_path(path) {
        return Err(Error::Forbidden);
    }
    let mut source = json!(text);
    st_core::redact(&mut source);
    let source = source.as_str().ok_or(Error::Unavailable)?;
    let (kind, pieces) = match language {
        Some(language) => ("code", chunks(source, language)?),
        None => ("context", chunk_text(source)),
    };
    Ok(pieces
        .into_iter()
        .filter(|(_, text)| !text.trim().is_empty())
        .map(|(line, text)| st_store::memory::Extract {
            kind,
            content: json!({"text":text,"path":path,"language":language,"line":line}),
            retired: false,
        })
        .collect())
}

pub fn indexable(path: &str) -> bool {
    !restricted_path(path)
}

fn restricted_path(path: &str) -> bool {
    let mut parts = path.split(['/', '\\']);
    parts.any(|piece| {
        piece.is_empty()
            || piece == ".."
            || piece == ".git"
            || piece.starts_with(".env")
            || piece.ends_with(".pem")
            || piece.ends_with(".key")
    })
}

fn chunk_text(source: &str) -> Vec<(usize, String)> {
    let mut out = Vec::new();
    let mut start = 0;
    let mut start_line = 1;
    for (offset, _) in source.char_indices() {
        if offset - start >= 4000 {
            let piece = &source[start..offset];
            out.push((start_line, piece.to_owned()));
            start_line += piece.bytes().filter(|byte| *byte == b'\n').count();
            start = offset;
        }
    }
    if start < source.len() {
        out.push((start_line, source[start..].to_owned()));
    }
    out
}

fn chunks(source: &str, language: &str) -> Result<Vec<(usize, String)>, Error> {
    let grammar = match language {
        "rust" => tree_sitter_rust::LANGUAGE,
        "java" => tree_sitter_java::LANGUAGE,
        "typescript" => tree_sitter_typescript::LANGUAGE_TYPESCRIPT,
        "tsx" => tree_sitter_typescript::LANGUAGE_TSX,
        "python" => tree_sitter_python::LANGUAGE,
        _ => return Err(Error::Invalid("unsupported source language")),
    };
    let mut parser = Parser::new();
    parser
        .set_language(&grammar.into())
        .map_err(|_| Error::Unavailable)?;
    let tree = parser
        .parse(source, None)
        .ok_or(Error::Invalid("source could not be parsed"))?;
    let mut parts = Vec::new();
    let mut cursor = tree.root_node().walk();
    for node in tree.root_node().named_children(&mut cursor) {
        add_symbol(node, source, &mut parts);
    }
    if parts.is_empty() {
        parts = chunk_text(source);
    }
    Ok(parts)
}

fn add_symbol(node: Node<'_>, source: &str, chunks: &mut Vec<(usize, String)>) {
    let Some(text) = source.get(node.byte_range()) else {
        return;
    };
    let start = node.start_position().row;
    chunks.extend(
        chunk_text(text)
            .into_iter()
            .map(|(line, text)| (line + start, text)),
    );
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn partitions_symbols_and_caps_utf8_chunks() {
        let input = "fn first() {}\nfn second() {}";
        let parts = chunks(input, "rust").expect("Rust grammar");
        assert_eq!(
            parts,
            vec![(1, "fn first() {}".into()), (2, "fn second() {}".into())]
        );
        let unicode = "☀".repeat(2000);
        assert_eq!(
            chunk_text(&unicode)
                .into_iter()
                .map(|(_, text)| text)
                .collect::<String>(),
            unicode
        );
        assert!(restricted_path("src/../secret"));
    }
}
