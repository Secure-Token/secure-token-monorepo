use super::*;
use axum::response::{
    sse::{Event, KeepAlive},
    Sse,
};

pub(super) async fn start(
    State(g): State<Gateway>,
    Path(id): Path<Uuid>,
    h: HeaderMap,
    Json(r): Json<Run>,
) -> Result<Response, ApiError> {
    let a = g.spending_actor(&h).await?;
    let task = load(&g, a, id).await?;
    if task.owner_id != a.user_id {
        return Err(Error::Forbidden.into());
    }
    if task.version != r.version
        || task.max_attempts - task.version < 3
        || !matches!(task.state.as_str(), "ready" | "revision")
    {
        return Err(Error::Conflict.into());
    }
    let stream = async_stream::stream! {
        for (index,agent) in ["planner","analyst","engineer"].into_iter().enumerate(){
            let version=r.version+index as i32;
            let stage=Run{version,agent:agent.into(),..r.clone()};
            yield Ok::<_,Infallible>(Event::default().data(json!({"agent":agent,"phase":"starting","version":version}).to_string()));
            // Complete accounting for a started request even if the client disconnects.
            let gateway=g.clone();
            let headers=h.clone();
            let result=tokio::spawn(async move{execute(gateway,id,headers,stage,index<2).await}).await;
            match result {
                Ok(Ok(Json(t)))=>{
                    let expected=if index<2 {"revision"}else{"verify"};
                    let ok=t["state"]==expected && t["version"]==version+1;
                    yield Ok(Event::default().data(json!({"agent":agent,"phase":if ok {"finished"}else{"stopped"},"version":t["version"],"state":t["state"],"spent":t["spent"]}).to_string()));
                    if !ok{break;}
                }
                result=>{
                    let code=match result{Ok(Err(e))=>e.into_response().status().as_u16(),_=>500};
                    yield Ok(Event::default().data(json!({"agent":agent,"phase":"stopped","status":code}).to_string()));
                    break;
                }
            }
        }
    };
    Ok(Sse::new(stream)
        .keep_alive(KeepAlive::default())
        .into_response())
}
