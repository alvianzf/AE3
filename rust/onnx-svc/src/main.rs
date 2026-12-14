use std::{
    env,
    net::SocketAddr,
    path::PathBuf,
    sync::{Arc, Mutex, OnceLock},
};

use axum::{
    extract::State,
    http::StatusCode,
    routing::{get, post},
    Json, Router,
};
use hf_hub::api::sync::Api;
use ort::{session::Session, value::Tensor};
use serde::{Deserialize, Serialize};
use tokenizers::{PaddingParams, PaddingStrategy, Tokenizer, TruncationParams};

const RERANK_MODEL_REPO: &str = "Xenova/ms-marco-MiniLM-L-6-v2";
const EMBED_MODEL_REPO: &str = "Xenova/all-MiniLM-L6-v2";
const MAX_SEQ_LEN: usize = 512;

struct ModelBundle {
    session: Mutex<Session>,
    tokenizer: Tokenizer,
    has_token_type_ids: bool,
}

#[derive(Clone)]
struct AppState {
    ort_env: Arc<ort::environment::Environment>,
    reranker: Arc<OnceLock<Result<Arc<ModelBundle>, String>>>,
    embedder: Arc<OnceLock<Result<Arc<ModelBundle>, String>>>,
}

#[derive(Deserialize)]
struct RerankReq {
    query: String,
    passages: Vec<String>,
}

#[derive(Serialize)]
struct RerankResp {
    scores: Vec<f32>,
}

#[derive(Deserialize)]
struct EmbedReq {
    texts: Vec<String>,
}

#[derive(Serialize)]
struct EmbedResp {
    embeddings: Vec<Vec<f32>>,
}

#[derive(Serialize)]
struct HealthResp {
    status: &'static str,
}

fn load_bundle(repo_id: &str, ort_env: &ort::environment::Environment) -> Result<Arc<ModelBundle>, String> {
    let api = Api::new().map_err(|e| format!("hf-hub init failed: {e}"))?;
    let repo = api.model(repo_id.to_string());
    let model_path: PathBuf = repo
        .get("onnx/model.onnx")
        .map_err(|e| format!("failed to download onnx/model.onnx for {repo_id}: {e}"))?;
    let tok_path: PathBuf = repo
        .get("tokenizer.json")
        .map_err(|e| format!("failed to download tokenizer.json for {repo_id}: {e}"))?;

    let mut tokenizer =
        Tokenizer::from_file(&tok_path).map_err(|e| format!("tokenizer load failed: {e}"))?;
    tokenizer
        .with_truncation(Some(TruncationParams {
            max_length: MAX_SEQ_LEN,
            ..Default::default()
        }))
        .map_err(|e| format!("truncation config failed: {e}"))?;
    tokenizer.with_padding(Some(PaddingParams {
        strategy: PaddingStrategy::BatchLongest,
        ..Default::default()
    }));

    let session = Session::builder(ort_env)
        .map_err(|e| format!("ort session builder failed: {e}"))?
        .with_intra_threads(2)
        .map_err(|e| format!("ort threads failed: {e}"))?
        .commit_from_file(&model_path)
        .map_err(|e| format!("ort model load failed: {e}"))?;

    let has_token_type_ids = session
        .inputs()
        .iter()
        .any(|i| i.name() == "token_type_ids");

    Ok(Arc::new(ModelBundle {
        session: Mutex::new(session),
        tokenizer,
        has_token_type_ids,
    }))
}

fn get_reranker(state: &AppState) -> Result<Arc<ModelBundle>, (StatusCode, String)> {
    state
        .reranker
        .get_or_init(|| load_bundle(RERANK_MODEL_REPO, &state.ort_env))
        .as_ref()
        .map(Arc::clone)
        .map_err(|e| (StatusCode::INTERNAL_SERVER_ERROR, e.clone()))
}

fn get_embedder(state: &AppState) -> Result<Arc<ModelBundle>, (StatusCode, String)> {
    state
        .embedder
        .get_or_init(|| load_bundle(EMBED_MODEL_REPO, &state.ort_env))
        .as_ref()
        .map(Arc::clone)
        .map_err(|e| (StatusCode::INTERNAL_SERVER_ERROR, e.clone()))
}

async fn health() -> Json<HealthResp> {
    Json(HealthResp { status: "ok" })
}

async fn rerank(
    State(state): State<AppState>,
    Json(req): Json<RerankReq>,
) -> Result<Json<RerankResp>, (StatusCode, String)> {
    if req.passages.is_empty() {
        return Ok(Json(RerankResp { scores: vec![] }));
    }
    let bundle = tokio::task::spawn_blocking(move || {
        let b = get_reranker(&state)?;
        let mut scores = Vec::with_capacity(req.passages.len());
        for chunk in req.passages.chunks(16) {
            let pairs: Vec<(String, String)> = chunk
                .iter()
                .map(|p| (req.query.clone(), p.clone()))
                .collect();
            let encodings = b
                .tokenizer
                .encode_batch(pairs, true)
                .map_err(|e| (StatusCode::INTERNAL_SERVER_ERROR, format!("tokenize failed: {e}")))?;

            let batch_size = encodings.len();
            let seq_len = encodings[0].get_ids().len();
            let mut input_ids = Vec::with_capacity(batch_size * seq_len);
            let mut attention_mask = Vec::with_capacity(batch_size * seq_len);
            let mut token_type_ids = Vec::with_capacity(batch_size * seq_len);
            for enc in &encodings {
                input_ids.extend(enc.get_ids().iter().map(|&x| x as i64));
                attention_mask.extend(enc.get_attention_mask().iter().map(|&x| x as i64));
                token_type_ids.extend(enc.get_type_ids().iter().map(|&x| x as i64));
            }

            let ids_t = Tensor::from_array(([batch_size, seq_len], input_ids))
                .map_err(|e| (StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?;
            let mask_t = Tensor::from_array(([batch_size, seq_len], attention_mask))
                .map_err(|e| (StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?;

            let mut session = b.session.lock().unwrap();
            let outputs = if b.has_token_type_ids {
                let type_t = Tensor::from_array(([batch_size, seq_len], token_type_ids))
                    .map_err(|e| (StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?;
                session
                    .run(ort::inputs![
                        "input_ids" => ids_t,
                        "attention_mask" => mask_t,
                        "token_type_ids" => type_t
                    ])
                    .map_err(|e| (StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?
            } else {
                session
                    .run(ort::inputs![
                        "input_ids" => ids_t,
                        "attention_mask" => mask_t
                    ])
                    .map_err(|e| (StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?
            };

            let (_shape, data) = outputs[0]
                .try_extract_tensor::<f32>()
                .map_err(|e| (StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?;
            scores.extend_from_slice(data);
        }
        Ok::<Vec<f32>, (StatusCode, String)>(scores)
    })
    .await
    .map_err(|e| (StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))??;

    Ok(Json(RerankResp { scores: bundle }))
}

async fn embed(
    State(state): State<AppState>,
    Json(req): Json<EmbedReq>,
) -> Result<Json<EmbedResp>, (StatusCode, String)> {
    if req.texts.is_empty() {
        return Ok(Json(EmbedResp { embeddings: vec![] }));
    }
    let embeddings = tokio::task::spawn_blocking(move || {
        let b = get_embedder(&state)?;
        let mut out = Vec::with_capacity(req.texts.len());
        for chunk in req.texts.chunks(32) {
            let inputs: Vec<String> = chunk.to_vec();
            let encodings = b
                .tokenizer
                .encode_batch(inputs, true)
                .map_err(|e| (StatusCode::INTERNAL_SERVER_ERROR, format!("tokenize failed: {e}")))?;

            let batch_size = encodings.len();
            let seq_len = encodings[0].get_ids().len();
            let mut input_ids = Vec::with_capacity(batch_size * seq_len);
            let mut attention_mask = Vec::with_capacity(batch_size * seq_len);
            let mut token_type_ids = Vec::with_capacity(batch_size * seq_len);
            for enc in &encodings {
                input_ids.extend(enc.get_ids().iter().map(|&x| x as i64));
                attention_mask.extend(enc.get_attention_mask().iter().map(|&x| x as i64));
                token_type_ids.extend(enc.get_type_ids().iter().map(|&x| x as i64));
            }

            let ids_t = Tensor::from_array(([batch_size, seq_len], input_ids))
                .map_err(|e| (StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?;
            let mask_t = Tensor::from_array(([batch_size, seq_len], attention_mask.clone()))
                .map_err(|e| (StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?;

            let mut session = b.session.lock().unwrap();
            let outputs = if b.has_token_type_ids {
                let type_t = Tensor::from_array(([batch_size, seq_len], token_type_ids))
                    .map_err(|e| (StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?;
                session
                    .run(ort::inputs![
                        "input_ids" => ids_t,
                        "attention_mask" => mask_t,
                        "token_type_ids" => type_t
                    ])
                    .map_err(|e| (StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?
            } else {
                session
                    .run(ort::inputs![
                        "input_ids" => ids_t,
                        "attention_mask" => mask_t
                    ])
                    .map_err(|e| (StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?
            };

            let (shape, data) = outputs[0]
                .try_extract_tensor::<f32>()
                .map_err(|e| (StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?;
            let hidden = shape[2] as usize;

            for b_idx in 0..batch_size {
                let mut pooled = vec![0.0f32; hidden];
                let mut count = 0.0f32;
                for t_idx in 0..seq_len {
                    let m = attention_mask[b_idx * seq_len + t_idx] as f32;
                    if m > 0.0 {
                        count += m;
                        let offset = (b_idx * seq_len + t_idx) * hidden;
                        for h in 0..hidden {
                            pooled[h] += data[offset + h] * m;
                        }
                    }
                }
                let denom = count.max(1e-9);
                let mut norm_sq = 0.0f32;
                for v in &mut pooled {
                    *v /= denom;
                    norm_sq += *v * *v;
                }
                let norm = norm_sq.sqrt().max(1e-12);
                for v in &mut pooled {
                    *v /= norm;
                }
                out.push(pooled);
            }
        }
        Ok::<Vec<Vec<f32>>, (StatusCode, String)>(out)
    })
    .await
    .map_err(|e| (StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))??;

    Ok(Json(EmbedResp { embeddings }))
}

#[tokio::main]
async fn main() {
    let addr_str = env::var("ONNX_BIND").unwrap_or_else(|_| "127.0.0.1:8003".to_string());
    let addr: SocketAddr = addr_str.parse().expect("invalid ONNX_BIND");
    let ort_env = Arc::new(
        ort::init()
            .with_name("clinic-onnx")
            .build()
            .expect("ort environment init failed"),
    );
    let state = AppState {
        ort_env,
        reranker: Arc::new(OnceLock::new()),
        embedder: Arc::new(OnceLock::new()),
    };
    let app = Router::new()
        .route("/health", get(health))
        .route("/rerank", post(rerank))
        .route("/embed", post(embed))
        .with_state(state);

    println!("clinic-onnx listening on {addr}");
    let listener = tokio::net::TcpListener::bind(addr).await.expect("bind failed");
    axum::serve(listener, app).await.expect("serve failed");
}
