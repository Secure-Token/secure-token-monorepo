//! Retrieval over a selected set of scopes, and the vectors behind team, group and personal text.
use super::*;
use st_store::memory::{Access, Passage, RecordHit};

pub(crate) const COLLECTION: &str = "scoped_memory";

/// Whether meaning could be searched, or only words.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Semantic {
    Ready,
    Unavailable,
    NotConfigured,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, Hash, Serialize, Deserialize)]
pub enum Hit {
    Code(Uuid),
    Context(Uuid),
    Document(Uuid, i32),
}

/// Ranked identifiers, safe to keep briefly: no text and no titles.
#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Found {
    pub hits: Vec<(Hit, f64)>,
    pub semantic: Semantic,
}

/// Search every selected scope with one embedding call. Without vectors it still searches words.
pub async fn find(
    store: &Store,
    memory: Option<&Memory>,
    actor: Principal,
    access: &Access,
    local: bool,
    query: &str,
) -> Result<Found, Error> {
    let mut clean = json!(query);
    st_core::redact(&mut clean);
    let query = clean.as_str().ok_or(Error::Unavailable)?;
    if query.trim().is_empty() {
        let semantic = if memory.is_some() {
            Semantic::Ready
        } else {
            Semantic::NotConfigured
        };
        return Ok(Found {
            hits: Vec::new(),
            semantic,
        });
    }
    let project = access.project();
    let mut semantic = Semantic::NotConfigured;
    let mut dense = (Vec::new(), Vec::new(), Vec::new());
    if let Some(memory) = memory {
        let searched = async {
            let vector = memory.vector(query).await?;
            tokio::try_join!(
                memory.dense(actor, &project, Collection::Code, &vector),
                memory.dense(actor, &project, Collection::Context, &vector),
                memory.nearest(access, local, &vector),
            )
        };
        semantic = match tokio::time::timeout(Duration::from_secs(12), searched).await {
            Ok(Ok(found)) => {
                dense = found;
                Semantic::Ready
            }
            _ => {
                tracing::warn!("semantic search unavailable; using words only");
                Semantic::Unavailable
            }
        };
    }
    let (code, context, documents) = tokio::try_join!(
        store.lexical_memory(actor, &project, "code", query),
        store.lexical_memory(actor, &project, "context", query),
        store.lexical_passages(access, local, query),
    )?;
    let join =
        |code: Vec<(Uuid, f32)>, context: Vec<(Uuid, f32)>, documents: Vec<(Uuid, i32, f32)>| {
            let code = code.into_iter().map(|(id, s)| (Hit::Code(id), s));
            let context = context.into_iter().map(|(id, s)| (Hit::Context(id), s));
            let documents = documents
                .into_iter()
                .map(|(id, seq, s)| (Hit::Document(id, seq), s));
            code.chain(context).chain(documents).collect::<Vec<_>>()
        };
    let mut hits = fuse([
        join(dense.0, dense.1, dense.2),
        join(code, context, documents),
    ]);
    hits.truncate(120);
    Ok(Found { hits, semantic })
}

/// Read the text behind the identifiers. Permission, version and lifecycle are checked by this read.
pub async fn open(
    store: &Store,
    actor: Principal,
    access: &Access,
    local: bool,
    hits: &[(Hit, f64)],
) -> Result<(HashMap<Hit, Passage>, HashMap<Hit, RecordHit>), Error> {
    let project = access.project();
    let mut wanted = (Vec::new(), Vec::new(), Vec::new());
    for (hit, _) in hits {
        match hit {
            Hit::Code(id) => wanted.0.push(*id),
            Hit::Context(id) => wanted.1.push(*id),
            Hit::Document(id, seq) => wanted.2.push((*id, *seq)),
        }
    }
    let (code, context, passages) = tokio::try_join!(
        store.read_memory(actor, &project, "code", &wanted.0),
        store.read_memory(actor, &project, "context", &wanted.1),
        store.read_passages(access, local, &wanted.2),
    )?;
    let record = |kind: &'static str, id: Uuid, content: &Value| RecordHit {
        id,
        kind,
        path: content["path"].as_str().map(str::to_owned),
        line: content["line"].as_i64(),
        text: content["text"].as_str().unwrap_or_default().to_owned(),
    };
    let mut records = HashMap::new();
    for (id, content) in &code {
        records.insert(Hit::Code(*id), record("code", *id, content));
    }
    for (id, content) in &context {
        records.insert(Hit::Context(*id), record("context", *id, content));
    }
    let passages = passages
        .into_iter()
        .map(|p| (Hit::Document(p.document, p.seq), p))
        .collect();
    Ok((passages, records))
}

impl Memory {
    async fn nearest(
        &self,
        access: &Access,
        local: bool,
        vector: &[f32],
    ) -> Result<Vec<(Uuid, i32, f32)>, Error> {
        let audiences = access.audiences();
        if audiences.is_empty() {
            return Ok(Vec::new());
        }
        let filter = Filter::must([
            Condition::matches("org_id", access.org_id.to_string()),
            Condition::matches("project_id", access.project_id.to_string()),
            Condition::matches("audience", audiences),
        ]);
        let mut found = Vec::new();
        for page in 0..PAGES {
            let near = self.page(COLLECTION, &filter, vector, page).await?;
            let ids: Vec<_> = near.iter().map(|(id, _)| *id).collect();
            let last = (ids.len() as u64) < PAGE;
            let usable: HashMap<Uuid, (Uuid, i32)> = self
                .store
                .eligible_points(access, local, &ids)
                .await?
                .into_iter()
                .map(|(point, document, seq)| (point, (document, seq)))
                .collect();
            found.extend(near.iter().filter_map(|(id, score)| {
                let (document, seq) = usable.get(id)?;
                Some((*document, *seq, *score))
            }));
            if last || found.len() >= ENOUGH {
                break;
            }
        }
        Ok(found)
    }
}
