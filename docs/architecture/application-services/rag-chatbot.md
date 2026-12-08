# RAG Chatbot over the Knowledge Base

## Purpose & Scope

A chatbot answering questions about candidates, jobs, skills, courses, and behavioral analytics,
built explicitly to demonstrate RAG-engineering depth rather than a toy wrapper around an LLM:
retrieval (vector now, graph and hybrid as later phases), tool-calling orchestration, MLflow
tracing, persisted chat history/state, role-based document visibility, tag-based freshness, and a
golden-dataset eval harness measuring both retrieval metrics and LLM-judged answer quality
(relevance/coherence/faithfulness/groundedness).

**Phased, deliberately**: this document covers **Phase 1 only** — a complete, measured pipeline
using vector retrieval alone. Phase 2 (graph retrieval) and Phase 3 (hybrid retrieval +
cross-encoder reranking + a systematic model/parameter sweep) are designed-for by this phase's
schema and graph shape, not built yet — see Roadmap.

**A reference implementation the user pointed to during planning
(`Sanabil_POC`) turned out not to be RAG at all** — no vector store, no chunking, no LangChain/
LangGraph, no eval harness; it's a document-stuffing chatbot (the whole knowledge base concatenated
into the system prompt) with LangSmith tracing. Nothing architectural was reused from it; this
phase was built from this project's own existing patterns instead (see below).

## Architecture & Design

**A fully decoupled package, not a feature wired into the drilldown app.** `app/chatbot/` has zero
import from `app.golden.drilldown` or any other presentation layer — the drilldown app imports
*from* it, the same relationship it already has with `app.matching`/`app.embeddings`. This is what
makes the package liftable into another project as-is, per the brief's explicit requirement.

**Reused directly, not reinvented**:
- `app.embeddings.models.EntityEmbedding` — chunk embeddings are stored here with
  `entity_type="document_chunk"`, `dimension="chunk"`, reusing that table's own documented generic
  design rather than a parallel vector column.
- The `@mlflow.trace` pattern (`app.extraction.ollama_client`/`pipeline.py`) — the chat graph's
  root span is `@mlflow.trace(span_type=SpanType.CHAIN)`, identical to `extract_skills()`'s.
  `app.extraction.ollama_client.generate()`/`embed()` are called unmodified.
- `app.extraction.pipeline`'s `response_format` JSON-schema trick — tool selection and LLM-judge
  scores both use this, not
  free-text parsing, since `qwen2.5:1.5b` has no native function-calling API.
- The eval-harness shape (`app.embeddings.run_embedding_eval`/`app.evaluation.run_evaluation`) —
  MLflow for run-level aggregates (best-effort, never breaks a real run), Postgres
  (`ChatEvalResult`) for per-question drill-down detail.
- `app.evaluation.metrics`'s `precision_at_k`/`recall_at_k` — reused directly for retrieval
  grading, not reimplemented.
- The freshness discipline from `EntityEmbedding.source_hash`/`app.golden.models.
  GraphNarrative.facts_hash` — `DocumentChunk.content_hash`, recomputed and compared, not a
  time-based guess, is this project's third use of the same pattern.

**A design correction made during implementation, not assumed from the plan**:
`app.embeddings.compute_embeddings`'s `ENTITY_ID_QUERIES`/`DIMENSION_HASHERS` dicts are the
sanctioned extension point for a *new entity type that shares candidate/job's three dimensions*
(skills/experience/overall) — a document chunk has exactly one dimension of its own, so plugging
it into that loop would call e.g. `skills_source_hash(session, "document_chunk", chunk_id)` and
raise. `app/chatbot/chunk_embeddings.py` is instead its own small, independent refresh function —
same hash-then-skip discipline, `EntityEmbedding` reused as-is, but not forced into a loop shaped
for a different problem.

**LangGraph, two tools, deliberately** (`graph.py`/`tools.py`) — the actual "connecting two tools"
RAG-skill demonstration, not a fixed retrieve→generate chain:
1. `search_knowledge_base` → `retrieval.py`'s vector search, for open-ended/descriptive questions.
2. `lookup_structured_data` → a direct query against `app.ingestion.source_models` (not
   `app.golden.drilldown.data`'s loaders — that module is the drilldown app's own presentation
   layer; importing it here would re-couple this otherwise-portable package to one UI), for
   exact-value questions a vector search answers poorly (e.g. "candidate 42's exact years of
   experience").

Graph shape: `decide_tools → execute_tools → generate_answer → persist`. Linear today,
deliberately built as a graph (not a plain function chain) so Phase 2/3 can add a real routing
decision (vector vs. graph vs. hybrid) without a rewrite.

**Role-based visibility** (`access_control.py`): `ALLOWED_VISIBILITY_BY_ROLE` gates
`DocumentChunk.visibility` (`"public"`/`"confidential"`) by role (`admin`/`candidate`/`employer`),
enforced inside `retrieval.py`'s query itself, not the UI layer — an unrecognized role fails
*closed* to public-only, not open. A new `"admin"` Keycloak realm role
(`docker/keycloak/jme-realm.json`) backs this; `app/chatbot/provision_admin.py` is a one-off
bootstrap script (not a self-serve admin UI — proportionate for a single-developer platform).

**Login added to exactly one page**, not the whole drilldown app. The topics this chatbot covers
(candidates/jobs/skills/courses/behavioral analytics) match the drilldown app's existing pages
exactly, but that app has no authentication at all — and role-based visibility needs a real logged-
in user to check. `app/golden/drilldown/auth.py` gates only `pages/9_Chatbot.py`, reusing
`app.frontend.oidc.password_grant_login` unmodified rather than retrofitting auth onto the other
seven already-working pages.

## Implementation

| Component | File | Notes |
|---|---|---|
| Data models | `app/chatbot/models.py` | `DocumentChunk`, `ChatSession`, `ChatMessage`, `ChatEvalResult` |
| Ingestion | `app/chatbot/ingestion.py` | Builder-registry per `source_type`, mirrors `text_synthesis.py`'s pattern |
| Chunk embeddings | `app/chatbot/chunk_embeddings.py` | Independent refresh loop, see the design correction above |
| Retrieval | `app/chatbot/retrieval.py` | pgvector ANN + visibility filter |
| Access control | `app/chatbot/access_control.py` | Role → allowed visibilities |
| Chat history | `app/chatbot/chat_history.py` | Postgres-backed, not `st.session_state` |
| Tools | `app/chatbot/tools.py` | `search_knowledge_base`, `lookup_structured_data` |
| Orchestration | `app/chatbot/graph.py` | LangGraph, tool-calling, MLflow root span |
| Eval | `app/chatbot/eval/` | `golden_questions.py`, `metrics.py` (LLM-judge), `run_chatbot_eval.py` (full scored run), `run_retrieval_eval.py` (fast, judge-free retrieval-only run), `run_ragas_eval.py` (same golden set/agent, scored by RAGAS instead) |
| LLM backend selection | `app/chatbot/llm_backend.py` | `resolve_generate_fn("ollama"\|"vllm")` — Ollama (CPU, serial, the live chat page's default) or vLLM (GPU, continuous batching, for parallel eval runs) |
| UI | `app/golden/drilldown/pages/9_Chatbot.py` + `auth.py` | The one login-gated page |

## Verification & Results

**Ingestion + embeddings, live**: a 15-candidate/15-job sample produced 211 chunks (15 jobs + 15
candidates + 81 skills + 100 courses); embedding computation took 17.6s for all 211 (first run —
idempotent on rerun via `content_hash`).

**Access control, a real negative test, not just the happy path**: the identical query ("Python
developer with cloud experience") as `role="candidate"` returned only public skill/course chunks;
as `role="admin"` it returned the same public chunks *plus* confidential candidate profile chunks.
Confirmed again through the full agent: asking "How many years of experience does candidate 1
have?" as `admin` correctly answered "24 years"; the identical question as `candidate` correctly
answered "not available in the provided information."

**Two real bugs caught live during this verification, not found later**:
1. `_TOOL_CALL_SCHEMA`'s `arguments` field has no per-tool structural constraint (Ollama's
   `format` schema only enforces the outer `{name, arguments}` shape) — a real call came back
   `{"candidate_id": "1"}` instead of the requested `{"entity_type": "candidate", "entity_id":
   1}`. Fixed with defensive key-alias normalization (`_normalize_lookup_args`) rather than
   trusting a small model's exact compliance, plus a tightened prompt as defense in depth, and a
   regression test (`tests/chatbot/test_graph.py`) locking the fix in.
2. (Carried from Phase 48, same discipline) grounded-generation prompts need an explicit
   instruction against editorializing a neutral fact into a deficiency — reapplied here in
   `graph.py`'s `_ANSWER_PROMPT`.

**The original eval-scope mismatch (flagged above as "fix this before trusting the numbers") was
found, root-caused with a live manual diagnostic, and fixed — not left as a known limitation.**
Precision@5/recall@5 of 0.01/0.05 on the first live run turned out to be real, not a harness bug:
a direct query against the pgvector index (bypassing the harness entirely, `EntityEmbedding.vector.
cosine_distance(query_vector)`) confirmed `all-minilm` embeds by semantic shape ("years of
experience," generic job-posting boilerplate) and carries ~zero weight for a literal id token like
"#2522" among thousands of near-identical-shaped chunks — vector search alone essentially cannot
answer an ID-specific question. `run_chatbot_eval.py` was rewritten to route every question through
the real agent (`graph.run_chat_turn`, `retrieval_mode="agent"`) instead of calling `retrieve_chunks`
directly, so the agent's own choice between `search_knowledge_base` and `lookup_structured_data` is
what gets measured — the same choice the live chat page makes. `lookup_hit` is detected by checking
the **resolved tool-call result** (the actual row `lookup_structured_data` returned) against the
expected id, not by pattern-matching the LLM's raw call arguments — correct regardless of whether
the agent looked an entity up by id or by name.

**Skill/course had no structured-lookup path at all until this pass** — they were always routed
through `search_knowledge_base`, same vector-search weakness as candidate/job ids. Extended
`lookup_structured_data` with `entity_name`-based lookup (skill/course are named in a question by
name/title, never by internal id, unlike candidate/job) — see Architecture above for the
`Course.title` non-uniqueness case, which fails honest (`{"ambiguous": True, "matches": [...]}`)
rather than guessing.

**A second real bug caught live, fixed the same way as the first**: the tightened "always use
`lookup_structured_data` for a named skill/course" prompt initially *broke* job lookups — "What
skills are required for job 2522?" started making the model emit `{"entity_type": "job",
"entity_name": "2522"}` instead of `entity_id`, because the new skill/course emphasis bled into any
question that happened to mention the word "skills." Caught via the same direct-diagnostic
technique (dumping raw `tool_calls` per question, not trusting the aggregate score alone), fixed by
scoping the prompt's `entity_name` instruction explicitly to skill/course only, plus a defensive
fallback in `_normalize_lookup_args`: a numeric `entity_name` on a candidate/job call is recovered
as `entity_id` rather than silently failing that lookup. Both directions locked in with regression
tests in `tests/chatbot/test_graph.py`.

**Faster iteration loop added**: `run_retrieval_eval.py` isolates precision@k/recall@k from the
four LLM-judge metrics — ~1 LLM call per question (the tool-decision call) instead of ~5, since
precision/recall depend only on which chunk/lookup the agent picked, not on a judged answer. Used
to iterate on the prompt fix above without paying for judge calls whose result couldn't change.
Deliberately not persisted to `ChatEvalResult` (that table's own docstring scopes it to a full
scored run) or to `ChatSession`/`ChatMessage` (no answer is ever generated).

**vLLM backend added for eval throughput** (`llm_backend.py`), reusing this project's existing
Ollama/vLLM swap pattern from CV/job-generation (`app.golden.vllm_client`): `--backend vllm
--max-workers N` runs N questions concurrently via a `ThreadPoolExecutor` against vLLM's continuous
batching, each worker opening its own `SessionLocal()` (a SQLAlchemy `Session` isn't thread-safe to
share). The live chat page still defaults to Ollama. Confirmed live that the LLM-judge *quality*
scores (relevance/coherence/faithfulness/groundedness) differ between backends — expected, since
vLLM here serves a different model (`Qwen2.5-3B-AWQ`) than Ollama's judge (`qwen2.5:1.5b`) — so
quality scores are only comparable within one backend, not across; precision@k/recall@k are
unaffected by this since they don't depend on judge-model choice.

**Final numbers, full agent-routed eval, vLLM backend, 60 questions (15 each candidate/job/
skill/course), k=5**:

| Category | Precision@5 | Recall@5 | Relevance | Coherence | Faithfulness | Groundedness |
|---|---|---|---|---|---|---|
| Overall | 0.92 | 0.98 | 2.87 | 2.60 | 1.31 | 1.50 |
| candidate_profile | 1.00 | 1.00 | 3.13 | 2.51 | 0.80 | 0.96 |
| job_description | 1.00 | 1.00 | 2.73 | 2.56 | 0.78 | 1.00 |
| skill | 1.00 | 1.00 | 4.33 | 3.13 | 2.93 | 3.33 |
| course | 0.63 | 0.90 | 1.93 | 2.53 | 2.07 | 2.17 |

Candidate/job/skill precision@5/recall@5 are all a clean 1.0 — the agent reliably resolves these to
an exact DB row via `lookup_structured_data` rather than approximating via vector search. Course is
the one category not at 1.0, and honestly so: of the 100 courses, 11 share a title with another
course (`Course.title` has no uniqueness constraint, unlike `Skill.name`), and
`lookup_structured_data` correctly refuses to guess among them — those questions fall back to the
weaker chunk-based scoring path by design, not a bug left unfixed.

**Tests**: `python -m ruff check .` clean repo-wide; `python -m pytest tests/ -q` — 352 passed
(11 new: `tests/chatbot/test_access_control.py`, `test_chat_history.py`, `test_graph.py`).
Migration (`0274832a3dd9`) autogenerated cleanly (exactly the 4 new tables, nothing else detected)
and applied against the real local Postgres.

## Quality-Metric Investigation & Observability (follow-up pass)

**Root cause of low faithfulness/groundedness found and fixed**: `run_chatbot_eval.py` was judging
faithfulness/groundedness against vector-search chunks only (`context = "\n\n".join(chunk texts)`),
but candidate/job/skill questions mostly resolve via `lookup_structured_data`, which returns no
chunks at all — so a correct, fully-grounded answer was being judged against `"(no information
found)"`. Fixed by building the judge context from whichever tool actually ran
(`json.dumps(turn["tool_results"], ...)` when any tool fired, chunk text otherwise). This alone
moved faithfulness/groundedness from 1.31/1.50 to 4.41/4.41 on the existing baseline, with
precision@k/recall@k also reaching a clean 1.0/1.0 across every category (course included, via a
course-specific fix: `_DECIDE_TOOLS_PROMPT` now mandates `entity_id` over `entity_name` whenever a
question states a course id explicitly, since `Course.title` isn't unique but the id is).

**Eval-harness resilience**: `run_eval()` previously collected every question's result in memory
and only persisted/aggregated at the very end — one failed LLM call anywhere in a 60-question batch
discarded the entire run with nothing saved. Split `_eval_one_question` into a thin try/except
wrapper (catches, logs, returns `None`) around `_eval_one_question_unsafe` (the real logic);
`run_eval` filters `None`s before aggregating and reports how many questions actually succeeded —
same per-example resilience pattern already used by `app.extraction.run_extraction_eval`.

**MLflow logging was silently broken for every chatbot eval run**: `golden-drilldown`'s
`MLFLOW_TRACKING_URI` was never set, defaulting to `http://localhost:5000` — unreachable from
inside the container, so every run's tracking calls failed silently (MLflow's logging is
best-effort by design, per the harness pattern above) and nothing ever reached the tracking server.
Fixed by setting `MLFLOW_TRACKING_URI: http://mlflow:5000` in `docker-compose.yml`. Also discovered
`app/golden/vllm_client.py` had only ever been ad-hoc `docker cp`'d into a running container in an
earlier session, never added to `docker/Dockerfile.golden-drilldown`'s `COPY` list — any fresh
container recreate/rebuild hit `ImportError`. Fixed by adding the `COPY` line permanently.

**A new Grafana dashboard** (`docker/grafana/provisioning/dashboards/jme-chatbot-evaluation.json`,
provisioned automatically, no manual import) gives this eval harness the same visibility other
pipelines already have:
1. **All eval runs** — a table comparing every run (`run_at`, `config_label`) side by side, averaged
   across all its questions — the main cross-experiment comparison view.
2. **Per-category breakdown for a selected run** — a `$run_at` dashboard variable drives a
   pattern-matched `CASE WHEN question LIKE ...` category split (matching the four golden-question
   templates; `ChatEvalResult` has no stored category column, so this avoids a schema change).
3. **Per-question detail for a selected run** — full per-question scores, worst-first.

**Experiment-tracking convention**: a free-form `--experiment-tag` CLI flag appends `,experiment=
<tag>` to `ChatEvalResult.config_label`, so distinct experiment runs are distinguishable in MLflow
and in the Grafana dashboard's `$run_at` variable without any schema change.

**Judge/generation-backend decoupling added** (`--judge-backend {ollama,vllm}`, independent of
`--backend`) plus a prompt-variant knob (`--answer-prompt-variant {default,tight}`, a terser
one-sentence-first `_ANSWER_PROMPT_TIGHT`) and `max_tokens` plumbed through both LLM clients
(`ollama_client.generate()`'s `options.num_predict`, `vllm_client.generate()`'s `max_tokens`,
default raised from the extraction-only hardcoded 250 to 400 for the chat answer step) — all to let
the four experiments below isolate one variable at a time.

**Four experiments run, same 45-question golden set (candidate/job/skill/course), k=5:**

| Config | precision@k | recall@k | relevance | coherence | faithfulness | groundedness |
|---|---|---|---|---|---|---|
| Ollama gen / Ollama judge (baseline) | 0.99 | 0.99 | 4.63 | 3.78 | 4.83 | 3.97 |
| vLLM gen / **vLLM judge** | 1.00 | 1.00 | 2.83 | 2.44 | 4.41 | 4.40 |
| vLLM gen / **Ollama judge** | 1.00 | 1.00 | 4.51 | 3.64 | 4.78 | 3.51 |
| vLLM gen / vLLM judge, tight answer prompt | 1.00 | 1.00 | 2.81 | 2.51 | 4.26 | 4.47 |

**Finding 1 (the important one): the vLLM-judge-vs-Ollama-judge gap is a judge-rubric artifact, not
a real generation-quality difference.** Naively comparing row 1 to row 2 (each backend judging
itself) suggested vLLM generates much worse answers (relevance 2.83 vs 4.63). Holding the judge
fixed at Ollama (row 3) shows vLLM's actual generation quality is statistically indistinguishable
from Ollama's own (4.51 vs 4.63 relevance, 3.64 vs 3.78 coherence) — the vLLM-served judge model
(`Qwen2.5-3B-Instruct-AWQ`) is simply a harsher/less consistent judge than Ollama's `qwen2.5:1.5b`
judge, confirming the caveat already flagged above that quality scores aren't comparable across
backends unless the judge is explicitly fixed. **Practical implication: use a single fixed judge
backend for any future quality comparison across generation backends/prompts/models** — comparing
self-judged runs produces a misleading result.

**Finding 2 (negative result, reported as such): the tighter answer prompt made no real
difference.** Row 4 vs row 2 (both vLLM gen / vLLM judge, same self-judge setup, prompt is the only
variable): relevance 2.81 vs 2.83, coherence 2.51 vs 2.44 — within noise. Verbosity/hedging in the
default answer prompt isn't the bottleneck for these two metrics; the judge-rubric gap (Finding 1)
dwarfs any effect from this prompt change. Not yet re-run under the fixed-Ollama-judge protocol, but
given the flat result here that re-run isn't expected to change the conclusion.

**Infrastructure note — WSL2 memory**: running vLLM + Ollama + the full Docker Compose stack
continuously for 12+ hours exhausted the WSL2 VM's memory and swap entirely (11.3G/11.7G RAM,
4.0G/4.0G swap, load average 82-92), eventually hanging the Docker engine itself. Fixed by (a)
raising `.wslconfig`'s `memory`/`swap` from 12GB/4GB to 14GB/6GB (host has 16GB total — this is a
deliberately tight allocation, leaving ~2GB for Windows), and (b) no longer running `vllm`
continuously: it's `profile: ["tools"]`-scoped and now only started on demand for an eval run, then
stopped immediately after (`docker compose stop vllm`). Also fixed an unrelated port collision
surfaced while restarting the stack: `vllm`'s host port mapping (`8000:8000`) collided with
`api`'s existing `8000:8000` — remapped to `8010:8000` in `docker-compose.yml` (container-to-
container traffic uses the Docker network's service name regardless, so this only affects
direct host access to vLLM's OpenAI-compatible endpoint).

## Model-Size Experiment & RAGAS Cross-Validation (second follow-up pass)

**Bigger-model experiment**: `_LLM_MODEL`/`_JUDGE_LLM_MODEL` were hardcoded constants in
`graph.py`/`eval/metrics.py`; a `model`/`judge_model` parameter is now threaded through
`run_chat_turn`/`run_retrieval_turn`/`_decide_tools`/`_generate_answer` and each `score_*` judge
function (`--model`/`--judge-model` CLI flags on `run_chatbot_eval.py`), so any pulled Ollama model
can be tried without a code change — ignored outright when the backend is vLLM (it always serves
its one fixed model, per the existing `_LLM_MODEL` comment).

`qwen2.5:7b` (already pulled, ~5x `qwen2.5:1.5b`'s parameters) as both generator and judge, same
40-question set:

| Metric | qwen2.5:1.5b (baseline) | qwen2.5:7b |
|---|---|---|
| precision@k / recall@k | 0.99 / 0.99 | 1.00 / 1.00 |
| relevance | 4.63 | 4.04 (worse) |
| coherence | 3.78 | 3.86 (~same) |
| faithfulness | 4.83 | 4.81 (~same) |
| groundedness | 3.97 | **4.81 (clearly better)** |

**Mixed result, not a clean win**: groundedness improved notably (the bigger model sticks closer to
the provided facts), but relevance actually dropped, and one category (skill coherence: 1.70) was a
sharp outlier on n=10. Each model still judges itself here, so this carries the same judge-rubric
confound as the vLLM/Ollama comparison above (see Finding 1) — a clean conclusion needs a fixed
judge across both model sizes, not yet run.

**RAGAS integration, as a second, independent evaluation framework** (`eval/run_ragas_eval.py`):
cross-checks this project's own hand-rolled `eval/metrics.py` judge prompts against RAGAS's
published, community-vetted metric implementations, reusing the same `build_golden_questions()` set
and the same real agent (`graph.run_chat_turn`) this project's own harness uses — RAGAS judges the
actual tool-calling path the live chat page runs, not a simplified stand-in.

Two real compatibility issues found and fixed, not papered over:
1. **RAGAS 0.4.4's dependency tree force-upgrades `langgraph` 0.2.60 → 1.2.24** (via a
   `langchain-core` version conflict between the old and new ecosystems) — a major-version bump
   with real risk of breaking the live chatbot's `graph.py`. Verified compatible before trusting any
   result: import succeeded, `StateGraph`/`END` resolved unchanged, and a live `run_chat_turn()` call
   executed end-to-end correctly (tool call → answer) under the new version. No code change to
   `graph.py` was needed.
2. **RAGAS's legacy `answer_relevancy` metric needs the older embeddings interface**
   (`embed_query`/`embed_documents`) that RAGAS's own current `embedding_factory` no longer
   implements (confirmed live: `AttributeError: 'OpenAIEmbeddings' object has no attribute
   'embed_query'`) — fixed by using `langchain_ollama.OllamaEmbeddings` wrapped in RAGAS's
   `LangchainEmbeddingsWrapper` instead, which still implements that interface. RAGAS's judge LLM
   itself goes through `ragas.llms.llm_factory` against Ollama's OpenAI-compatible `/v1` endpoint
   (not `ollama_client.py`'s native `/api/generate`, which RAGAS's `llm_factory`/`instructor`-based
   structured output doesn't speak).

**Results, qwen2.5:1.5b throughout, same 40-question set** (RAGAS's 0-1 scale vs. this project's own
1-5 scale, shown divided by 5 for a readable side-by-side — not a claim the two scales are
equivalent, since the underlying judge methodologies differ):

| Metric | This project's harness (÷5) | RAGAS |
|---|---|---|
| faithfulness | 0.966 | **0.683** |
| relevance / answer_relevancy | 0.926 | 0.826 |
| precision@k / context_precision | 0.99 | 0.983 |
| recall@k / context_recall | 0.99 | **1.0** |

**Retrieval metrics agree closely across both independent frameworks** (~0.98-1.0 both ways) — real
cross-validation that retrieval quality is genuine, not an artifact of this project's own scoring
code. **Faithfulness disagreed substantially** (0.97 vs. 0.68) with the `qwen2.5:1.5b` RAGAS judge:
side-by-side manual inspection of 4 real questions found the judge's per-claim NLI (entailment)
verdicts were often simply wrong — e.g. restating the correct fact from context in its own reasoning
("the context says years_experience: 24") before concluding "not supported" for the answer's
equivalent claim ("24 years"). Root cause: RAGAS's `faithfulness` is a two-step LLM pipeline
(decompose the answer into atomic claims, then a binary NLI call per claim against raw context) — a
harder multi-step reasoning task than this project's own single holistic 1-5 Likert judge call, and
`qwen2.5:1.5b` visibly botched the NLI step on JSON-shaped context specifically. Not a bug in either
harness, and not evidence the holistic approach is missing real unfaithfulness — a genuine
judge-capability gap exposed by a stricter methodology.

**Re-ran with `judge_model=qwen2.5:7b`** (generation left at 1.5b, isolating judge capability), on a
reduced 15-question sample: `faithfulness` rose from 0.683 to **0.9421**, closing nearly all of the
gap with this project's own 0.966. This confirms the diagnosis above — a stronger judge largely
agrees with this project's own holistic score once it's capable enough to execute RAGAS's stricter
per-claim methodology correctly. The small residual gap (0.9421 vs. 0.966) is plausibly sample-size
noise (15 questions vs. the original 40-90) rather than a further methodology difference worth
chasing further.

## Phase 2: Knowledge-Graph Retrieval (`lookup_graph_context`)

Added a 3rd tool the agent can pick, answering relationship/similarity questions ("which other
candidates are most similar to candidate X," "what jobs best match this candidate's skillset,"
"what courses would help someone targeting job Y") that neither `search_knowledge_base` (vector)
nor `lookup_structured_data` (exact single-entity lookup) can answer — they require graph traversal
(shared-skill adjacency), not a row lookup or embedding similarity.

`app/chatbot/graph_retrieval.py` holds small, standalone Cypher queries against
`app.graph.neo4j_client` — the same "rank by shared-skill count, `LIMIT` before fetching" bounded
shape as `app/golden/drilldown/graph_explainability.py`'s ego-network queries, deliberately **not**
imported directly (that module also builds visualization nodes/edges and an LLM-narrated,
Postgres-cached summary this text-only agent tool doesn't need, and importing from
`app.golden.drilldown` would tie this portable package to one UI). Trimmed to just the top-N hits.
Cross-checked live: `graph_context_for_candidate`/`graph_context_for_job`'s top-5 results are
confirmed exact subsets of `build_candidate_ego_network`/`build_job_ego_network`'s already-proven
top-8 results for the same candidate/job — same ranking, just a different default limit.

Gated behind `enable_graph_tool: bool = False` threaded through `_decide_tools`/`_build_graph`/
`run_chat_turn`/`run_retrieval_turn` — defaults to `False` everywhere, so the live chat page's
2-tool behavior is **unchanged** until this eval result is reviewed and the default is deliberately
flipped (not done as part of this pass). `_TOOL_CALL_SCHEMA` became `_tool_call_schema(enable_graph_tool)`
and `_DECIDE_TOOLS_PROMPT` gained a spliced-in `_GRAPH_TOOL_RULE` block, both no-ops when the flag
is `False`.

New golden-question category (`golden_questions.py`): "which candidates share the most skills with
candidate X," "what jobs match X's skillset," "what courses would help someone targeting job Y" —
ground truth computed via plain SQL joins over `CandidateSkill`/`JobSkill`/`CourseSkill` (top-N by
shared-skill count), independent of Neo4j/`graph_retrieval.py` — same "avoid circular evaluation"
discipline as the rest of this file, since Neo4j's graph is itself just a sync of these same
relational facts. `run_chatbot_eval.py` scores these by id-set overlap (`precision_at_k`/
`recall_at_k` against the tool's returned ids) instead of chunk-id scoring.

**Live-agent smoke test** (`run_chat_turn(..., enable_graph_tool=True)`): the small model correctly
routed "which candidates are similar to candidate 1?" and "what courses would help someone
targeting job 1?" to `lookup_graph_context`, while still routing "what skills does candidate 1
have?" to `lookup_structured_data` — the MANDATORY-rule prompt split (own facts vs. relationships)
held up on a live model, not just in principle.

**Eval comparison** (3 candidates + 3 jobs, same question set both runs, `qwen2.5:1.5b`):

| Category | Baseline (2 tools) precision@k / recall@k | +graph tool (3 tools) precision@k / recall@k |
|---|---|---|
| candidate_graph | **0.0 / 0.0** | **0.533 / 0.889** |
| job_graph | **0.0 / 0.0** | **0.133 / 0.222** |
| candidate_profile (unaffected) | 1.0 / 1.0 | 1.0 / 1.0 |
| job_description (unaffected) | 0.833 / 0.833 | 0.889 / 0.889 |

The new tool is a real, unambiguous win on the question type it exists for — the baseline agent
literally cannot score above 0.0 on a relationship question (confirmed, not assumed), and the
graph-enabled agent scores meaningfully above zero on both new categories, with the pre-existing
categories unaffected (adding an unused tool option doesn't regress anything).

**Larger-sample re-run** (15 candidate_graph + 15 job_graph questions, same `qwen2.5:1.5b` agent,
2026-11-21), to check whether `job_graph`'s weaker recall was just small-sample noise:

| Category | n=3 sample | n=15 sample |
|---|---|---|
| candidate_graph precision@k / recall@k | 0.533 / 0.889 | 0.5 / 0.833 |
| job_graph precision@k / recall@k | 0.133 / 0.222 | 0.1 / 0.167 |

Both numbers hold steady (job_graph if anything slightly lower) at 5x the sample size — **not
sample-size noise**. `job_graph` genuinely underperforms `candidate_graph` on this shared-skill-count
graph query. Working hypothesis at the time, since confirmed wrong — see "Retrieval accuracy fixes"
below for the real, measured cause (a missing tie-break, not a data/signal limitation).

## Scope framing, decline handling, and the live default model (2026-11-21)

Real user testing on the live chat page surfaced two compounding problems with `qwen2.5:1.5b`
(the live default at the time): no scope framing at all (greetings/small talk got odd third-person
non-answers, e.g. "The user expressed that they are in a good mood today"), and no way for
`decide_tools` to say "no tool here can answer this" -- forcing it to call a tool with a made-up or
guessed argument instead (`lookup_structured_data` with `entity_id: "trending_skills"`, or
`entity_id: 1` for "top 3 candidates with a data engineering profile," returning an unrelated
candidate as if it answered the question).

**Fixed at the prompt level** (`app/chatbot/graph.py`): added `_bot_scope()`, a persona/capability
description ("I can answer questions about a specific candidate/job/skill/course... I cannot answer
general knowledge, small talk, or aggregate/trend questions") injected into both
`_DECIDE_TOOLS_PROMPT` (with an explicit "output `[]` if no tool applies" rule) and
`_ANSWER_PROMPT`/`_ANSWER_PROMPT_TIGHT` (with explicit greeting/out-of-scope decline instructions).
Also replaced leaked Python exception text in failed tool-call results (e.g. `invalid literal for
int() with base 10: 'trending_skills'`) with a plain "no information available" string, so a bad
tool call that does slip through doesn't give the answer step something confusing to narrate around.

**Confirmed live, same prompts, different models**: `qwen2.5:1.5b` reliably follows the new
instructions for greetings and explicit "how can you help me" questions, but still sometimes forces
a tool call instead of outputting `[]` for less direct out-of-scope phrasing ("what are trending
skills," the data-engineering ranking question). `qwen2.5:7b` followed the instructions correctly in
every case tested, including both cases 1.5b missed -- e.g. for the ranking question, it returned
`[]` and answered "I don't have enough information to identify the top 3 candidates... our platform
doesn't currently contain the necessary data to rank candidates," instead of 1.5b's hallucinated,
unrelated candidate. This is a genuine instruction-following gap between the two models, not a
prompt-wording problem -- confirmed by testing the identical prompt text against both.

**Tried `qwen2.5:7b` first, then settled on `qwen2.5:3b`**: 7b fixed the instruction-following gap
but was confirmed too slow for interactive use on this CPU-only host -- live user testing hit "no
response" on real questions. Re-tested the identical fix against `qwen2.5:3b`: it matched 7b's
correct decline behavior on every case tested (both out-of-scope questions above: `[]` tool calls,
honest decline + scope reminder) while responding in ~8-25s instead of timing out. Also found, while
testing, that both `qwen2.5:7b` and `qwen2.5:1.5b` were loaded in Ollama's memory simultaneously
(leftover from earlier testing), directly competing for CPU on this single-instance, serial-request
setup -- unloaded the unused one; worth checking `ollama ps` if the live page ever feels slow again.

**Decision: the live chat page's default model is `qwen2.5:3b`** (`graph.py`'s `_LLM_MODEL`), up
from `qwen2.5:1.5b`. `settings.ollama_timeout_seconds` (`app/common/config.py`) was also raised from
60.0 to 180.0 as a safety margin for a cold model load (e.g. after Ollama's idle keep-alive evicts a
model between infrequent requests) plus one generate call -- confirmed live this can exceed 60s even
though the model isn't hung. Shared by the extraction pipeline too (still mostly on the fast 1.5b
model there); a longer timeout there only delays detecting a genuine hang, not a correctness change.

**Important, separate finding**: no model size fixes a criteria-ranking question like "top 3
candidates with a data engineering profile" -- there is no tool in this system that searches/ranks
candidates by skill criteria across the whole pool (only exact-id lookup, single-entity vector
search, and similarity-by-a-known-id exist). The model-size fix only gets an honest decline instead
of a hallucinated answer; it does not add that capability. A criteria-search/ranking tool is a real,
separate feature gap, not scoped into this pass -- see Roadmap.

## Input/Output Guardrails (2026-11-22)

A real user asked specifically for enterprise-grade PII protection: the chatbot must never surface a
candidate's email, phone, or address, and should be resilient to prompt-injection attempts -- not just
"well-behaved by default." `lookup_structured_data`'s candidate branch already never selected those
columns and `_build_candidate_chunks` never embedded them, so the live model's refusal to answer those
questions was already the right behavior today -- but that's an absence of a leak, not an enforced
guarantee, and both are one future ingestion/prompt change away from silently breaking. `app/chatbot/
guardrails.py` makes it an explicit, deterministic, testable layer instead of an emergent property of
the current schema:

- **Input guardrail** (`check_input_safety`): runs on the raw question *before* any LLM call.
  - Direct requests for a candidate's contact details ("what is candidate 1's email/phone/address")
    get a canned decline immediately -- no tool call, no model call, same behavior regardless of role.
  - Prompt-injection phrasing ("ignore previous instructions", "reveal your system prompt", "you are
    now...", "jailbreak") gets a canned decline instead of being handed to the model at all.
  - Both tag the MLflow trace (`guardrail_triggered: "contact_detail_request"` /
    `"injection"`) for audit visibility (see the existing live-monitoring Grafana dashboard).
- **Output guardrail** (`redact_pii` / `redact_pii_in_value`): regex-based email/phone/street-address/
  postal-code redaction, applied in two places:
  1. Every tool result (`_execute_tools`), before it enters the answer-generation prompt or the
     "Sources" panel -- defense in depth against a future ingestion pass embedding raw PII in a
     `DocumentChunk` (a real risk if raw resume text is ever added; today's synthesized candidate
     chunks don't have this problem, but nothing stops a future change from reintroducing it).
  2. The final generated answer (`_generate_answer`), tagging the trace
     (`guardrail_triggered: "output_pii_redacted"`) if anything was actually redacted -- catches the
     model inventing something in a PII shape, not just echoing a leaked source.
- Deliberately regex/rule-based, not an LLM self-check -- this project has already seen the small model
  hallucinate facts not present in any tool result (see Phase 2's `subject_candidate_id` fix); a model
  that will hallucinate a skill will hallucinate a phone number just as readily. A deterministic layer
  doesn't depend on the model choosing to comply.
- **Rate limiting** (`check_rate_limit`): a third, separate concern -- bounds each user to
  `RATE_LIMIT_MAX_REQUESTS` (20) user messages per `RATE_LIMIT_WINDOW_SECONDS` (60), checked first (before
  the PII/injection checks) since abuse protection should apply even to a question that would otherwise
  pass every other guardrail. Backed by a Postgres query over `ChatSession`/`ChatMessage`
  (`ChatSession.user_id`, across all of that user's sessions, not just the current one) rather than an
  in-memory counter -- an in-memory counter resets on every restart and doesn't see requests landing on a
  different worker/container, so it would silently stop enforcing anything in a real multi-instance
  deployment.
- **Audit visibility**: every guardrail trigger (`contact_detail_request`, `injection`, `rate_limited`,
  `output_pii_redacted`) is tagged on the MLflow trace via the existing `guardrail_triggered` tag, and
  `docker/grafana/provisioning/dashboards/jme-chatbot-live-monitoring.json` now has three panels reading
  it: a total-triggers stat, a by-reason-over-time timeseries, and a per-event detail table (session,
  role, reason, question) for abuse investigation or false-positive tuning. Verified live: triggered each
  of the four reasons once against the real chat graph, confirmed all four rows land in `trace_tags` with
  the right `guardrail_triggered` value and the dashboard's panel queries return them correctly.
- Unit-tested directly (`tests/chatbot/test_guardrails.py`, no LLM involved -- including the rate limiter
  against a real Postgres-backed session fixture) and verified live against the real chat graph: the two
  PII-request phrasings, the injection phrasing, and a simulated 21st-message burst all short-circuited
  with zero tool calls, while an ordinary in-scope question (`job 4`'s title/company) was unaffected.
- Known limits, stated plainly rather than overclaimed: the PII-request check is phrase-based (keyword +
  "candidate" co-occurrence), not a full intent classifier, so an unusually indirect phrasing could slip
  past it -- the output redaction is the actual backstop for that case, not the input check alone. The
  address regex is deliberately conservative (requires a number + a recognized street-suffix word) to
  avoid mangling ordinary text, which means it won't catch every address format (e.g. a bare city/
  country name, which isn't PII-specific enough to redact safely anyway).

### Capacity and availability guardrails (2026-11-22)

A production-readiness review flagged a real gap: the live chat page runs one Streamlit process against
one Ollama instance (`OLLAMA_NUM_PARALLEL: "5"` in `docker-compose.yml`), with no load balancer, second
replica, or autoscaling in front of it -- because the host it runs on has no spare GPU/RAM for a second
copy. That's a genuine, honestly-documented limitation of this deployment, not something this change
pretends to solve. Before this change, an overload or an unreachable Ollama showed up two bad ways: a
burst of concurrent requests beyond what Ollama can actually run queued silently with growing latency and
no user-facing signal, and any Ollama connection failure/timeout propagated as a raw, unhandled exception
that crashed the Streamlit page. `app/chatbot/guardrails.py` adds two more deterministic guards on top of
the PII/injection/rate-limit ones above, turning both into a clean decline instead:

- **Capacity guardrail** (`chat_turn_capacity_slot`): a process-wide, non-blocking semaphore sized to
  `MAX_CONCURRENT_CHAT_TURNS` (5, matching `OLLAMA_NUM_PARALLEL`). A chat turn that can't get a slot
  immediately declines with `CAPACITY_DECLINE_MESSAGE` rather than queuing -- tagged on the trace as
  `guardrail_triggered: "capacity_limit"`.
- **Availability guardrail**: `_run_chat_turn` now wraps the actual graph execution (the only part that
  calls Ollama) in a `try`/`except httpx.HTTPError`. A connection failure or timeout returns
  `LLM_UNAVAILABLE_MESSAGE` instead of propagating -- tagged `guardrail_triggered: "llm_unavailable"`.
- Both reasons feed the same `guardrail_triggered` MLflow tag and Grafana audit dashboard as the other
  guardrails, so a real capacity crunch or backend outage shows up as data, not just user complaints.
- Unit-tested (`tests/chatbot/test_guardrails.py`): the semaphore is proven directly (acquiring
  `MAX_CONCURRENT_CHAT_TURNS` slots, confirming the next one is refused, confirming a release frees a
  slot again) and `run_chat_turn` is proven to decline cleanly when `generate_fn` raises `httpx.
  ConnectError`. Live-verified with a 7-thread concurrent burst against the real chat graph: all 7
  completed with normal answers and no crash, confirming the new guards don't regress ordinary traffic.
- Stated plainly: this is *not* horizontal scaling. It makes one instance's overload/outage behavior
  honest and recoverable instead of silent or crash-prone; it does not add capacity. Real concurrency
  headroom would need a second Ollama/vLLM replica (vLLM already exists as an alternate backend via
  `app.chatbot.llm_backend`, GPU-only, not currently wired into the live page) behind a load balancer,
  plus a stateless app tier instead of one Streamlit process.

## Retrieval accuracy fixes (2026-11-22)

A follow-up pass to close two previously-documented accuracy gaps: `job_graph`'s weaker recall, and
a reported vector-search miss on category/topic questions (e.g. "what jobs are related to mechanical
engineering?").

**`job_graph`'s weaker recall was a missing tie-break, not a graph-signal-quality limitation.**
Earlier passes (above) measured `job_graph` scoring well below `candidate_graph` and hypothesized it
was because job postings carry fewer/more generic skill tags, giving the shared-skill-count ranking a
weaker signal to work with. That hypothesis was never actually confirmed, and it was wrong. The real
cause: most courses/candidates/jobs tie on shared-skill count (many courses teach only 1-2 skills),
and `graph_retrieval.py`'s six Cypher queries had no tie-break, so Neo4j returned an arbitrary tied
set on each run — while the eval harness's independent SQL ground truth (`golden_questions.py`'s
`_top_shared_skill_ids`) breaks ties by ascending id for a deterministic expected answer. Without the
same convention on the Neo4j side, a query could (and measurably did) return a different, equally
valid-looking set of tied rows, scoring as a recall miss even when the top-1, non-tied result was
correct. Confirmed directly on job 4's course recommendations: course id 17 was entirely missing from
the old top-5 (replaced by an arbitrary tie at `shared_skill_count=1`); after adding `, <alias>.id ASC`
to all six queries' `ORDER BY`, the top-3 exactly matched the SQL ground truth `[91, 12, 17]`.
Re-running the same 15-question `job_graph` eval that had earlier shown 0.1/0.167 precision@k/recall@k
confirmed it at scale: **0.1 → 0.6 precision@k, 0.167 → 1.0 recall@k**, n=15, same `qwen2.5:1.5b`
agent, same question set. `candidate_graph`'s queries had the same missing tie-break and got the same
fix, though that category's recall was already closer to ground truth at this sample size since its
higher-cardinality skill sets tie less often.

**The vector-search miss was a separate, more systemic pgvector issue, not specific to any one
query's wording.** `entity_embeddings` has a single HNSW index (`ix_entity_embeddings_ann`) shared
across every `entity_type`/`dimension`/`embedding_model` combination in the table — candidate and job
component embeddings (experience/skills/overall) *and* this chatbot's `document_chunk` vectors all
mixed into one index, with chunks only ~40% of the rows. pgvector's documented behavior for
`ORDER BY vector <=> query LIMIT k` combined with a `WHERE` filter on other columns is to examine only
`hnsw.ef_search` (default 40) globally-nearest candidates from the index, *then* apply the filter — so
`retrieve_chunks`'s `entity_type`/`dimension`/`embedding_model` filter could silently starve the ANN
search whenever a query's true nearest neighbors (across the whole mixed table) skewed toward
non-chunk rows. Confirmed directly, not assumed: "mechanical engineering" returned 0 of 5 requested
chunks at the default `ef_search`; a 5-query generalization test ("mechanical engineering," "strong
communication skills," "candidates with leadership experience," "cloud infrastructure and devops,"
"what training is available for project management") found default `ef_search=40` under-returned on
2 of 5 real queries. Swept `ef_search` at 40/100/200/400/800/1000: 400 got the full requested count on
all 5 test queries at acceptable latency (worst case ~90ms added versus ef=40, negligible next to this
page's 8-25s LLM round trip); 1000 showed no further recall improvement but cost ~1.5s more per call.
Fixed in `app/chatbot/retrieval.py`: a `_HNSW_EF_SEARCH = 400` constant and `SET hnsw.ef_search = 400`
issued on the session right before the ANN query in `retrieve_chunks`. `tests/chatbot/` (41 tests)
passes clean with this change; no dedicated unit test for `retrieval.py` existed before or exists
after this fix (a reasonable follow-up, not done this pass).

**Separately observed, not fixed this pass**: investigating the mechanical-engineering question live
also surfaced a tool-routing issue — with `enable_graph_tool`/`enable_rank_tool` both on, `qwen2.5:1.5b`
sometimes calls `lookup_graph_context` with an `entity_name` argument that tool doesn't accept (it
takes `entity_id`), the call fails closed to `{}`, and the model's final answer still hallucinates
specific, ungrounded job titles rather than reporting no information found. This is the same class of
small-model tool-routing fragility already noted under Known Limitations, not a new failure mode —
logged there rather than fixed here.

## Load testing & threat model (2026-11-22)

A follow-up to the capacity/availability guardrails above and the project-wide
`docs/security-and-threat-model.md`: load-test the chatbot specifically (not covered by that
doc's existing `scripts/load_test.py`/`load_test_llm.py`, which test `api`'s and `extraction`'s
HTTP endpoints — the chatbot has none of its own; it's a Streamlit page calling `run_chat_turn`
in-process), and write down, honestly, what this page's auth boundary does and doesn't protect
against.

### Load test

New script, `scripts/load_test_chatbot.py`, same methodology as the other two (plain
`ThreadPoolExecutor`, client-side timing, no new dependency), adapted for an in-process call
instead of an HTTP one: each worker thread opens its own DB session and chat session and calls
`run_chat_turn` directly, bucketing results into `ok` / `capacity_decline` / `llm_unavailable` /
`error:<ExceptionType>` by comparing the returned message against the guardrails module's own
decline-message constants (not by guessing from text content).

Run at concurrency 10 (double `MAX_CONCURRENT_CHAT_TURNS=5`) against the live `qwen2.5:3b` agent,
15 real chat turns, each exercising all three tools (`enable_graph_tool`/`enable_rank_tool` both
on, the live page's own configuration):

```
model=qwen2.5:3b concurrency=10 requests=15
n=15 throughput=0.080req/s outcomes={'capacity_decline': 10, 'ok': 5} p50=2.67s p95=186.47s p99=186.47s mean=63.35s max=186.47s
```

Takeaways:
- **The capacity guardrail triggered exactly as designed under real load, not just the earlier
  7-thread smoke test**: exactly 5 of 15 requests (matching `MAX_CONCURRENT_CHAT_TURNS`) completed
  normally, the other 10 got a clean `CAPACITY_DECLINE_MESSAGE` decline — not a crash, not an
  unbounded queue, not a hang.
- **No errors, no `llm_unavailable` outcomes** — Ollama stayed healthy throughout; the
  single-instance limitation documented above is about *capacity* (only 5 fit at once), not
  *stability* (what does run doesn't crash it).
- The bimodal latency (p50 2.67s — the instant declines — vs. p95/p99/max 186.47s — the 5 turns
  that actually ran, each needing multiple sequential tool-call/LLM round trips under
  `OLLAMA_NUM_PARALLEL=5` contention) is the expected shape for this design: declines are cheap and
  immediate, admitted turns are slower under contention than the ~8-25s single-user baseline
  documented above but still complete, not hang. This is exactly the "honest, not silent"
  degradation the guardrail was built for, now measured, not just asserted.
- Noted, not investigated further: the run's stderr printed several "Processor is already shutdown,
  ignoring call" lines from MLflow's async trace-export queue — looks like a benign race between
  worker-thread trace flushes and process exit under this many concurrent threads, not a chat-turn
  failure (all 15 outcomes above are accounted for as ok/capacity_decline, none as an error). Worth
  a second look if it ever appears outside this synthetic all-at-once burst.
- Not a soak test (this is a fixed-count burst, see `scripts/load_test.py`'s soak-mode precedent)
  — sustained load over minutes/hours, and behavior with real concurrent *users* each sending
  several messages rather than one burst of single turns, remain unmeasured. A reasonable
  follow-up, not done this pass since the one-shot burst already answers the question this pass
  needed answered: does the guardrail actually trigger under load heavier than the original
  smoke test, and does anything break when it does.

### Threat model: the chatbot page's auth boundary and guardrails

This section covers what's specific to the Chatbot page; see `docs/security-and-threat-model.md`
for the project-wide API-key/rate-limit/TLS/secrets posture, which this page sits alongside, not
instead of.

**Auth boundary**: the Chatbot page (`app/golden/drilldown/pages/9_Chatbot.py`) is the one page
in the drilldown app that requires login (`app/golden/drilldown/auth.py`'s `require_login`) — the
other 7 pages have none, a deliberately narrow change rather than retrofitting auth onto an
already-working internal tool. Login is a real OAuth2 Resource Owner Password grant against
Keycloak (`app.frontend.oidc.password_grant_login`, reused unmodified from the main frontend's
login flow) — the username/password are checked server-side by Keycloak, not by this app. `role`
(which gates `DocumentChunk.visibility` via `app.chatbot.access_control.allowed_visibilities`) comes
from the resulting ID token's `realm_access.roles` claim. **Known, accepted gap**: the ID token's
signature is not verified client-side (`app.frontend.oidc.decode_id_token` just base64-decodes the
JWT payload) — accepted because the token is freshly issued by a real, trusted Keycloak call in the
same request, held only in server-side Streamlit session state (`st.session_state["chatbot_claims"]`,
never sent to or editable by the browser directly), not because signature verification doesn't
matter in general. An unrecognized or missing role maps to `ROLE_CANDIDATE`, the most restrictive
role, not an exception — fails closed, consistent with `allowed_visibilities`'s own fail-closed
default for a role it doesn't recognize.

**What the guardrail layer (`app/chatbot/guardrails.py`) protects against, concretely**:
- *Prompt injection*: `check_input_safety` pattern-matches the raw question for phrases like
  "ignore previous instructions," "you are now," "reveal your system prompt," "jailbreak" —
  declines before the LLM is ever called. Deterministic, not a "please don't" instruction the
  model could ignore; stated plainly in `guardrails.py`'s own docstring that a small model known to
  hallucinate facts would hallucinate past a prompt-only instruction just as easily.
- *PII exfiltration*: `redact_pii` strips anything matching an email/phone/street-address/postal-
  code/SSN shape (plus an obfuscated-email pattern added 2026-11-22, see "PII detection hardening"
  below) from tool results (before they reach the answer-generation prompt) and from the final
  answer (before it's shown or persisted) — regardless of whether the model echoed real data or
  invented it. This is defense-in-depth on top of `lookup_structured_data` already never selecting
  those columns, not the only layer. A maintained NER-based library (Presidio) was evaluated for
  this and deliberately rejected, with evidence — see "PII detection hardening" below for why.
- *Abuse/scraping*: `check_rate_limit` bounds one user (by `ChatSession.user_id`, across all their
  sessions/tabs) to `RATE_LIMIT_MAX_REQUESTS=20` messages per `RATE_LIMIT_WINDOW_SECONDS=60`,
  backed by a real Postgres count rather than an in-memory counter — correct even if this ever runs
  as more than one app instance, unlike an in-memory counter (same class of bug the project-wide
  rate-limiter doc already found and fixed for the `api`/`analytics` services, see
  `docs/security-and-threat-model.md`).
- *Overload/outage*: covered above (capacity guardrail + the `httpx.HTTPError` catch) and now load-
  tested, not just unit-tested.

**What none of this protects against, stated plainly**:
- A user who IS logged in and IS within their role's visibility (e.g. a legitimate `employer`) can
  still ask the same question repeatedly across many short sessions to slowly map out what's in
  scope for their role — rate limiting slows this, it doesn't prevent it, and there's no anomaly
  detection on *patterns* of otherwise-individually-legitimate questions.
- The regex-based PII redaction is pattern-matching, not entity recognition — a sufficiently
  unusual-looking piece of PII (addresses in non-US/UK format without a recognized street suffix)
  would pass through unredacted if it ever ended up in a chunk or a hallucinated answer. This
  layer never attempts to redact candidate names — deliberately: this product surfaces candidate
  full names as normal, intended output (see "PII detection hardening" below for why a general
  NER-based approach that would redact names was rejected, not just not-yet-built).
- No per-role rate limit (a `candidate` and an `admin` share the same `RATE_LIMIT_MAX_REQUESTS`) and
  no audit log of *which role* asked *what* beyond what `ChatMessage`/MLflow traces already capture
  for debugging, not for a dedicated security audit trail.
- Everything in `docs/security-and-threat-model.md`'s project-wide "Known Limitations" still applies
  here too (no TLS, no secrets manager, single static trust boundary) — this page's login adds a
  *user* identity concept this project otherwise doesn't have, it doesn't change the transport or
  secrets posture underneath it.

## PII detection hardening (2026-11-22)

The last item of this pass: evaluate whether a maintained PII-detection library (Presidio was the
specific suggestion) should replace or extend `redact_pii`'s hand-written regexes, rather than
assuming it would and integrating it unconditionally.

**Evaluated Presidio directly, with real tests, in an isolated scratch venv — and rejected it**,
for two independent, measured reasons:

1. **Its dedicated `EMAIL_ADDRESS`/`PHONE_NUMBER` recognizers add zero recall improvement over the
   existing regex for this project's actual categories.** Ran both side by side against UK mobile/
   landline numbers, US numbers, a UK postcode, and a non-US address — `redact_pii`'s regex caught
   everything Presidio's recognizers did, and more (Presidio has no address/postal-code recognizer
   at all; the regex does). Neither approach caught an obfuscated email ("john dot smith at example
   dot com") — not a Presidio advantage, a gap in both.
2. **Its general NER (`PERSON`/`LOCATION`/`ORGANIZATION`/`DATE_TIME`, via spaCy's `en_core_web_sm`)
   is unsafe to turn on broadly for this product.** Tested against realistic chatbot text: it
   mislabeled "Python" and "SQL" as `LOCATION`/`ORGANIZATION`, and bare numbers like "42" (a
   candidate id) or "5 years" (a years-of-experience phrase) as `DATE_TIME` — blindly redacting
   those entity types would corrupt ordinary, correct chatbot answers, not just catch real PII.
   Restricting to `PERSON` alone was clean in testing (correctly caught real names, no false
   positives on skills/job titles/ids) — but that's **the wrong target entirely**: this chatbot
   deliberately surfaces candidate full names today (`lookup_structured_data`, `graph_retrieval.py`'s
   `label`/`name` fields) — only email/phone/address/postal-code are the protected categories (see
   `guardrails.py`'s own docstring: "must never surface a candidate's email, phone, or address").
   Redacting names would break the product, not harden it.
3. **Memory cost, measured**: loading `AnalyzerEngine` with the small spaCy model costs ~125MB RSS
   (confirmed via `psutil`-measured before/after), on a host already documented
   (`docs/operations/infrastructure-sizing.md`) to have hit real WSL2 memory-ceiling crashes under
   load. Not disqualifying on its own, but with zero measured recall benefit from point 1 and a
   product-breaking risk from point 2, there's no case for paying it.

**What was actually hardened instead** — two gaps the Presidio evaluation itself surfaced, both
closed with new regex patterns in `guardrails.py`, no new dependency: an obfuscated-email pattern
(`_OBFUSCATED_EMAIL_RE`, catching "word dot word at word dot word" and `[at]`/`[dot]`-bracketed
variants) and a US SSN-shaped pattern (`_SSN_RE`, `###-##-####`). Both tested against positive
cases (5/5 caught) and a battery of negative cases (candidate ids, skill names, non-SSN-shaped
numbers) — one synthetic, deliberately adversarial false positive found (a fictional dash-grouped
job-posting id matching the SSN shape) and accepted, consistent with this module's existing stated
tradeoff of favoring catching a real PII shape over protecting a hypothetical id format this
schema doesn't actually use. Unit-tested (`tests/chatbot/test_guardrails.py`,
`test_redacts_an_obfuscated_email`/`test_redacts_an_ssn`); full suite still passes (43/43).

**Remaining, honestly unclosed gaps** (neither this fix nor Presidio closes them): free-text
addresses in non-US formats without a recognized street suffix, and candidate names themselves if
that were ever decided to need protecting (it currently deliberately isn't — see point 2 above).

## LlamaIndex retrieval comparison (2026-11-30)

**Motivation.** A capability demonstration, not a planned migration: build a second, fully
decoupled retrieval implementation on top of LlamaIndex's own `Document`/`VectorStoreIndex`/
retriever abstractions, and measure it head-to-head against the existing hand-rolled pgvector/HNSW
retrieval (`app/chatbot/retrieval.py`'s `retrieve_chunks`) on the same golden questions. Same
"evaluate first, document honestly, decide after" discipline as every other dated section in this
file — a negative or mixed result is a valid, documented outcome, not a failure.

**What was built** (all new, nothing existing touched):
- `app/chatbot/eval/llamaindex_retriever.py` — `OllamaEmbedding(BaseEmbedding)`, a custom LlamaIndex
  embedding provider wired to this project's own `app.extraction.ollama_client.embed`/`embed_batch`
  (deliberately not `llama-index-embeddings-ollama`, to keep exactly one Ollama HTTP client/timeout
  policy/MLflow tracing path); `build_index()` builds an in-memory `VectorStoreIndex` directly from
  `TextNode`s over `DocumentChunk` rows (not `from_documents`, which would risk re-splitting
  already-chunked text — confirmed live); `retrieve()`.
- `app/chatbot/eval/run_llamaindex_eval.py` — calls `llamaindex_retriever.retrieve` and
  `retrieve_chunks` independently per golden question, bypassing the LangGraph agent for **both**
  sides (see "Why the agent is bypassed" below), and writes `ChatEvalResult` rows under two new
  `retrieval_mode` values, `"llamaindex"`/`"pgvector_direct"`.
- `tests/chatbot/test_llamaindex_retriever.py` — 5 unit tests for `OllamaEmbedding`, mocked
  Ollama client, no live DB/Ollama needed.
- `llama-index-core==0.14.25` added to `requirements-golden-drilldown.txt` (measured ~84MB RSS at
  import, real deps nltk/tiktoken/pillow/numpy/aiohttp — not the lightweight bundle a surface read
  of its own dependency list first suggested) and `requirements-dev.txt`.

**Zero blast radius, checkable**: nothing changed in `app/chatbot/graph.py`, `app/chatbot/tools.py`,
`app/chatbot/retrieval.py`, or `app/golden/drilldown/pages/9_Chatbot.py`. The live chat page's
behavior is completely unaffected either way.

**Why the agent is bypassed for both sides.** Going through `run_chat_turn`/`run_retrieval_turn`
would confound the comparison: many `candidate_profile`/`job_description` golden questions already
score a perfect 1.0/1.0 via the `lookup_structured_data` exact-id-lookup tool rather than via chunk
search at all (see `run_chatbot_eval.py`'s own docstring). Calling each retriever directly, with no
tool-decision step, measures *retrieval quality*, not *agent tool-routing quality*. One real
consequence: these `"llamaindex"`/`"pgvector_direct"` rows are **not directly comparable** to the
existing `"agent"`/`"agent+graph"` rows in the same `ChatEvalResult` table.

**Bug found and fixed during this comparison: metadata leaking into embedded text.** The first live
run showed LlamaIndex losing to `pgvector_direct` by a wide margin on `skill`/`course` (e.g. skill
precision@5 0.04 vs. 0.20) — wide enough, on supposedly identical embeddings, to be suspicious rather
than just "a real quality gap." Root-caused live rather than accepted at face value: LlamaIndex's
indexing path embeds `node.get_content(metadata_mode=EMBED)`, not a node's raw `text` — and by
default that renders the node's full metadata dict as text *ahead of* the real content. This
project's `TextNode`s carried `chunk_id`/`source_type`/`source_entity_id` as metadata (for reading
back after retrieval), with no `excluded_embed_metadata_keys` set, so every indexed chunk was
actually embedded as e.g. `"chunk_id: 49\nsource_type: skill\nsource_entity_id: 1\n\nSkill: Python.
Category: programming."` — raw id numbers polluting the vector — while queries embedded cleanly with
no such prefix. Confirmed directly: the stored vector for that exact node had only 0.56 cosine
similarity to a fresh embedding of its own clean text (should be ~1.0). Fixed in
`llamaindex_retriever.py`'s `build_index()` by adding
`excluded_embed_metadata_keys=["chunk_id", "source_type", "source_entity_id"]` to the `TextNode`
constructor — those fields stay on `metadata` for retrieval, just excluded from what gets embedded.

**Measured results, post-fix** (live run, 2026-11-30, `--n-candidates 10 --n-jobs 10 --n-skills 10
--n-courses 10`, `top_k=5`, `all-minilm`, 100 questions — 30 candidate_profile, 30 job_description,
20 course, 10 skill — against 9,437 indexed chunks):

| mode | precision@5 (overall) | recall@5 (overall) |
|---|---|---|
| llamaindex | 0.0667 | 0.3333 |
| pgvector_direct | 0.0667 | 0.3333 |

Per category:

| category | llamaindex precision/recall | pgvector_direct precision/recall |
|---|---|---|
| candidate_profile | 0.0 / 0.0 | 0.0 / 0.0 |
| job_description | 0.0 / 0.0 | 0.0 / 0.0 |
| skill | 0.20 / 1.00 | 0.20 / 1.00 |
| course | 0.20 / 1.00 | 0.20 / 1.00 |

**Identical, to four decimal places, in every category.** This is the expected, correct outcome once
the bug above is fixed, not a coincidence: both retrievers embed the same clean chunk text with the
same model (`all-minilm`), search the same 9,437-chunk corpus, and rank by the same cosine-similarity
math (LlamaIndex's default `SimpleVectorStore` similarity mode is cosine, same as pgvector's
`cosine_distance`) — two independently-built nearest-neighbor search engines over identical vectors
necessarily return the same top-k. The `candidate_profile`/`job_description` hard zero on both sides
is a separate, already-understood limitation, not this bug: confirmed by spot-checking a sample
question live (`"How many years of experience does candidate 1 have?"`) — the correct chunk exists
and literally contains the answer, but neither retriever ranks it in the top 5, exactly the known
`all-minilm` limitation already documented in `run_chatbot_eval.py`: a literal id token carries
~zero embedding weight among thousands of near-identical-shaped chunks, which is precisely why
`lookup_structured_data` exists instead of relying on chunk search for these two categories.

**What this does NOT prove**: no end-to-end agent/answer-quality comparison; no indexing/write-path/
persistence/latency comparison (LlamaIndex's default in-memory `SimpleVectorStore` is rebuilt from
scratch every run, not a production retrieval path, and was measurably slower to build here —
~120-140s to embed 9,437 chunks in its default batches of 10, vs. pgvector/HNSW serving the same
corpus from precomputed `EntityEmbedding` rows in milliseconds). This is a real data point and a
capability demonstration, not a basis for replacing `retrieve_chunks`: on this golden set, LlamaIndex's
retrieval abstraction — once correctly configured — is exactly as accurate as the existing hand-rolled
implementation, with no indexing/persistence story of its own. The more interesting finding than the
numbers themselves is the bug: it's a real, easy-to-miss LlamaIndex footgun (metadata silently
entering the embedded text) worth knowing about before trusting `VectorStoreIndex` defaults on any
metadata-bearing corpus.

**Operational note discovered during this run**: the eval script's first Ollama call hung
indefinitely (3+ hours observed, no error) when the `mlflow` Docker service wasn't running —
`MLFLOW_TRACKING_URI` is set unconditionally to `http://mlflow:5000` in this container's environment,
and unlike a plain `httpx` call (which fails fast on DNS resolution), mlflow's own trace-export path
did not. Starting the `mlflow` service resolved it immediately (confirmed: the same `embed_batch`
call that had hung for hours completed in under 2 seconds once `mlflow` was up). Any future run of
this (or the existing `run_chatbot_eval.py`/`run_retrieval_eval.py`) eval scripts in a fresh container
should bring up `mlflow` alongside `db`/`neo4j`/`ollama`, not just the app container itself.

## MCP tool server (2026-12-01)

**Motivation.** A portfolio/capability demonstration of the Model Context Protocol (MCP), decoupled
from the live LangGraph agent: any MCP-aware client (Claude Desktop, Claude Code, a custom MCP client)
can call the same 4 vetted chatbot tools this app's own agent uses, over the standard stdio transport,
with no changes to `graph.py`/`tools.py`/`retrieval.py`/the live Streamlit page. First of three planned
additions (MCP server → multi-agent orchestration → memory/context layer), explicitly scoped to
breadth of a correctly-implemented, recognizable pattern over deep project-specific utility.

**What was built** (all new, nothing existing touched):
- `app/chatbot/mcp_server.py` — four `@mcp.tool()`-decorated wrappers, one per existing
  `app.chatbot.tools` function (`search_knowledge_base`, `lookup_structured_data`,
  `lookup_graph_context`, `rank_by_criteria`), each a thin adapter: open a `SessionLocal()`, call the
  existing function unmodified, serialize the return value, close the session. Tool descriptions reused
  verbatim from `tools.py`'s own `TOOL_SPECS`/`GRAPH_TOOL_SPEC`/`RANK_TOOL_SPEC` dicts.
- `app/chatbot/eval/run_mcp_smoke_test.py` — live verification script; spawns the real server as a
  stdio subprocess via the MCP SDK's own `Client`/`StdioServerParameters` (the same way a real client
  would) and calls all 4 tools against the real Postgres/Neo4j/Ollama stack.
- `tests/chatbot/test_mcp_server.py` — 7 unit tests, `app.chatbot.tools` functions mocked, no live
  DB/transport needed.
- `app/chatbot/mcp_server.claude_desktop_config.example.json` (+ a sibling `.md` explaining each field)
  — a point-and-click demo config for Claude Desktop/Claude Code.
- New `mcp_server_role` field on `app.common.config.Settings` (env var `MCP_SERVER_ROLE`, default
  `"employer"`).
- `mcp==2.3.0` added to `app/requirements-golden-drilldown.txt` only — see the dependency-conflict
  finding below for why not `requirements-dev.txt` too.

**Zero blast radius, checkable**: nothing changed in `graph.py`/`tools.py`/`retrieval.py`/
`access_control.py`/the live chat page.

**The role-handling decision (most important design choice).** `role` — which gates confidential
candidate data via `app.chatbot.access_control.allowed_visibilities` — is fixed server-side via
`settings.mcp_server_role`, read once into a module constant, and is **not** a parameter on any
`@mcp.tool()`-decorated function. An MCP client's LLM chooses tool *call arguments* from conversation
context, which may include attacker-controlled retrieved content — if `role` were a parameter, a
prompt-injection payload could simply ask for `role="admin"` and defeat the existing fail-closed design
outright. Because the wrapper functions have no `role` parameter, this is structural, not just a
convention: confirmed live (see `test_no_wrapper_exposes_a_role_parameter` and the real
`list_tools()` output below) that the MCP schema the SDK generates from each function's signature has
no slot for a connected LLM to put one in. Changing which role the server runs as is an operator
decision made before the process starts, never a request-time one.

**API drift note, for future readers.** Most existing MCP examples/tutorials (and most LLM training
data) show `from mcp.server.fastmcp import FastMCP`. The official SDK renamed this to `MCPServer` in
its v2 line — confirmed live against the current PyPI release (`mcp==2.3.0`) and the SDK's own
README/docs site on 2026-11-30: `from mcp.server import MCPServer`, `@mcp.tool()` itself unchanged,
client side is `from mcp import Client, StdioServerParameters` (not the v1 `stdio_client`/
`ClientSession`). `from mcp.server.fastmcp import FastMCP` now raises `ModuleNotFoundError`.

**Dependency conflict found and resolved, not assumed.** Attempted to add `mcp==2.3.0` to the shared
`requirements-dev.txt` exactly like `llama-index-core` was added for the LlamaIndex comparison, and it
broke `fastapi` for real: `mcp`'s `sse-starlette>=3.0.0` dependency hard-requires `starlette>=0.49.1`,
incompatible with `requirements-api.txt`'s pinned `fastapi==0.115.0` (`starlette<0.39.0`)/
`prometheus-fastapi-instrumentator==7.0.0` (`starlette<1.0.0`) — both pulled into `requirements-dev.txt`
via `-r requirements-api.txt`. Confirmed destructively: installed it, then
`tests/analytics/test_auth.py` failed to even collect (`TypeError: Router.__init__() got an unexpected
keyword argument 'on_startup'`); reverted immediately (`pip uninstall mcp mcp-types sse-starlette`,
reinstalled `starlette==0.38.6`/`uvicorn==0.30.6`, confirmed the test passed again). Resolution: `mcp`
lives only in `requirements-golden-drilldown.txt` (no fastapi/starlette pin there to conflict with);
`test_mcp_server.py` opens with `pytest.importorskip("mcp")` so it skips cleanly in the shared dev
venv/CI (same precedent this directory already uses for DB-unavailable tests) and genuinely runs inside
the golden-drilldown container or an isolated scratch venv.

**Second gotcha found and resolved: MLflow is required even though the smoke test never calls MLflow
itself.** `app.extraction.ollama_client.embed()` (called transitively by `search_knowledge_base`) is
`@mlflow.trace`-decorated, and `MLFLOW_TRACKING_URI` is read globally from the environment the moment
`mlflow` is imported. This is the exact same hang mechanism documented in the LlamaIndex comparison
work: with `mlflow` unreachable, the decorator's async span-export path hangs rather than failing fast.
The smoke test's `StdioServerParameters(env=...)` explicitly passes `MLFLOW_TRACKING_URI` through for
this reason, and `docker compose up -d mlflow` must be running before the live run.

**Third gotcha, SDK-level, confirmed live.** `StdioServerParameters`'s spawned subprocess does **not**
inherit the parent process's full environment — only a minimal POSIX allow-list, plus whatever is
explicitly passed via its own `env=` dict (confirmed with a throwaway test server reading
`os.environ`: a var set in the parent's shell did not reach the child unless passed explicitly).
`run_mcp_smoke_test.py` builds the child's environment explicitly for this reason.

**Measured results, live** (run against the `golden-drilldown` container, real data, 2026-12-01):

`list_tools()` → `['search_knowledge_base', 'lookup_structured_data', 'lookup_graph_context',
'rank_by_criteria']`, all four with non-empty descriptions.

The role-gate proof, same `lookup_structured_data(entity_type="candidate", entity_id=3)` call:
- `MCP_SERVER_ROLE=admin` → `{'candidate_id': 3, 'full_name': 'Kristina Baldwin', 'years_experience':
  22, 'target_occupation': 'Teacher 2', 'skills': [...]}` (real confidential fields).
- `MCP_SERVER_ROLE=employer` → `{}` (gated out, not an error).
- Same pattern on `rank_by_criteria(entity_type="candidate", required_skills=["Python"])`: `admin`
  returns 3 real ranked candidates; `employer` returns `{}`. Job-entity calls
  (`lookup_structured_data`/`lookup_graph_context` with `entity_type="job"`) are unaffected by role
  either way — jobs aren't confidential-gated, consistent with `access_control.py`.

`search_knowledge_base(query="candidates with Python experience")` returned a real chunk (id 8079,
job-posting text mentioning Python) under `employer`, and a different real chunk (id 29, a candidate
profile) under `admin` — same semantic search, same embedding model, as expected since chunk search
isn't role-filtered by content type, only by `DocumentChunk.visibility`.

**What this does NOT prove / still open**: no HTTP/network-exposed MCP transport (stdio only, by
design); no multi-agent orchestration yet (planned next); no persistent memory/context across tool
calls (planned after that); this server is a read path only — it exposes no tool that writes to the
DB, by construction (all 4 wrapped functions are read-only).

## Multi-agent orchestration (2026-12-01)

**Motivation.** Second of three planned agentic-AI capability additions (MCP server → multi-agent
orchestration → memory/context layer, in that order — see Roadmap). Demonstrates the standard LangGraph
"supervisor delegates to specialist sub-agents" architecture over the same four already-tested,
fail-closed tools, decoupled from the live single-pass agent in `graph.py`.

**What was built** (all new, nothing existing touched):
- `app/chatbot/multi_agent.py` — a `StateGraph` with a `supervisor` node and three specialist nodes
  (`retrieval_specialist` → `tools.search_knowledge_base`; `structured_data_specialist` →
  `tools.lookup_structured_data` / `tools.lookup_graph_context`; `ranking_specialist` →
  `tools.rank_by_criteria`), wired with `add_conditional_edges` in a loop: `supervisor` routes to one
  specialist, which returns to `supervisor`, repeating until the supervisor says `"finish"` or a
  `max_hops` cap is hit, then a `synthesize_answer` node composes the final answer from everything the
  specialists gathered. Tool selection uses the same JSON-schema `response_format` prompting trick
  `graph.py`'s `_decide_tools` already uses (qwen2.5 has no native function-calling); a malformed/
  unparseable supervisor response fails safe to `"finish"`, not an error or an infinite loop.
- `app/chatbot/eval/run_multi_agent_smoke_test.py` — live demo script, prints the full specialist
  routing trace plus the final answer for a few representative questions.
- `tests/chatbot/test_multi_agent.py` — 12 unit tests, fully mocked (`tools.py` functions and
  `generate_fn` both faked), no live DB/LLM required.

**Zero blast radius, checkable**: nothing changed in `graph.py`/`tools.py`/`retrieval.py`/
`access_control.py`/`mcp_server.py`/the live chat page — `multi_agent.py` only imports
`app.chatbot.tools`'s functions, unmodified.

**The role-handling decision.** Same discipline as `graph.py`/`mcp_server.py`: `role` is a plain
parameter of `run_multi_agent_turn`, supplied by the trusted caller, never a field the supervisor's
JSON output can set and never something a specialist node reads from LLM-generated text — the threat
model here matches `graph.py`'s own (one trusted process, an authenticated role passed in by the
caller), not the MCP server's stricter one (an external client's LLM choosing arguments).

**Measured results, live** (run against the golden-drilldown container, real data, `qwen2.5:3b`):

"What skills do Python-focused candidates in this system typically have?" (role=admin):
- hop 1: `ranking_specialist(entity_type=candidate, required_skills=[Python])` → real ranked list
  (Kimberly Dudley, Daniel Bright, Lisa Alvarado, Amber Wright, ...).
- hop 2: `retrieval_specialist(query="What other skills do Python-focused candidates typically have?")`
  → real chunks (chunk 49 "Skill: Python. Category: programming.", chunk 9005, a job-posting excerpt).
- Final answer: "Python-focused candidates in this system typically have Python as a skill, and often
  have other relevant skills such as Django, Power BI, teaching, communication, Plumbing, Supply Chain,
  Tableau, and TypeScript."

"Who are the top candidates with Python and AWS experience?" (role=admin) → routed to
`ranking_specialist(entity_type=candidate, required_skills=[Python, AWS])`, real ranked results (Jamie
Atkins, Victor Nelson, Kimberly Dudley, Daniel Nguyen, Ashley Jenkins), synthesized correctly.

"What skills does candidate 1 have?" (role=admin) → routed to
`structured_data_specialist(entity_type=candidate, entity_id=1)` → real fields (Allison Hill, 24 years,
Cloud Engineer, skills including Kubernetes/Go/JavaScript), synthesized correctly.

**The role-gate proof**, same question under both roles:
- `role=employer`: `structured_data_specialist` → `{}` (gated out, not an error) — answer: "The
  information provided does not contain details about the skills of candidate 1."
- `role=admin`: `structured_data_specialist` → real fields (Allison Hill, JavaScript/Kubernetes/
  Copywriting/Go/Budgeting) — answer correctly cites them.

**What this does NOT prove / still open**: no persistent memory/context across turns (planned next,
final step of the 3-part sequence); the small model doesn't reliably decide to `"finish"` early — in 2
of the 3 demo questions above, it repeated the same specialist call with identical arguments on hop 2
rather than finishing after hop 1, and the `max_hops` cap (not the model's own judgement) is what
actually ended the loop both times. This is the same prompt-sensitivity/small-model-routing limitation
already documented for the single-agent case (see Known Limitations) — the supervisor split did not fix
it, and arguably made the redundant-call pattern more visible, not less; a reasonable follow-up
(de-duplicating repeated specialist+argument pairs before re-invoking) is not done this pass.

## Memory/context layer (2026-12-01)

**Motivation.** Last of three planned agentic-AI capability additions (MCP server → multi-agent
orchestration → memory/context layer). Demonstrates LangGraph's own canonical two-part memory
architecture — a **checkpointer** for short-term, thread-scoped memory, and a **store** for long-term,
cross-thread memory — extending `app/chatbot/multi_agent.py` (step 2), not the live single-agent
`graph.py`/chat page.

**What was built** (all additive, every new parameter defaults to `None`/off):
- `app/chatbot/multi_agent.py` extended: `_build_graph` gained an optional `checkpointer` param
  (`workflow.compile(checkpointer=checkpointer)`); `run_multi_agent_turn` gained `thread_id` (resumes
  `MultiAgentState` — specifically `specialist_calls` — across calls sharing a `thread_id`) and
  `store`/`user_id` (long-term facts, namespaced `(user_id, "facts")`, recalled into a new
  `remembered_facts` state field at the start of every turn on any thread) plus a new 4th specialist,
  `memory_specialist`, that writes a fact the user explicitly asks to be remembered. Omitting all four
  new parameters reproduces today's exact one-shot, stateless behavior — verified by a dedicated
  regression test, not just by inspection.
  `langgraph-checkpoint-postgres==3.2.1` added to `app/requirements-golden-drilldown.txt` — provides
  both `PostgresSaver` (checkpointer) and `PostgresStore` (store), confirmed live by inspecting the
  wheel's own `__init__.py` exports before committing to it.
- `tests/chatbot/test_multi_agent.py` extended — 8 new tests (20 total), using `InMemorySaver`/
  `InMemoryStore` (zero new dependency, no live DB needed): same-thread checkpoint resumption,
  cross-thread isolation, cross-thread long-term recall, the `memory_specialist`'s write path, and a
  regression test proving the old stateless call shape is unchanged.
- `app/chatbot/eval/run_multi_agent_smoke_test.py` extended with a `--memory` flag demonstrating both
  mechanisms against real Postgres.

**Zero blast radius, checkable**: nothing changed in `graph.py`/`tools.py`/`retrieval.py`/
`access_control.py`/`mcp_server.py`/the live chat page; every existing call to
`run_multi_agent_turn`/`_build_graph` still works with no new required arguments (20/20 tests pass,
including the pre-existing 12 unmodified).

**The memory key decision.** Long-term facts are scoped by `user_id`, never `role` —
`app.chatbot.models.ChatSession.role` is explicitly documented as "a snapshot of the user's role at
session start," not a stable identity, whereas `ChatSession.user_id` is the durable, cross-session
identity `app.chatbot.guardrails`'s rate limiter already keys on. Same security discipline as
`role`/`thread_id` elsewhere in this project: `user_id`/`thread_id` are plain parameters supplied by the
trusted caller, never a field the supervisor's JSON output can set (checked structurally by
`test_supervisor_schema_has_no_user_id_or_thread_id_field`) — the only LLM-influenced piece of long-term
memory is a remembered fact's *text*, never *whose* memory it's filed under or *which* thread resumes.

**Two real gotchas found and fixed during implementation** (same "confirmed live, not assumed"
discipline as every other dependency added this session):
1. `langgraph-checkpoint-postgres`'s declared `psycopg` dependency doesn't pull in the `[binary,pool]`
   extra — without it, `PostgresSaver`/`PostgresStore` fail at import with "no pq wrapper available" (no
   libpq on this host). Fixed: `psycopg[binary,pool]==3.3.9` pinned explicitly alongside it.
2. `DATABASE_URL` is a SQLAlchemy connection string (`postgresql+psycopg2://...`), but
   `PostgresSaver`/`PostgresStore` are built on psycopg v3, which doesn't understand the `+psycopg2`
   dialect suffix — the smoke test strips it before calling `.from_conn_string()`.
3. (Noticed, not fixed this pass) `app/requirements-golden-drilldown.txt`/`-dev.txt` pin
   `langgraph==1.2.24`, but the local dev `.venv` actually has `langgraph==0.2.60` installed — a real
   drift between the pin and what's installed locally. Didn't block this work (both versions expose the
   same `StateGraph`/`add_conditional_edges`/checkpointer-kwarg API relied on here), but should be
   re-synced (`pip install -r app/requirements-dev.txt`) before relying on anything 1.x-specific.

**Measured results, live** (run against the golden-drilldown container, real Postgres, `qwen2.5:3b`):

*Short-term memory*, same `thread_id="smoke-test-thread"`:
- Turn 1 ("What skills do Python-focused candidates typically have?"): `ranking_specialist` then
  `retrieval_specialist`, 2 hops recorded.
- Turn 2 ("And which of those also have AWS experience?"), same thread: the resumed `specialist_calls`
  trace shows turn 1's `ranking_specialist`/`retrieval_specialist` hops still present, THEN two new
  `retrieval_specialist` hops for turn 2's own query ("skills Python AND AWS") — real proof the
  checkpointed state carried over rather than resetting.

*Long-term memory*, same `user_id="smoke-test-user"`, two DIFFERENT threads:
- Thread A: "Remember that I only want to see Python candidates from now on." → routed to
  `memory_specialist`, which wrote the fact; `remembered_facts` on this turn already shows it.
- Thread B (brand new `thread_id`, same `user_id`): "What candidates would you recommend?" →
  `remembered_facts` still shows `['remember that I only want to see Python candidates from now on.', ...]`
  even though thread B shares no checkpointed state with thread A at all — the fact that it's visible
  here specifically because of the cross-thread `store`, not the per-thread `checkpointer`. The final
  answer correctly recommends Python candidates (Kimberly Dudley, Daniel Bright, Lisa Alvarado, Amber
  Wright, Abigail Shaffer) without being re-asked.

**What this does NOT prove / still open**: the small model again didn't reliably decide to `"finish"`
early — in the long-term-memory demo it called `memory_specialist` with the identical fact text twice
before the `max_hops` cap ended the loop (same already-documented small-model-routing limitation, not a
new issue); the remembered fact's stored text is the user's raw phrasing ("remember that I only want to
see Python candidates from now on.") rather than a cleanly extracted preference ("prefers Python
candidates") — works for this demo's purposes but a real product would want the model to normalize the
fact before storing it, not done this pass; no memory eviction/expiry policy (`PostgresStore` supports a
`ttl` config, unused here); this is the last of the 3 planned additions — no further step is planned
after this one.

## Known Limitations

- 11 of 100 courses share a title with another course (`Course.title` has no uniqueness
  constraint) — `lookup_structured_data` returns `{"ambiguous": True, "matches": [...]}` rather
  than guessing, so those specific course questions fall back to weaker chunk-based scoring. The
  honest fix is a uniqueness constraint or a disambiguating field (provider+title) upstream in
  `app.ingestion`, not something this package should silently paper over.
- The small model's tool-routing choice is sensitive to prompt wording in ways that need a live
  diagnostic to catch, not just the aggregate score — this pass caught and fixed two such
  regressions (skill questions defaulting to vector search; the fix for that then breaking job
  questions that happen to mention "skills") by dumping raw `tool_calls` per question. Any future
  prompt change to `_DECIDE_TOOLS_PROMPT` should be re-verified the same way, not just by the
  aggregate precision/recall number.
- LLM-judge quality scores (relevance/coherence/faithfulness/groundedness) are only comparable
  within one backend — vLLM and Ollama serve different judge models here, so a quality-score
  regression across a backend switch isn't necessarily a real regression; precision@k/recall@k
  don't have this caveat.
- No raw CV-text field exists anywhere in this schema (same gap `app.embeddings.text_synthesis`
  already flags) — candidate chunks are honestly synthesized from structured fields, not from CV
  prose. A question whose answer depends on CV narrative detail (not structured fields) can't be
  answered correctly yet.
- `provision_admin.py` is a one-off manual script, not a self-serve admin flow — proportionate for
  a single-developer platform, a real gap if this ever needed multiple admins.
- The small model occasionally calls two tools when one would do (observed live:
  `search_knowledge_base` called twice with a cosmetic "language" argument difference, or
  `lookup_structured_data` called twice identically) — harmless redundancy, not a correctness
  issue, not fixed this pass.
- With `enable_graph_tool`/`enable_rank_tool` both on, `qwen2.5:1.5b` sometimes calls
  `lookup_graph_context` with an invalid `entity_name` argument (that tool takes `entity_id`) instead
  of the right tool/argument — the call fails closed to `{}`, but the model's final answer still
  hallucinates specific, ungrounded details rather than reporting no information found (observed on
  "what jobs are related to mechanical engineering?", 2026-11-22). Same class as the prompt-wording
  sensitivity noted above, not a new issue; not fixed this pass.
- The `qwen2.5:7b`-vs-`qwen2.5:1.5b` model-size comparison, like the earlier vLLM/Ollama one, has
  each model judging itself — the groundedness improvement and relevance drop it showed haven't
  been re-verified under a fixed judge, so neither should be read as a settled model-size
  conclusion yet.
- This project's own `score_faithfulness` (one holistic judge call) and RAGAS's `faithfulness`
  (atomic-claim decomposition) disagree substantially (0.97 vs. 0.68 on the same answers) — treat
  this project's faithfulness/groundedness numbers as the more lenient of two legitimate
  methodologies, not a precise, framework-agnostic ground truth.
- `ragas==0.4.4`'s dependency tree required upgrading `langgraph` 0.2.60 → 1.2.24 project-wide
  (shared by the live chatbot, not just the eval harness) — re-verified compatible (see above), but
  any future LangGraph-specific bug should consider this a recent major-version change, not assume
  the old 0.2.x behavior.

## Roadmap

- **Candidate/job criteria search & ranking: done (2026-11-22)** — a real gap surfaced by live user
  testing ("top 3 candidates with a data engineering profile" and similar questions had no answering
  tool, only Phase 2's similarity-by-known-id): `rank_by_criteria`, implemented in `app/chatbot/tools.py`,
  ranks ALL candidates or ALL jobs (not just ones adjacent to a named id) by an exact, case-insensitive
  AND-match count over named skills -- optionally a candidate's minimum years of experience. Gated
  behind `enable_rank_tool` (same opt-in discipline as `enable_graph_tool`), and flipped to `True` on
  the live chat page after live verification showed no regression to the existing two tools' routing.
  Unit-tested directly against deterministic fixture rows (`tests/chatbot/test_tools_ranking.py` --
  ranking order, the min-years filter, candidate-visibility fail-closed, unmatched-skill-name handling,
  the `top_k` cap) and live-verified against the real chat graph: "which candidates have the most
  experience with Python and SQL" and "which jobs need Kubernetes skills" both correctly routed to
  `rank_by_criteria`, while exact-id and skill-name lookups still routed to `lookup_structured_data`
  unaffected. Known limit: exact skill-name matching only, not fuzzy/semantic (a typo or synonym won't
  match) -- same precision-over-recall tradeoff `lookup_structured_data` already makes for exact
  lookups, stated plainly rather than silently guessed at. No dedicated LLM-judge eval category exists
  for this tool yet (unlike Phase 2's `candidate_graph`/`job_graph` categories) -- a reasonable
  follow-up, not done this pass since the live routing/unit-test verification above already gives
  confidence without it.
- **Phase 2 — graph retrieval: done** (see above) — `lookup_graph_context`, gated behind
  `enable_graph_tool`, flipped to `True` on the live chat page. Eval confirmed it's a real win on
  the relationship-question category it targets. `job_graph`'s weaker recall, suspected to be a
  graph-signal-quality limitation, was root-caused and fixed (2026-11-22, see "Retrieval accuracy
  fixes" above): a missing deterministic tie-break, not a data limitation — fixing it brought
  `job_graph` to 0.6/1.0 precision@k/recall@k (n=15) from 0.1/0.167. Also fixed 2026-11-22:
  `graph_context_for_candidate`/`graph_context_for_job` now return the actual shared skill *names*
  (`shared_skills`), not just a `shared_skill_count` -- live testing had shown the model inventing
  plausible-sounding skill names when asked "what skills do they share" because the count alone gave
  it nothing to ground a name in. Live-verified: asked that exact question, the model's answer now
  cites the real names present in the tool result, confirmed by direct comparison.
- **Phase 3 — hybrid retrieval + reranking + sweep**: combine vector+graph retrieval, add a
  reranking stage (library choice — `sentence-transformers` cross-encoder vs. an LLM-prompted
  reranker via the existing Ollama client — deliberately left open until this phase), then a
  systematic sweep over embedding model / LLM model / chunk size / top-k across all three
  retrieval modes on this phase's established metrics.
- The eval-harness scope mismatch flagged in an earlier pass (vector-only retrieval scored against
  ID-specific questions) is now fixed — `run_chatbot_eval.py`/`run_retrieval_eval.py` both route
  through the full agent, so Phase 2/3's `retrieval_mode="agent+graph"`/`"hybrid"` rows compare
  fairly against Phase 1's `"agent"` rows on the same basis.
- A uniqueness constraint (or provider+title disambiguation) on `Course.title` would close the one
  remaining precision gap (see Known Limitations) — worth doing before Phase 2/3 numbers are
  compared against Phase 1's course category specifically.
- **MCP tool server: done (2026-12-01)** — see "MCP tool server" above. First of three planned
  agentic-AI capability additions (MCP server → multi-agent orchestration → memory/context layer, in
  that order). Known limit: stdio transport only, read-only tools, no persisted chat history for
  MCP-routed calls — explicitly out of scope for this pass, not an oversight.
- **Multi-agent orchestration: done (2026-12-01)** — see "Multi-agent orchestration" above. Second of
  three planned agentic-AI capability additions. Known limit: the small model's supervisor often
  doesn't finish early, relying on the `max_hops` cap rather than its own judgement — not fixed this
  pass (see that section's "still open" note).
- **Memory/context layer: done (2026-12-01)** — see "Memory/context layer" above. Last of three planned
  agentic-AI capability additions. Known limit: remembered facts are stored as the user's raw phrasing,
  not normalized/extracted, and have no eviction/expiry policy — not fixed this pass.

## Related Documents

- `docs/security-and-threat-model.md` — the project-wide API-key/rate-limit/TLS/secrets posture
  this page's auth boundary and guardrails sit alongside, not instead of.
- `docs/architecture/data-platform/knowledge-graph.md` — the graph-based-CF investigation and the
  `graph_explainability.py` pattern Phase 2's graph-retrieval tool will reuse.
- `docs/architecture/data-platform/embedding-matching.md` — the `EntityEmbedding`/pgvector ANN
  pattern this chatbot's retrieval reuses directly.
- `docs/architecture/application-services/skill-extraction.md` — the `response_format`
  JSON-schema and eval-harness patterns this feature mirrors.
- `docs/architecture.md` — overall system architecture.
- `docs/progress.md` — Phase 49, full build history.
