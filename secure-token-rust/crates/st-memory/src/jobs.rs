//! The worker side of the memory queue. Every step can be repeated after a crash.
use super::*;
use qdrant_client::qdrant::{
    vector_output::Vector, vectors_output::VectorsOptions, GetPointsBuilder,
};
use st_store::memory::Job;

const GONE: &str = "the vector store did not answer";
const MODEL: &str = "the embedding model did not answer";
const DATABASE: &str = "the database did not answer";

/// Process one due job. Returns false when there is nothing to do.
pub async fn work_once(store: &Store, memory: Option<&Memory>) -> Result<bool, Error> {
    let lease = Uuid::new_v4();
    let Some(job) = store.claim_memory_job(lease).await? else {
        return Ok(false);
    };
    let outcome = match memory {
        Some(memory) => memory.process(&job, lease).await,
        // The text is searchable by words as soon as it is saved. Vectors are added when a store is configured.
        None => Ok(Some("words only: no vector store is configured")),
    };
    if let Err(problem) = outcome {
        tracing::warn!(job=%job.id, action=job.action, attempt = job.attempts, problem, "memory job deferred");
    }
    store.finish_memory_job(&job, lease, outcome).await?;
    Ok(true)
}

impl Memory {
    pub async fn queue_outdated(&self) -> Result<u64, Error> {
        self.store
            .queue_outdated(
                self.embedding.model(),
                self.dimensions as i32,
                self.embedding.local(),
            )
            .await
    }

    async fn process(&self, job: &Job, lease: Uuid) -> Result<Option<&'static str>, &'static str> {
        match job.action.as_str() {
            "index" => self.index_document(job, lease).await,
            "file" => self.index_file(job, lease).await,
            "forget" => {
                self.drop_where(COLLECTIONS_SCOPED, job, "document_id", &job.subject)
                    .await
            }
            _ => {
                self.drop_where(
                    &["code_chunks", "team_context"],
                    job,
                    "commit_sha",
                    &job.subject,
                )
                .await
            }
        }
    }

    async fn index_document(
        &self,
        job: &Job,
        lease: Uuid,
    ) -> Result<Option<&'static str>, &'static str> {
        let id: Uuid = job.subject.parse().map_err(|_| "unreadable job")?;
        let org = job.org_id;
        let model = self.embedding.model();
        let size = self.dimensions as i32;
        let load = || async {
            self.store
                .document_points(org, id)
                .await
                .map_err(|_| DATABASE)
        };
        let Some(place) = load().await? else {
            return self
                .drop_where(COLLECTIONS_SCOPED, job, "document_id", &job.subject)
                .await;
        };
        if place.local_only && !self.embedding.local() {
            return Ok(Some("words only: this text may not leave local models"));
        }
        for point in self
            .store
            .missing_points(org, id, model, size)
            .await
            .map_err(|_| DATABASE)?
        {
            let vector = self.vector(&point.text).await.map_err(|_| MODEL)?;
            let payload = [
                ("org_id", org.to_string()),
                ("project_id", job.project_id.to_string()),
                ("audience", place.audience.clone()),
                ("document_id", id.to_string()),
            ];
            self.put(scoped::COLLECTION, point.id, vector, &payload)
                .await?;
            self.store
                .mark_point(org, point.id, model, size)
                .await
                .map_err(|_| DATABASE)?;
            if !self
                .store
                .extend_memory_job(job, lease)
                .await
                .map_err(|_| DATABASE)?
            {
                break;
            }
        }
        // It may have been withdrawn while it was being embedded.
        if load().await?.is_none() {
            return self
                .drop_where(COLLECTIONS_SCOPED, job, "document_id", &job.subject)
                .await;
        }
        let old = self
            .store
            .superseded_points(org, id)
            .await
            .map_err(|_| DATABASE)?;
        if !old.is_empty() {
            let ids = old.iter().map(|id| id.to_string().into()).collect();
            self.qdrant
                .delete_points(
                    DeletePointsBuilder::new(scoped::COLLECTION)
                        .points(PointsIdsList { ids })
                        .wait(true),
                )
                .await
                .map_err(|_| GONE)?;
            self.store
                .clear_points(org, &old)
                .await
                .map_err(|_| DATABASE)?;
        }
        Ok(None)
    }

    async fn index_file(
        &self,
        job: &Job,
        lease: Uuid,
    ) -> Result<Option<&'static str>, &'static str> {
        let (commit, path) = job.subject.split_once(' ').ok_or("unreadable job")?;
        let model = self.embedding.model();
        let Some((kind, team, points)) = self
            .store
            .file_points(job.org_id, job.project_id, commit, path, model)
            .await
            .map_err(|_| DATABASE)?
        else {
            return Ok(None);
        };
        let collection = if kind == "code" {
            Collection::Code.name()
        } else {
            Collection::Context.name()
        };
        for point in points {
            let copied = match point.twin {
                Some(twin) => self.stored(collection, twin).await?,
                None => None,
            };
            let vector = match copied {
                Some(vector) => vector,
                None => self.vector(&point.text).await.map_err(|_| MODEL)?,
            };
            let payload = [
                ("org_id", job.org_id.to_string()),
                ("team_id", team.to_string()),
                ("project_id", job.project_id.to_string()),
                ("commit_sha", commit.to_owned()),
                ("access_scope", "project".to_owned()),
            ];
            self.put(collection, point.id, vector, &payload).await?;
            self.store
                .mark_embedded(job.org_id, point.id, model)
                .await
                .map_err(|_| DATABASE)?;
            if !self
                .store
                .extend_memory_job(job, lease)
                .await
                .map_err(|_| DATABASE)?
            {
                break;
            }
        }
        Ok(None)
    }

    async fn stored(&self, collection: &str, id: Uuid) -> Result<Option<Vec<f32>>, &'static str> {
        let found = self
            .qdrant
            .get_points(
                GetPointsBuilder::new(collection, vec![id.to_string().into()]).with_vectors(true),
            )
            .await
            .map_err(|_| GONE)?;
        let vector = found.result.into_iter().next().and_then(|point| {
            match point.vectors?.vectors_options? {
                VectorsOptions::Vector(output) => match output.into_vector() {
                    Vector::Dense(dense) => Some(dense.data),
                    _ => None,
                },
                VectorsOptions::Vectors(_) => None,
            }
        });
        Ok(vector.filter(|v| v.len() == self.dimensions))
    }

    async fn put(
        &self,
        collection: &str,
        id: Uuid,
        vector: Vec<f32>,
        payload: &[(&'static str, String)],
    ) -> Result<(), &'static str> {
        let payload: HashMap<String, qdrant_client::qdrant::Value> = payload
            .iter()
            .map(|(key, value)| ((*key).to_owned(), value.clone().into()))
            .collect();
        self.qdrant
            .upsert_points(
                UpsertPointsBuilder::new(
                    collection,
                    vec![PointStruct::new(id.to_string(), vector, payload)],
                )
                .wait(true),
            )
            .await
            .map_err(|_| GONE)?;
        Ok(())
    }

    async fn drop_where(
        &self,
        collections: &[&str],
        job: &Job,
        field: &str,
        value: &str,
    ) -> Result<Option<&'static str>, &'static str> {
        for collection in collections {
            self.qdrant
                .delete_points(
                    DeletePointsBuilder::new(*collection)
                        .points(Filter::must([
                            Condition::matches("org_id", job.org_id.to_string()),
                            Condition::matches("project_id", job.project_id.to_string()),
                            Condition::matches(field, value.to_owned()),
                        ]))
                        .wait(true),
                )
                .await
                .map_err(|_| GONE)?;
        }
        Ok(None)
    }
}

const COLLECTIONS_SCOPED: &[&str] = &[scoped::COLLECTION];
