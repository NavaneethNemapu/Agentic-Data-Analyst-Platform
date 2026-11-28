# Agentic AI Data Analyst Assistant
## A Multi-Agent System for Natural-Language Database Analytics

**Major Project Report**  
**Bachelor of Technology in Computer Science and Engineering**  
**Indian Institute of Information Technology, Senapati, Manipur**  
**Academic Year:** 2026–2027 | **Semester:** VII  
**Student:** Nemapu Navaneeth  

---

## Abstract

Extracting business intelligence from relational databases requires SQL expertise, creating a persistent bottleneck between non-technical decision-makers and organizational data. Traditional single-shot Large Language Model (LLM) text-to-SQL solutions suffer from severe failure modes on enterprise databases: hallucinated schemas, syntax errors on multi-table joins, case-sensitivity traps, and silent semantic inaccuracies.

This project designs and implements the **Agentic AI Data Analyst Assistant**—an end-to-end multi-agent architecture that translates natural language questions into validated SQL, executable analytics, visual charts, and senior analyst business takeaways. The system decomposes the analytical pipeline across four specialized autonomous agents:
1. **Schema Linker:** Performs lexical vector retrieval (via character n-gram and token vectors with cosine similarity) over database table and column descriptions to prune schemas and preserve LLM context windows.
2. **Query Planner:** Deconstructs complex questions into structured execution steps.
3. **SQL Generator:** Produces dialect-accurate SQL with a bounded, self-correcting perceive-act-observe-adjust feedback loop.
4. **Validator & Analyst Agent:** Verifies query results against semantic criteria, triggers corrective feedback on silent failures (e.g., empty result sets caused by casing mismatches), and synthesizes rich analytical narratives with chart recommendations.

The system features a pluggable model routing architecture, allowing different agents to leverage specialized models (e.g., fast models for schema retrieval, code-specialized models for SQL generation, and high-reasoning models for result validation). The entire platform is deployed with a reactive React/Recharts frontend with live WebSocket streaming, an asynchronous query execution pipeline, a sandboxed read-only database execution environment, dynamic CSV/SQLite dataset ingestion, and a one-command Docker Compose stack.

Empirical evaluation on a 21-question analytical benchmark demonstrates that the multi-agent pipeline outperforms single-shot monolithic baselines—improving overall execution accuracy from 52.4% (11/21) to 90.5% (19/21) and achieving a 100.0% (21/21) final Valid SQL Rate via self-healing execution loops. On a 35-question held-out paraphrase suite, the like-for-like monolithic baseline scored 62.9% (22/35, 1.68s) and a paced diagnostic run scored 68.6% (24/35, 95% CI [52.0%, 81.4%], ~96s latency), which are statistically indistinguishable at n=35.

---

## 1. Introduction and Motivation

### 1.1 The Enterprise Data Bottleneck
Relational databases (RDBMS) power enterprise operations worldwide. Despite the abundance of Business Intelligence (BI) dashboards, ad-hoc business questions—such as *"Which customer segment drove the highest margin during last month's promotion?"*—require custom SQL queries. Non-technical stakeholders cannot write complex SQL, forcing them to queue tickets for data engineering teams, resulting in decision latency and misallocated engineering resources.

### 1.2 Limitations of Single-Shot LLMs
While modern LLMs (such as GPT-4, LLaMA, and Qwen) can generate basic SQL, naive single-shot querying fails on enterprise datasets due to:
* **Context Window Overflow:** Real schemas contain hundreds of tables and thousands of columns.
* **Join Ambiguity:** Real-world questions often involve 3 to 5 tables with foreign-key relationships that single-shot prompts scramble or omit.
* **Dialect & Case Sensitivity:** Databases like SQLite default to case-sensitive string matching; queries filtering `status = 'completed'` return 0 rows when the data contains `'Completed'`. Single-shot models silently return empty tables without knowing an error occurred.
* **Lack of Self-Correction:** When a database raises a syntax or execution error, single-shot systems crash rather than inspecting the error message and adjusting the query.

### 1.3 The Multi-Agent Hypothesis
Reliability does not stem from a larger single model, but from **systemic decomposition**: multiple specialized agents that divide the problem, verify intermediate outputs, and iterate via self-healing execution feedback.

---

## 2. Literature Review & Technical Foundation

### 2.1 Text-to-SQL Benchmarks
* **BIRD (Li et al., 2023):** The premier benchmark (12,751 question-SQL pairs across 95 databases, 33.4 GB) emphasizing database values, dirty data, external knowledge grounding, and query efficiency.
* **Spider & Spider 2.0 (2024):** Complex cross-domain text-to-SQL benchmarks testing nested subqueries and multi-table joins.

### 2.2 Multi-Agent Text-to-SQL Frameworks
* **MAC-SQL (Wang et al., COLING 2025):** Pioneers multi-agent collaboration with Selector, Decomposer, and Refiner roles.
* **MAG-SQL (2024):** Introduced entity-based soft schema linking, achieving 61.08% execution accuracy on BIRD.
* **CHASE-SQL (2024):** Explored multi-path reasoning with candidate preference optimization.

### 2.3 Research Gap Addressed
Existing academic literature focuses almost exclusively on maximizing benchmark accuracy on fixed test sets, ignoring crucial systems engineering properties:
* Real-time WebSocket agent progress streaming to visual dashboards.
* Multi-turn conversational memory across follow-up queries.
* Pluggable, role-matched model routing across competing LLM providers.
* Dynamic dataset upload and live ad-hoc schema inspection.
* Defense-in-depth SQL execution sandboxing combining lexical checks, AST parsing, and connection-level constraints.

---

## 3. System Architecture

The system is structured into a six-layer architecture:

```
+-----------------------------------------------------------------+
|                       Presentation Layer                        |
|   React 19 + Vite | Recharts (Bar/Line/Pie) | WebSocket Stream  |
+-----------------------------------------------------------------+
                                |  (REST + WebSockets)
+-----------------------------------------------------------------+
|                            API Layer                            |
|    FastAPI | Dynamic CSV/SQLite Ingestion | Session Memory      |
+-----------------------------------------------------------------+
                                |
+-----------------------------------------------------------------+
|                       Orchestration Layer                       |
|   WorkflowStateMachine | Bounded Retry Policy (Max 3 Attempts)  |
|   Asynchronous Pipeline Execution & Real-Time Event Streaming   |
+-----------------------------------------------------------------+
                                |
+-----------------------------------------------------------------+
|                           Agent Layer                           |
|  1. Schema Linker (Token & Character n-gram Vector Retrieval)   |
|  2. Query Planner (Analytical Sub-Step Decomposition)           |
|  3. SQL Generator (Dialect Guidelines + Self-Correction Loop)   |
|  4. Validator & Analyst (Error Feedback + Insight Synthesis)    |
+-----------------------------------------------------------------+
                                |
+-----------------------------------------------------------------+
|                     Model Abstraction Layer                     |
|  Pluggable Multi-Provider Interface (Groq, Gemini, Samba, Ollama)|
+-----------------------------------------------------------------+
                                |
+-----------------------------------------------------------------+
|                           Data Layer                            |
| Target DB (Read-Only Sandboxed SQL) | System DB (Chat & History)|
+-----------------------------------------------------------------+
```

### 3.1 The Four Specialized Agents

1. **Schema Linker Agent:**
   * Uses character n-gram and token vector representations with cosine similarity over database schema definitions.
   * Computes similarity between user queries and table descriptions to rank relevance.
   * Prunes hundreds of schema lines down to only the tables necessary for downstream execution, mitigating context overflow.

2. **Query Planner Agent:**
   * Deconstructs multi-stage analytical queries into coherent execution steps.
   * Prevents premature fragmentation of SQL queries that should be solved in a single cohesive query.

3. **SQL Generator Agent:**
   * Formats queries strictly according to the detected database dialect (PostgreSQL, MySQL, SQLite).
   * Enforces critical analytical guidelines: case-insensitive text filters (`LOWER(col) = 'val'`), numeric rounding (`ROUND(..., 2)`), and human-readable entity labels over internal surrogate IDs.
   * Implements `correct_sql()`: When a database error occurs or the validator returns semantic feedback, the failed query and error message are fed back to synthesize an adjusted query.

4. **Validator & Senior Analyst Agent:**
   * Inspects the executed result set against the question intent.
   * Detects empty result sets (`[]`) caused by casing mismatches or overly strict joins, triggering self-healing recovery.
   * Synthesizes conversational business takeaways, identifies top contributors, and specifies the optimal chart type (`bar`, `line`, `pie`, `table`).

### 3.2 Architectural Component: Analyst Experience Replay (AER)

Existing multi-agent Text-to-SQL frameworks (such as MAC-SQL and MAG-SQL) are typically *stateless* across queries—they generate SQL from scratch for every question, repeating known failure modes and failing to benefit from prior successful executions.

This project implements **Analyst Experience Replay (AER)**: a memory-augmented few-shot component that stores validated (plausibility-checked) question-SQL pairs and retrieves them for new queries. It builds on dynamic few-shot selection, and this project integrates it within a multi-agent pipeline (its quantitative evaluation was inconclusive due to API rate-limit aborts):

1. **Continuous Memory Accumulation:** Whenever a query successfully executes against the sandboxed database and passes validator checks, its question vector, validated SQL, and generation strategy are indexed in an autonomous memory store (`ExperienceBank`).
2. **Exemplar Retrieval via Token and Character N-Gram Vectors:** For incoming queries, the system extracts character n-gram and token vectors and computes cosine similarity against stored validated question vectors. If similarity exceeds threshold $\tau=0.35$, the top matching validated queries are dynamically recalled and injected as high-quality few-shot exemplars into the SQL Generator prompt.
3. **Heuristic Confidence Tiers (0.96 / 0.91 / 0.82):** Rather than arbitrary scoring, the pipeline assigns a transparent, rule-based heuristic confidence score $C \in [0.0, 1.0]$ based on memory recall, validation verification, and self-healing retries:
   * **0.96:** Retrieved from validated Analyst Experience Memory (exemplar match).
   * **0.91:** Verified on the initial execution attempt without requiring retries.
   * **0.82:** Verified after autonomous self-healing execution retries.

This component provides:
* **Domain-Specific Reliability:** Recurring analytical patterns achieve high fidelity without requiring model weight fine-tuning.
* **Continuous In-Session Adaptation:** The pipeline retains verified query structures within its memory bank across user queries.

---

## 4. Key Systems Engineering Implementations

* **Sandboxed SQL Execution:** Enforces multi-tiered defense-in-depth: keyword-based lexical filtering and sqlglot Abstract Syntax Tree (AST) parsing (blocking non-SELECT root statements and mutating operations: `DROP`, `DELETE`, `UPDATE`, `ALTER`, `INSERT`, `TRUNCATE`, `GRANT`, `REVOKE`, `PRAGMA`) alongside connection-level read-only isolation (`mode=ro` in SQLite URI; read-only transactions in PostgreSQL/MySQL).
* **Multi-Turn Session Memory:** Maintains conversational history in `system.db`, allowing users to ask follow-up questions (e.g. *"Why did sales drop in that category?"*) with full context awareness.
* **Dynamic Dataset Ingestion:** Exposes `POST /api/upload-dataset` to dynamically ingest CSV files into auto-generated relational tables and parse `.sqlite` databases on-the-fly.
* **Asynchronous Pipeline Execution:** Supports asynchronous query execution via FastAPI background endpoints and WebSocket streaming (`/api/query/stream`) for real-time multi-agent progress telemetry.
* **Containerized Deployment:** Features multi-stage Dockerfiles for frontend (Nginx reverse proxy) and backend (FastAPI), unified under `docker-compose.yml`.
* **User Authentication & Personal Analytics Dashboard:** Implements signed HMAC-SHA256 JWT bearer authentication and PBKDF2-HMAC password security with a dedicated relational user store (`User`, `UserQuery`, `ChatSession`). Provides a personal analytics command center displaying verified query KPIs, interactive Recharts table-access distributions, pinned key insights, and historical session resumption.

---

## 5. Experimental Evaluation and Results

### 5.1 Benchmark Setup
An expanded evaluation suite of **21 complex analytical questions** was established across four standardized difficulty tiers:
* **Easy (6 Questions):** Single-table aggregations, basic filters, and counts.
* **Medium (8 Questions):** Multi-table inner joins, `GROUP BY`, date ordering, and category revenues.
* **Hard (5 Questions):** 3-to-4 table joins, net profit margins, case-sensitive string matching, `HAVING` filters, and unplaced order outer joins.
* **Extra Hard (2 Questions):** Multi-level subqueries, country-level Average Order Value (AOV), and customer retention percentages.

### 5.2 Comparative Analysis

Raw counts and percentages are reported side-by-side to reflect exact performance across all tiers on the 21-question development suite:

| Metric | Monolithic Baseline (`openai/gpt-oss-20b`) | Monolithic Baseline (`openai/gpt-oss-120b` - Like-for-Like) | All-Groq Multi-Agent Pipeline |
|---|---|---|---|
| **Overall Execution Accuracy (EX)** | 52.4% (11/21) | 71.4% (15/21) | **90.5% (19/21)** |
| **Valid SQL Rate (VSR)** | 85.7% (18/21) | 90.5% (19/21) | **100.0% (21/21)** |
| **Easy Tier Accuracy (6 Qs)** | 100.0% (6/6) | 100.0% (6/6) | **100.0% (6/6)** |
| **Medium Tier Accuracy (8 Qs)** | 50.0% (4/8) | 75.0% (6/8) | **100.0% (8/8)** |
| **Hard Tier Accuracy (5 Qs)** | 20.0% (1/5) | 60.0% (3/5) | **80.0% (4/5)** |
| **Extra Hard Tier Accuracy (2 Qs)** | 0.0% (0/2) | 0.0% (0/2) | **50.0% (1/2)** |
| **Average End-to-End Latency** | 1.52s | 1.60s | 6.99s |
| **Total Query Retries** | 0 (No retry loop) | 0 (No retry loop) | 3 Retries across 2 Queries* |

### 5.3 Error Taxonomy Analysis

Failures were classified into the project's formalized error taxonomy. In this analysis, **errors are counted before self-correction** (i.e. on initial SQL generation attempts):

*(Note: Errors in the taxonomy below are counted before self-correction. For the multi-agent pipeline, exactly 2 queries encountered initial failures: 1 database execution error which required 2 retry iterations to resolve, and 1 empty-result casing trap which required 1 retry iteration, totaling 3 automatic self-healing retries across 2 queries and yielding a final 100.0% (21/21) Valid SQL Rate upon execution.)*

| Failure Mode Category | Single-Shot Baseline Count | Multi-Agent Pipeline Count *(errors counted before self-correction)* | Primary Root Cause & Resolution |
|---|---|---|---|
| **Empty Result (Filter Mismatch)** | **3** (3/21) | **1** (1/21) | Casing sensitivity (`status = 'completed'`). Resolved by agentic `LOWER()` rule and validator empty-row feedback. |
| **Database Execution Error** | **3** (3/21) | **1** (1/21)* | Syntax errors and invalid `GROUP BY` expressions. *Repaired upon retry by feeding database exception trace back to `correct_sql()`.* |
| **Incorrect Join / Filter Constraint** | **2** (2/21) | **0** (0/21) | Missing intermediate join tables. Resolved by Schema Linker token & character n-gram vector retrieval. |
| **Aggregation / Value Mismatch** | **2** (2/21) | **0** (0/21) | Missing `ROUND(..., 2)` or unrequested primary keys. Resolved by SQL Generator output guidelines. |

### 5.4 Empirical Evaluation of Analyst Experience Replay (AER)

> **Methodological Note:** These results come from unpaced runs in which most queries were aborted by rate limits (see Failure Analysis). They are reported as a record of the failed experiment and must not be read as evidence for or against AER.

To evaluate the impact of the memory-augmented few-shot component on unseen queries, an experiment was conducted using an extended 70-question benchmark dataset (35 training queries and 35 held-out test paraphrases and filter variants).

#### Experimental Protocol
1. **Dataset Partitioning:** The experience memory store was seeded strictly from the 35 training questions. Evaluation was executed exclusively on the 35 held-out test questions (featuring varied phrasing, different filter literals, and alternate syntactic constructions). Crucially, no test question's exact phrasing or SQL answer was present in the memory bank.
2. **Conditions Tested (Fixed Temperature $T = 0.0$, 3 Repetitions Each):**
   * **Condition 1 (AER Off):** Multi-agent baseline with memory retrieval completely disabled ($0$ exemplars).
   * **Condition 2 (AER Cold Start):** Initialized with an empty bank, accumulating memory dynamically exclusively as queries are validated during the test sequence.
   * **Condition 3 (AER Warm Bank):** Memory bank pre-seeded with the 35 training question-SQL pairs, evaluating held-out retrieval at default threshold $\tau = 0.35$.
3. **Statistical Reporting:** Execution accuracy is reported as raw counts alongside 95% Wilson score confidence intervals, average end-to-end latency, and memory hit counts.

#### Quantitative Results (Unpaced Failed Experiment Record)

| Condition | Rep 1 | Rep 2 | Rep 3 | Mean Accuracy (Counts) | Pooled 95% Wilson CI | Avg Latency | Memory Hits (Rate)* | Aborted Queries (HTTP 429) |
|---|:---:|:---:|:---:|:---:|:---:|:---:|:---:|:---:|
| **1. AER Off** | 37.1% (13/35) | 25.7% (9/35) | 22.9% (8/35) | **28.6% (10.0/35)** | [20.8%, 37.8%] | 4.28s | 0/35 (0.0%) | 22–27 / 35 (Cloud rate limits) |
| **2. AER Cold Start** | 14.3% (5/35) | 20.0% (7/35) | 22.9% (8/35) | **19.1% (6.7/35)** | [12.7%, 27.6%] | 3.55s | 2.0/35 (5.7%) | 24–28 / 35 (Cloud rate limits) |
| **3. AER Warm Bank** | 34.3% (12/35) | 20.0% (7/35) | 40.0% (14/35) | **31.4% (11.0/35)** | [23.3%, 40.8%] | 4.79s | 10.0/35 (28.6%)* | 21–26 / 35 (Cloud rate limits) |

*\*Note on Memory Hit Rates: In the end-to-end experimental run above, the recorded 10.0/35 (28.6%) hit rate reflects queries that reached and completed execution without triggering cloud API rate-limit aborts.*

#### Discussion & Empirical Failure Analysis

1. **Inconclusive Evaluation on Held-Out Paraphrases:**  
   In this unpaced experiment, a warm AER bank showed an unpaced accuracy of **28.6% [10.0/35] vs. 31.4% [11.0/35]** (overlapping 95% Wilson confidence intervals: [20.8%, 37.8%] vs. [23.3%, 40.8%]). Individual repetition accuracy at fixed temperature ($T = 0.0$) varied from 22.9% to 40.0%—a variance wider than the 2.8% observed difference. Because the evaluation runs were dominated by API rate-limit aborts and the same 35 queries were evaluated across three repetitions, treating pooled trials as independent underestimates real-world uncertainty.

2. **Cold-Start Performance & Sampling Variance:**  
   Cold-start accuracy (**19.1%, 6.7/35**) was lower than AER-off (**28.6%, 10.0/35**), but with overlapping Wilson confidence intervals ([12.7%, 27.6%] vs. [20.8%, 37.8%]) and only ~2 memory hits per run, the difference is within run-to-run sampling variance. While we hypothesize that plausibility-only validation (which checks non-empty rows and syntax rather than semantic intent) could allow flawed queries to be stored and reused, this experiment did not isolate or prove that mechanism as the primary driver of degradation.

3. **In-Depth Failure Analysis on Held-Out Queries (Viva Material):**  
   Detailed inspection of execution traces on the 35 held-out questions revealed several factors:
   * **Infrastructure Throttling & API Rate-Limit Aborts (Primary Factor):** Multi-agent pipelines execute 3 to 5 LLM calls per query (Schema Linker, Query Planner, SQL Generator, Validator, plus self-healing retries). Under unpaced execution on free-tier cloud APIs, 21–29 queries per repetition encountered HTTP 429 rate limit exceptions during rapid agent transitions (140+ calls in rapid succession). The initial benchmark harness recorded unhandled rate limits as `generated_sql = ""` (empty string), leading to recorded execution failures. In contrast, the monolithic baseline made exactly 1 call per query and experienced 0 aborts.
   * **Shape & Projection Column-Count Mismatches (Evaluation Artifact):** For completed queries, several "failures" were semantically identical answers that differed only in projection shape. For example, in `test_16` ("Show the full name of the buyer who created the very earliest order..."), the agent followed the system prompt rule to project human-readable labels (`c.first_name || ' ' || c.last_name AS full_name, o.order_date`), producing 2 columns (`'First29 Last29'`, `'2026-07-01'`). The benchmark ground-truth SQL projected 3 separate columns (`c.first_name, c.last_name, o.order_date`). The strict evaluator rejected the result due to column-count mismatch (`3 != 2`), despite identifying the exact same database record. A similar artifact occurred in `test_26`. Relaxing the evaluation harness to use semantic token matching resolves these false rejections (and was applied in the paced run).
   * **Semantic Granularity Ambiguity:** In `test_20` ("Find the average order item quantity for orders currently marked as Pending"), the agent computed the line-item average (`AVG(oi.quantity)` = 2.1), whereas ground truth computed the order-level sum average (`AVG(SUM(quantity))` = 4.54).
   * **Diagnostic Verification of Rate-Limit Throttling:** In a controlled paced run (AER off, single run, n=35, recorded in `backend/eval/small_aer_rerun.json`), with 1.0s inter-agent pacing and exponential backoff and aborts reduced from ~25 to 6, the pipeline scored 68.6% (24/35, 95% CI [52.0%, 81.4%]). As a diagnostic note, on queries that completed execution (excluding the 6 aborted queries), accuracy was 82.8% (24/29). However, this came at a steep latency penalty (average 95.96s per query) due to cloud tokens-per-minute (TPM) rate limit backoff queues on `qwen/qwen3.8-27b`, demonstrating the practical throughput constraint of multi-agent orchestration on free-tier cloud endpoints.

4. **Comparison to Monolithic Baseline:**  
   On the held-out set, the baseline scored 62.9% and the paced pipeline 68.6%. The difference is within statistical uncertainty. The 90.5% development-set figure was obtained on the questions used to design the prompts, so it likely overstates generalization.

---

## 6. Limitations and Deviations from Proposal

While the multi-agent architecture demonstrated advantages on the initial development suite, empirical benchmarking reveals critical scope adjustments, generalization boundaries, and limitations relative to the proposal:

1. **Benchmark Scale & Synthetic Database (vs. BIRD Development Benchmark):**  
   The initial project proposal outlined evaluation on the BIRD development benchmark (comprising 1,534 question-SQL pairs across diverse relational databases). Due to computational constraints and API rate limits during academic development, the empirical evaluation was conducted on a curated 21-question analytical development benchmark and a 70-question held-out paraphrase suite evaluated against an e-commerce relational schema. While this suite stress-tests multi-table joins, casing traps, complex aggregations, and subqueries, it does not encompass the full cross-domain variance, dirty data distributions, or scale of the BIRD benchmark.

2. **Homogeneous All-Groq Configuration Tested:**  
   Although a modular Model Abstraction Layer was engineered to interface with multiple providers (Groq, Google Gemini, Ollama, OpenAI, Anthropic), the primary systematic evaluation was conducted exclusively using a homogeneous **All-Groq** configuration with exact endpoint model IDs (`openai/gpt-oss-20b` for schema linking, `qwen/qwen3.8-27b` for planning, and `openai/gpt-oss-120b` for SQL generation and validation). Preliminary trials with heterogeneous hybrid configurations (such as routing validation to Gemini 1.5 Pro) introduced substantial network latency (11.55s avg) and parsing discrepancies that degraded coordination efficiency, leaving heterogeneous routing optimization as a focus for future study.

3. **Evolution of Core Contribution (Heterogeneous Routing to AER):**  
   The original proposal anticipated heterogeneous model routing as the primary research contribution. Model heterogeneity across agent roles was not evaluated systematically; preliminary trials primarily highlighted network latency and coordination overhead rather than clear accuracy advantages. During implementation, the project focus shifted to **Analyst Experience Replay (AER)**—a memory-augmented few-shot component that stores validated question-SQL pairs and retrieves them for new queries to mitigate recurring failure modes and enable dynamic in-context grounding from past successful executions.

4. **Prompt Tuning & Held-Out Generalization:**  
   On the held-out set, the baseline scored 62.9% and the paced pipeline 68.6%. The difference is within statistical uncertainty. The 90.5% development-set figure was obtained on the questions used to design the prompts, so it likely overstates generalization.

5. **Run-to-Run Variance & Throttling Sensitivity:**  
   Across repetitions with fixed sampling temperature ($T=0.0$), recorded pipeline accuracy varied from 22.9% to 40.0% (a 17.1% spread), likely driven by fluctuating numbers of aborted queries (21 to 29 aborts per run) caused by cloud API rate-limiting under rapid multi-agent transitions, combined with small sample size (35 queries). When cloud APIs are throttled unevenly across runs, multi-agent pipelines that make 3–5 calls per query exhibit substantial run-to-run variance unless aggressive inter-agent sleep pacing and backoff are enforced.

6. **Evaluation Flaws in the Unpaced Runs:**  
   Aborted queries were recorded with empty SQL. One question (`test_30`) was marked correct with no SQL in every run, because an empty result matched an empty gold result. This inflated those accuracy figures by up to one question per run.

---

## 7. Conclusion and Future Work

This project investigates multi-agent decomposition for natural-language database analytics. By structuring the problem into four collaborating agents with token/n-gram schema linking, bounded self-correcting feedback loops, and an Analyst Experience Replay memory component, the system achieves robust execution accuracy on complex multi-table joins within its development distribution (90.5%, 19/21), while empirical held-out benchmarking reveals the critical challenges of out-of-distribution generalization, evaluation matrix shape sensitivity, and cloud API rate constraints.

**Future Work:**
1. **BIRD Benchmark Evaluation:** Scaling the automated evaluation harness to the full BIRD and Spider 2.0 benchmarks across diverse real-world domains.
2. **Dense Enterprise Embeddings:** Expanding schema linking and AER from token/character hashing to full dense embedding models (e.g. pgvector with sentence-transformers).
3. **Distributed Task Workers:** Deploying the containerized Celery and Redis worker pipeline (staged in `tasks/worker.py`) for enterprise-scale background batch processing.
4. **Local Fine-Tuned Models:** Integrating local fine-tuned 7B models (such as Qwen2.5-Coder-7B) via Ollama for zero-cost, private on-premise deployment.
5. **Interactive Clarification:** Adding interactive agent clarification when natural-language queries exhibit semantic ambiguity.

---

## References

1. Li, J., et al. (2023). *Can LLM Already Serve as A Database Interface? A Big Bench for Large-Scale Database Grounded Text-to-SQLs (BIRD)*. arXiv:2305.03111.
2. Lei, F., et al. (2024). *Spider 2.0: Evaluating Language Models on Real-World Enterprise Text-to-SQL Workflows*. arXiv:2411.07763.
3. Wang, B., et al. (2025). *MAC-SQL: A Multi-Agent Collaborative Framework for Text-to-SQL*. COLING 2025.
4. Wang, B., et al. (2024). *MAG-SQL: Multi-Agent Generative Approach with Soft Schema Linking and Iterative Sub-SQL Refinement*. arXiv:2408.07930.
5. Pourreza, M., et al. (2024). *CHASE-SQL: Multi-Path Reasoning and Preference Optimized Candidate Selection in Text-to-SQL*. arXiv:2410.01943.
6. Cen, J., et al. (2025). *SQLFixAgent: Towards Semantic-Accurate Text-to-SQL Parsing via Consistency-Enhanced Multi-Agent Collaboration*. AAAI 2025.
7. Li, H., et al. (2024). *CodeS: Towards Building Open-source Language Models for Text-to-SQL*. ACM SIGMOD.
8. BASE-SQL (2025). *A Powerful Open Source Text-to-SQL Baseline Approach*. arXiv:2502.10739.
9. Think2SQL (2025). *Reinforce LLM Reasoning Capabilities for Text2SQL*. arXiv:2504.15077.
10. The Dawn of Natural Language to SQL: Are We Fully Ready? (2024). *Proceedings of the VLDB Endowment*.
