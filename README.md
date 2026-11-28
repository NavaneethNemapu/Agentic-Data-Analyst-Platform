# Agentic AI Data Analyst Assistant

### A Multi-Agent Architecture for Enterprise Natural-Language Database Analytics

[![Python Version](https://img.shields.io/badge/Python-3.11%2B-blue.svg)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.110%2B-009688.svg)](https://fastapi.tiangolo.com/)
[![React](https://img.shields.io/badge/React-19.0-61DAFB.svg)](https://react.dev/)
[![License](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![SQL Dialects](<https://img.shields.io/badge/Dialects-PostgreSQL%20%7C%20MySQL%20%7C%20SQLite-orange.svg>)](#supported-database-engines)

---

## Executive Summary

Extracting actionable business intelligence from enterprise relational databases (RDBMS) historically requires deep SQL expertise. While monolithic Large Language Models (LLMs) can generate elementary SQL, empirical benchmarks show they frequently struggle on complex production schemas due to context window saturation, multi-table join ambiguities, dialect mismatches, and silent semantic inaccuracies (such as case-sensitivity traps returning empty result sets).

The **Agentic AI Data Analyst Assistant** addresses these failure modes through an end-to-end **multi-agent pipeline architecture**. By decomposing the text-to-SQL task across four specialized autonomous agents with a bounded self-correcting perceive-act-observe-adjust feedback loop and memory-augmented retrieval, the system was evaluated across development and held-out benchmark suites:

* **Decomposed Architecture & Self-Correction:** The pipeline segregates schema pruning, query decomposition, dialect-accurate SQL synthesis, and execution validation into distinct autonomous roles with up to 3 bounded self-healing iterations upon database exception.
* **Development Suite Performance (21 Questions):** On the development benchmark used during prompt and guardrail engineering, the multi-agent system achieved **90.5% (19/21)** execution accuracy and a **100.0% (21/21)** final Valid SQL Rate (VSR), outperforming both the `openai/gpt-oss-20b` baseline (**52.4% [11/21]**, 1.52s) and the like-for-like `openai/gpt-oss-120b` baseline (**71.4% [15/21]**, 1.60s).
* **Held-Out Generalization (35 questions):** The like-for-like monolithic baseline (`openai/gpt-oss-120b`) scored 62.9% (22/35) with 0 aborts (1.68s latency). The earlier unpaced pipeline runs (28.6%-31.4%) are invalid, because 21-29 of 35 queries per run were aborted by HTTP 429 rate limits. In one paced diagnostic run (AER off), the pipeline scored 68.6% (24/35, 95% CI [52.0%, 81.4%]) with 6 aborts counted as failures, statistically indistinguishable from the baseline’s 62.9% (CI [46.3%, 76.8%]) at n=35, but with a large latency cost (about 96s per query) due to cloud rate-limit backoff queues.
* **Analyst Experience Replay (AER):** Implemented and integrated into the pipeline. Its effect could not be reliably measured, because the evaluation runs were dominated by API rate-limit aborts. The results are inconclusive, and a clean evaluation is future work.

---

## Theoretical Foundation & Problem Formulation

### The Failure Modes of Monolithic Single-Shot Text-to-SQL

When a single LLM is prompted with `(User Question + Database Schema) -> SQL`, four systemic vulnerabilities emerge:

1. **Context Overflow & Schema Noise:** Real-world schemas contain hundreds of tables and thousands of columns. Passing the entire DDL overwhelms model attention, causing hallucinated column references.
2. **Join Path Ambiguity:** Queries spanning 3 to 5 relational tables require navigating foreign key dependencies. Single-shot prompts regularly drop intermediate linking tables or invert join orders.
3. **Dialect & Case Sensitivity Traps:** In engines like SQLite or binary-collation PostgreSQL, string filters default to case-sensitive matching (e.g., `WHERE status = 'completed'` yields 0 rows when rows contain `'Completed'`). Single-shot models silently return empty tables without detecting that an error occurred.
4. **Lack of Self-Correction:** When a syntax error or execution exception occurs at runtime, monolithic systems terminate with an error rather than inspecting the trace and self-healing.

### The Multi-Agent Hypothesis

> *Analytical reliability in text-to-SQL does not require exponentially larger foundation models; it requires **systemic decomposition**—segregating retrieval, planning, dialect generation, and validation into autonomous roles with execution feedback and memory recall.*

---

## Backend System Architecture

The core of the platform is an asynchronous, stateful orchestration pipeline governed by the `WorkflowStateMachine` in `app/services/pipeline.py`.

```mermaid
flowchart TD
    classDef client fill:#e0f2fe,stroke:#0284c7,stroke-width:2px,color:#0f172a;
    classDef agent fill:#fef3c7,stroke:#d97706,stroke-width:2px,color:#0f172a;
    classDef mem fill:#dcfce7,stroke:#16a34a,stroke-width:2px,color:#0f172a;
    classDef db fill:#f1f5f9,stroke:#475569,stroke-width:2px,color:#0f172a;
    classDef loop fill:#fee2e2,stroke:#dc2626,stroke-width:2px,color:#0f172a;

    UserQ["User Analytical Query\n(Natural Language)"]:::client --> Router{"Query Intent\nClassifier"}
  
    Router -->|"General Inquiry / Greeting"| DirectAns["Direct Conversational\nAnalyst Response"]:::agent
    Router -->|"Data Analytical Inquiry"| SchemaLinker["1. Schema Linker Agent\n(Token & Character N-Gram Retrieval + Schema Pruning)"]:::agent

    FullDDL[("Target Database Schema\n(Catalog & Metadata)")]:::db -.-> SchemaLinker
    SchemaLinker -->|"Pruned Schema Subgraph\n(Relevant Tables & Columns)"| QueryPlanner["2. Query Planner Agent\n(Deconstructs Multi-Step Subgoals)"]:::agent

    QueryPlanner -->|"Structured Analytical Steps"| SQLGen["3. SQL Generator Agent\n(Dialect Engine + Case Normalization)"]:::agent

    ExpBank[("Analyst Experience Replay\n(AER Memory Store)")]:::mem <-->|"Exemplar Recall\n(Cosine Similarity >= 0.35)"| SQLGen

    SQLGen -->|"Synthesized Candidate SQL"| SandboxedDB[("Sandboxed Database Execution\n(Read-Only Mode / Lexical & AST Guard)")]:::db

    SandboxedDB -->|"Raw Result Rows / Error Trace"| Validator{"4. Validator Agent\n(Semantic Result Verifier)"}:::agent

    Validator -->|"Database Syntax Error\nor Empty Filter Failure"| RetryGate{"Retry Limit\n(Max 3 Attempts)"}:::loop
    RetryGate -->|"Under Budget"| SelfHealing["SQL Generator Self-Correction\n(correct_sql with Runtime Trace)"]:::loop
    SelfHealing --> SandboxedDB
    RetryGate -->|"Exhausted"| FallbackErr["Graceful Analytical\nFailure Traceback"]:::loop

    Validator -->|"Verified Valid Insight"| FinalSynthesis["Analytical Synthesis Engine\n(Business Takeaways + Chart Recommendation)"]:::agent

    FinalSynthesis -.->|"Record Golden Query (Question, SQL)"| ExpBank
    FinalSynthesis --> ResultStream["WebSocket Progress Stream +\nVerified Payload to Frontend Client"]:::client
```

---

## Detailed Agent Decomposition

### 1. Schema Linker Agent (`app/agents/schema_linker.py`)

* **Objective:** Solve context window saturation and schema noise by isolating only the sub-schema necessary for the query.
* **Mechanism:**
  * Extracts structural table definitions and column comments from the connected database catalog.
  * Implements character n-gram and token vector representations with cosine similarity over table definitions.
  * Computes cosine similarity between user queries, conversational history, and database tables.
  * Prunes relational schemas down to the subset of tables relevant to the query to reduce prompt context size and prevent join ambiguity.

### 2. Query Planner Agent (`app/agents/query_planner.py`)

* **Objective:** Deconstruct complex, multi-layered business inquiries into a structured logical sequence of sub-operations.
* **Mechanism:**
  * Analyzes dependencies across analytical sub-goals (e.g., *Identify top-spending customers* $\rightarrow$ *Join with order history* $\rightarrow$ *Calculate month-over-month growth rate*).
  * Prevents premature SQL fragmentation, distinguishing queries that can be resolved in a single cohesive SQL query with Common Table Expressions (CTEs) or window functions versus queries requiring iterative context.

### 3. SQL Generator Agent (`app/agents/sql_generator.py`)

* **Objective:** Produce syntactically pristine, dialect-compliant SQL code.
* **Dialect Awareness:** Dynamically adjusts generation rules based on the connected engine:
  * **SQLite:** String concatenation with `||`, `strftime()` for datetime math, scalar date handling.
  * **PostgreSQL:** Explicit typing, `INTERVAL` arithmetic, `DATE_TRUNC()`, standard ANSI joins.
  * **MySQL / MariaDB:** Backtick identifiers, `DATE_ADD()`, `DATE_SUB()`, `IFNULL()`.
* **Guardrails & Best Practices Enforced:**
  * **Case-Insensitive String Filtering:** Enforces `LOWER(column) = 'value'` or `ILIKE` to eliminate zero-row casing traps.
  * **Numeric Precision:** Wraps computed ratios and currency in `ROUND(..., 2)`.
  * **Human-Readable Projection:** Always projects descriptive attributes (`name`, `category_name`, `email`) alongside numeric metrics instead of raw surrogate primary keys.
  * **Self-Healing Loop (`correct_sql`):** When execution errors or validator objections occur, the agent ingests the failing SQL, database exception trace, and original question to synthesize a corrected query.

### 4. Validator & Senior Analyst Agent (`app/agents/validator.py`)

* **Objective:** Eliminate silent semantic inaccuracies and translate raw tabular data into executive business intelligence.
* **Mechanism:**
  * **Semantic Sanity Checking:** Verifies row counts, column data types, and logical boundaries against the original user prompt.
  * **Zero-Row Trap Interception:** If a query executes without error but returns 0 rows on a populated database, the validator flags a filter mismatch and feeds it back to the self-healing loop for case-insensitive relaxation.
  * **Insight Synthesis:** Generates high-level executive summaries, explains key performance indicators (KPIs), identifies top contributors, and flags anomalies.
  * **Visual Chart Recommendation:** Recommends the optimal data visualization format (`bar`, `line`, `pie`, or `table`) based on dimensionality:
    * Categorical comparison $\rightarrow$ `bar`
    * Time-series trend $\rightarrow$ `line`
    * Proportional distribution $\rightarrow$ `pie`
    * Multi-dimensional records $\rightarrow$ `table`

---

## Architectural Component: Analyst Experience Replay (AER)

Conventional multi-agent Text-to-SQL frameworks (such as MAC-SQL and MAG-SQL) are **stateless across query sessions**—they evaluate every analytical question from scratch, repeatedly vulnerable to known schema edge cases and unable to benefit from prior successful executions.

This project implements **Analyst Experience Replay (AER)**: a memory-augmented few-shot component that stores validated (plausibility-checked) question-SQL pairs and retrieves them for new queries. It builds on dynamic few-shot selection, and this project integrates it within a multi-agent pipeline (its quantitative evaluation was inconclusive due to API rate-limit aborts):

```
+-----------------------------------------------------------------------------------------+
|                       Analyst Experience Replay (AER) Architecture                       |
+-----------------------------------------------------------------------------------------+

 [Incoming Natural Language Query]
                 |
                 v
   [Token & Character N-Gram Vectorizer]
                 |
                 v
    (Query Vector Q_vec)
                 |
                 v
+----------------------------------+          Cosine Similarity Score
|    Experience Memory Store       |      sim(Q_vec, E_vec) = (Q . E) / (||Q|| * ||E||)
|  - Validated Experience Tuples:  | -----------------------------------------------------> Threshold tau >= 0.35
|    (Question, Validated SQL)     |
+----------------------------------+
                 |
                 | (If sim >= 0.35: Recall Top-K Validated Exemplars)
                 v
+----------------------------------------------------+
|               SQL Generator Agent                  |
|  - Prompt Injected with Validated Exemplars        | ===> Heuristic Confidence Tiers:
|  - In-Context Grounding on Past Successful Patterns|      - Memory Hit: 0.96
+----------------------------------------------------+      - Validated 1st Attempt: 0.91
                 |                                          - Healed Execution: 0.82
                 v
   [Execution & Plausibility Validation]
                 |
                 | (Upon Successful Runtime Validation)
                 v
[Dynamically Index New (Question, Validated SQL) Tuple into Experience Bank]
```

### Key Technical Aspects of AER:

1. **Dynamic Few-Shot Grounding:** Incoming queries compute cosine similarity against stored validated experiences using character n-gram and token vectors. Exemplars exceeding threshold $\tau = 0.35$ are injected into the prompt as few-shot exemplars, intended to reduce hallucinations for recurring query patterns without requiring model fine-tuning.
2. **Autonomous Knowledge Compounding:** As users interact with the system, plausibility-validated query-SQL pairs are stored automatically, allowing the platform to accumulate domain patterns.
3. **Heuristic Confidence Tiers (0.96 / 0.91 / 0.82):** Returns a rule-based reliability tier metric $C \in [0.0, 1.0]$:
   * **0.96:** Retrieved from validated Analyst Experience Memory (exemplar match).
   * **0.91:** Executed and validated on the initial attempt without retries.
   * **0.82:** Executed successfully after autonomous self-healing retries.

---

## Pluggable Multi-Model Routing Layer

The architecture decouples the agent orchestration logic from underlying foundation models via the Unified LLM Factory (`app/llm/`):

| Provider Class              | Primary Models Supported                             | Best Suited Agent Role         | Key Characteristic                                        |
| --------------------------- | ---------------------------------------------------- | ------------------------------ | --------------------------------------------------------- |
| **GroqProvider**      | `openai/gpt-oss-120b`, `qwen/qwen3.8-27b`        | SQL Generator, Planner, Linker | Ultra-low inference latency (~300-500 tokens/sec via LPU) |
| **GeminiProvider**    | `gemini-2.5-flash`, `gemini-1.5-pro`             | Validator & Analyst            | Massive context window, deep semantic reasoning           |
| **SambaNovaProvider** | `Meta-Llama-3.1-70B-Instruct`, `Qwen2.5-72B`     | SQL Generator                  | High-throughput data-center inference                     |
| **OllamaProvider**    | `qwen2.5-coder:7b`, `llama3:8b`, `deepseek-r1` | All Agents                     | Fully offline, privacy-compliant, zero API cost           |
| **OpenAIProvider**    | `gpt-4o`, `gpt-4o-mini`, `o1-mini`             | Query Planner, Validator       | Complex multi-step reasoning and decomposition            |
| **AnthropicProvider** | `claude-3-5-sonnet`, `claude-3-haiku`            | SQL Generator, Query Planner   | Syntactic code generation capabilities                    |

Each agent's provider and model can be dynamically assigned at runtime without restarting the server.

---

## Asynchronous Task Infrastructure (Celery & Redis)

For high-concurrency environments, long-running analytical queries can execute asynchronously outside the web event loop:
* **Background Task (`backend/tasks/tasks.py`):** Defines `execute_query_async`, instantiating the `WorkflowStateMachine` within an asynchronous event loop and returning structured analysis payloads.
* **Celery Configuration (`backend/tasks/worker.py`):** Connects to Redis 7 as broker and result backend with JSON serialization, UTC timezone enforcement, and a 300-second execution time limit.
* **Endpoints (`app/api/endpoints/query.py`):** Exposes `POST /api/query/async` to enqueue background query jobs alongside synchronous REST (`POST /api/query/`) and real-time WebSocket progress streams (`ws://.../api/query/ws`).

---

## Security & Execution Sandboxing

Allowing arbitrary SQL generation against production databases presents severe security risks. The platform implements multi-tiered security defense-in-depth:

```
[Candidate SQL Query]
         |
         v
+--------------------------------------------------------------+
| Tier 1: Keyword-Based Lexical Filtering & sqlglot AST Parsing|
| Inspects syntax tree and filters destructive statements:     |
| DROP, DELETE, UPDATE, ALTER, INSERT, TRUNCATE, PRAGMA, GRANT |
+--------------------------------------------------------------+
         | (Pass)
         v
+--------------------------------------------------------------+
| Tier 2: Connection-Level Read-Only Isolation                 |
| - SQLite: sqlite3.connect("file:target.db?mode=ro", uri=True)|
| - PostgreSQL / MySQL: Session set to TRANSACTION READ ONLY   |
+--------------------------------------------------------------+
         | (Pass)
         v
+--------------------------------------------------------------+
| Tier 3: Query Execution Timeout & Bounded Row Limiting       |
| Enforces hard execution timeouts and row limits (LIMIT 1000) |
| to prevent denial-of-service (DoS) via Cartesian products    |
+--------------------------------------------------------------+
```

---

## Experimental Evaluation & Benchmark Results

### Evaluation Benchmark Dataset

An evaluation suite consisting of **21 complex analytical questions** was established across four standardized difficulty tiers, modeled after analytical query patterns:

* **Easy (6 Questions):** Single-table aggregations, basic column projections, and simple conditions.
* **Medium (8 Questions):** Multi-table inner joins, `GROUP BY` aggregations, date-based filtering, and category rankings.
* **Hard (5 Questions):** 3-to-4 table relational joins, profit margin arithmetic, case-sensitive text matching, `HAVING` filters, and unplaced order outer joins.
* **Extra Hard (2 Questions):** Multi-level nested subqueries, customer retention rates, and cross-country Average Order Value (AOV) percentiles.

### Comparative Performance Metrics (Development Suite - 21 Questions)

Raw counts are reported alongside percentages across all tiers on the 21-question development suite. To ensure rigorous, like-for-like comparison, two monolithic baselines are reported: the initial smaller baseline (`openai/gpt-oss-20b`) and the primary foundation model (`openai/gpt-oss-120b`) used by the pipeline's SQL Generator:

| Metric                                    | Monolithic Baseline (`openai/gpt-oss-20b`) | Monolithic Baseline (`openai/gpt-oss-120b` - Like-for-Like) | Multi-Agent Pipeline (All-Groq) | Pipeline vs 120B Difference |
| ----------------------------------------- | :------------------------------------------: | :-----------------------------------------------------------: | :-----------------------------: | :-------------------------: |
| **Overall Execution Accuracy (EX)** |                52.4% (11/21)                |                         71.4% (15/21)                         |     **90.5% (19/21)**     |    **+19.1% Abs.**    |
| **Valid SQL Rate (VSR)**            |                85.7% (18/21)                |                         90.5% (19/21)                         |    **100.0% (21/21)**    |    **+9.5% Abs.**    |
| **Easy Tier Accuracy (6 Qs)**       |                 100.0% (6/6)                 |                         100.0% (6/6)                         |     **100.0% (6/6)**     |           Parity           |
| **Medium Tier Accuracy (8 Qs)**     |                 50.0% (4/8)                 |                          75.0% (6/8)                          |     **100.0% (8/8)**     |    **+25.0% Abs.**    |
| **Hard Tier Accuracy (5 Qs)**       |                 20.0% (1/5)                 |                          60.0% (3/5)                          |      **80.0% (4/5)**      |    **+20.0% Abs.**    |
| **Extra Hard Tier Accuracy (2 Qs)** |                  0.0% (0/2)                  |                          0.0% (0/2)                          |      **50.0% (1/2)**      |    **+50.0% Abs.**    |
| **Zero-Row Silent Failure Rate**    |                 14.3% (3/21)                 |                          9.5% (2/21)                          |      **4.8% (1/21)**      |    **-4.7% Abs.**    |
| **Average End-to-End Latency**      |                    1.52s                    |                             1.60s                             |              6.99s              | +5.39s (Verification cost) |
| **Self-Healing Retries Triggered**  |            0 (No self-correction)            |                    0 (No self-correction)                    |   3 Retries across 2 Queries*   |     Self-Healing Active     |

---

## Error Taxonomy & Failure Mode Analysis

Every failure observed during benchmarking was cataloged into an error taxonomy to evaluate failure modes and mitigations.

*(Note: Errors in the taxonomy below are counted before self-correction. For the multi-agent pipeline, exactly 2 queries encountered initial failures: 1 database execution error which required 2 retry iterations to resolve, and 1 empty-result casing trap which required 1 retry iteration, totaling 3 automatic self-healing retries across 2 queries and yielding a final 100.0% (21/21) Valid SQL Rate upon execution.)*

```
                  Text-to-SQL Failure Mode Taxonomy
                                  │
         ┌────────────────────────┼────────────────────────┐
         │                        │                        │
         ▼                        ▼                        ▼
 1. Empty Results         2. Database Execution    3. Join / Filter Path
 (Casing/Filter Trap)     Errors (Syntax/Collation) Ambiguity
         │                        │                        │
         ├─ Single Baseline: 3/21 ├─ Single Baseline: 3/21 ├─ Single Baseline: 2/21
         └─ Multi-Agent: 1/21     └─ Multi-Agent: 1/21*    └─ Multi-Agent: 0/21
         (Fixed by LOWER() rule   (*Fixed on retry by self-(Fixed by Schema Linker
          & validator feedback)    healing feedback loop)   token/n-gram index)
```

| Error Category                                  | Single-Shot Count | Multi-Agent Count *(before self-correction)* | Root Cause Analysis & Agentic Resolution                                                                                                                                                                                                                                 |
| ----------------------------------------------- | :---------------: | :--------------------------------------------: | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| **Empty Result (Filter Mismatch)**        |     3 (3/21)     |                    1 (1/21)                    | SQLite and binary collation databases enforce case-sensitive string matching. Single-shot models generated `status = 'completed'` while database records contained `'Completed'`. Resolved by agent rule enforcing `LOWER()` and validator zero-row feedback loop. |
| **Database Execution Error**              |     3 (3/21)     |                   1 (1/21)*                   | Unqualified ambiguous column names and missing columns in `GROUP BY` clauses. *Repaired upon retry by feeding database exception trace back to `correct_sql()` (yielding 21/21 valid on completion).*                                                              |
| **Incorrect Join / Schema Hallucination** |     2 (2/21)     |                    0 (0/21)                    | The single-shot model omitted intermediate bridge tables (e.g., attempting to join `customers` directly to `products` without `orders` and `order_items`). Resolved by the Schema Linker's token and character n-gram vector retrieval.                          |
| **Aggregation / Value Mismatch**          |     2 (2/21)     |                    0 (0/21)                    | Unrounded floats and incorrect sorting criteria. Resolved by SQL Generator explicit business logic constraints.                                                                                                                                                          |

---

## Empirical Evaluation of Analyst Experience Replay (AER)

> **Methodological Note:** These results come from unpaced runs in which most queries were aborted by rate limits (see Failure Analysis). They are reported as a record of the failed experiment and must not be read as evidence for or against AER.

To evaluate the impact of the memory-augmented few-shot component on unseen queries, an experiment was conducted on an expanded **70-question dataset**:

* **35 Training Queries:** Used strictly to populate the warm experience memory store.
* **35 Held-Out Test Queries:** Evaluated across all experimental conditions (featuring paraphrased questions, altered filter literals, and alternate syntactic forms). Crucially, no test question's exact phrasing or ground-truth SQL was ever seeded in the memory bank.

### Experimental Protocol & Conditions (Fixed Temperature $T = 0.0$, 3 Repetitions Each):

1. **Condition 1 (AER Off):** Multi-agent pipeline with memory retrieval disabled (0 exemplars).
2. **Condition 2 (AER On - Cold Start):** Pipeline initialized with an empty bank, accumulating memory dynamically only as queries succeed during the test sequence.
3. **Condition 3 (AER On - Warm Bank):** Pipeline with memory bank pre-seeded with the 35 training question-SQL pairs (evaluated at default similarity threshold $\tau = 0.35$).

### Quantitative Experimental Results (Unpaced Failed Experiment Record)

| Condition                   |     Rep 1     |    Rep 2    |     Rep 3     |  Mean Accuracy (Counts)  | Pooled 95% Wilson CI | Avg Latency | Memory Hits (Rate)* |   Aborted Queries (HTTP 429)   |
| --------------------------- | :-----------: | :----------: | :-----------: | :-----------------------: | :------------------: | :---------: | :-----------------: | :-----------------------------: |
| **1. AER Off**        | 37.1% (13/35) | 25.7% (9/35) | 22.9% (8/35) | **28.6% (10.0/35)** |    [20.8%, 37.8%]    |    4.28s    |     0/35 (0.0%)     | 22–27 / 35 (Cloud rate limits) |
| **2. AER Cold Start** | 14.3% (5/35) | 20.0% (7/35) | 22.9% (8/35) | **19.1% (6.7/35)** |    [12.7%, 27.6%]    |    3.55s    |    2.0/35 (5.7%)    | 24–28 / 35 (Cloud rate limits) |
| **3. AER Warm Bank**  | 34.3% (12/35) | 20.0% (7/35) | 40.0% (14/35) | **31.4% (11.0/35)** |    [23.3%, 40.8%]    |    4.79s    |  10.0/35 (28.6%)*  | 21–26 / 35 (Cloud rate limits) |

*\*Note on Memory Hit Rates: In the end-to-end experimental run above, the recorded 10.0/35 (28.6%) hit rate reflects queries that reached and completed execution without triggering cloud API rate-limit aborts.*

### Discussion & Empirical Failure Analysis

1. **Inconclusive Evaluation on Held-Out Paraphrases:**In this unpaced experiment, a warm AER bank showed an unpaced accuracy of **28.6% [10.0/35] vs. 31.4% [11.0/35]** (overlapping 95% Wilson confidence intervals: [20.8%, 37.8%] vs. [23.3%, 40.8%]). Individual repetition accuracy at fixed temperature ($T = 0.0$) varied from 22.9% to 40.0%—a variance wider than the 2.8% observed difference. Because the evaluation runs were dominated by API rate-limit aborts and the same 35 queries were evaluated across three repetitions, treating pooled trials as independent underestimates real-world uncertainty.
2. **Cold-Start Performance & Sampling Variance:**Cold-start accuracy (**19.1%, 6.7/35**) was lower than AER-off (**28.6%, 10.0/35**), but with overlapping Wilson confidence intervals ([12.7%, 27.6%] vs. [20.8%, 37.8%]) and only ~2 memory hits per run, the difference is within run-to-run sampling variance. We hypothesize that plausibility-only validation (which checks non-empty rows and syntax rather than semantic ground truth) could allow flawed queries to be stored and reused, but this experiment did not isolate or prove that mechanism as the primary driver of degradation.
3. **In-Depth Failure Analysis on Held-Out Queries (Viva Material):**Detailed inspection of execution traces on the 35 held-out questions revealed several factors:

   * **Infrastructure Throttling & API Rate-Limit Aborts (Primary Factor):** Multi-agent pipelines execute 3 to 5 LLM calls per query (Schema Linker, Query Planner, SQL Generator, Validator, plus self-healing retries). Under unpaced execution on free-tier cloud APIs, 21–29 queries per repetition encountered HTTP 429 rate limit exceptions during rapid agent transitions (140+ calls in rapid succession). The initial benchmark harness recorded unhandled rate limits as `generated_sql = ""` (empty string), leading to recorded execution failures. In contrast, the monolithic baseline made exactly 1 call per query and experienced 0 aborts.
   * **Shape & Projection Column-Count Mismatches (Evaluation Artifact):** For completed queries, several "failures" were semantically identical answers that differed only in projection shape. For example, in `test_16` ("Show the full name of the buyer who created the very earliest order..."), the agent followed the system prompt rule to project human-readable labels (`c.first_name || ' ' || c.last_name AS full_name, o.order_date`), producing 2 columns (`'First29 Last29'`, `'2026-07-01'`). The benchmark ground-truth SQL projected 3 separate columns (`c.first_name, c.last_name, o.order_date`). The strict evaluator rejected the result due to column-count mismatch (`3 != 2`), despite identifying the exact same database record. A similar artifact occurred in `test_26`. Relaxing the evaluation harness to use semantic token matching resolves these false rejections (and was applied in the paced run).
   * **Semantic Granularity Ambiguity:** In `test_20` ("Find the average order item quantity for orders currently marked as Pending"), the agent computed the line-item average (`AVG(oi.quantity)` = 2.1), whereas ground truth computed the order-level sum average (`AVG(SUM(quantity))` = 4.54).
   * **Diagnostic Verification of Rate-Limit Throttling:** In a controlled paced run (AER off, single run, n=35, recorded in `backend/eval/small_aer_rerun.json`), with 1.0s inter-agent pacing and exponential backoff and aborts reduced from ~25 to 6, the pipeline scored 68.6% (24/35, 95% CI [52.0%, 81.4%]). As a diagnostic note, on queries that completed execution (excluding the 6 aborted queries), accuracy was 82.8% (24/29). However, this came at a steep latency penalty (average 95.96s per query) due to cloud tokens-per-minute (TPM) rate limit backoff queues on `qwen/qwen3.8-27b`, demonstrating the practical throughput constraint of multi-agent orchestration on free-tier cloud endpoints.
4. **Comparison to Monolithic Baseline:**
   On the held-out set, the baseline scored 62.9% and the paced pipeline 68.6%. The difference is within statistical uncertainty. The 90.5% development-set figure was obtained on the questions used to design the prompts, so it likely overstates generalization.

---

## Limitations and Deviations from Proposal

While the multi-agent architecture demonstrated advantages on the initial development suite, empirical benchmarking reveals critical scope adjustments, generalization boundaries, and limitations relative to the proposal:

1. **Benchmark Scale & Synthetic Database (vs. BIRD Development Benchmark):**The initial project proposal outlined evaluation on the BIRD development benchmark (comprising 1,534 question-SQL pairs across diverse relational databases). Due to computational constraints and API rate limits during academic development, the empirical evaluation was conducted on a curated 21-question analytical development benchmark and a 70-question held-out paraphrase suite evaluated against an e-commerce relational schema. While this suite stress-tests multi-table joins, casing traps, complex aggregations, and subqueries, it does not encompass the full cross-domain variance, dirty data distributions, or scale of the BIRD benchmark.
2. **Homogeneous All-Groq Configuration Tested:**Although a modular Model Abstraction Layer was engineered to interface with multiple providers (Groq, Google Gemini, Ollama, OpenAI, Anthropic), the primary systematic evaluation was conducted exclusively using a homogeneous **All-Groq** configuration with exact endpoint model IDs (`openai/gpt-oss-20b` for schema linking, `qwen/qwen3.8-27b` for planning, and `openai/gpt-oss-120b` for SQL generation and validation). Preliminary trials with heterogeneous hybrid configurations (such as routing validation to Gemini 1.5 Pro) introduced substantial network latency (11.55s avg) and parsing discrepancies that degraded coordination efficiency, leaving heterogeneous routing optimization as a focus for future study.
3. **Evolution of Core Contribution (Heterogeneous Routing to AER):**The original proposal anticipated heterogeneous model routing as the primary research contribution. Model heterogeneity across agent roles was not evaluated systematically; preliminary trials primarily highlighted network latency and coordination overhead rather than clear accuracy advantages. During implementation, the project focus shifted to **Analyst Experience Replay (AER)**—a memory-augmented few-shot component that stores validated question-SQL pairs and retrieves them for new queries to mitigate recurring failure modes and enable dynamic in-context grounding from past successful executions.
4. **Prompt Tuning & Held-Out Generalization:**On the held-out set, the baseline scored 62.9% and the paced pipeline 68.6%. The difference is within statistical uncertainty. The 90.5% development-set figure was obtained on the questions used to design the prompts, so it likely overstates generalization.
5. **Run-to-Run Variance & Throttling Sensitivity:**Across repetitions with fixed sampling temperature ($T=0.0$), recorded pipeline accuracy varied from 22.9% to 40.0% (a 17.1% spread), likely driven by fluctuating numbers of aborted queries (21 to 29 aborts per run) caused by cloud API rate-limiting under rapid multi-agent transitions, combined with small sample size (35 queries). When cloud APIs are throttled unevenly across runs, multi-agent pipelines that make 3–5 calls per query exhibit substantial run-to-run variance unless aggressive inter-agent sleep pacing and backoff are enforced.
6. **Evaluation Flaws in the Unpaced Runs:**
   Aborted queries were recorded with empty SQL. One question (`test_30`) was marked correct with no SQL in every run, because an empty result matched an empty gold result. This inflated those accuracy figures by up to one question per run.

---

## Supported Database Engines

The platform connects dynamically to both file-based datasets and enterprise server databases without requiring code edits:

| Database Engine            | Connection Mode             | Configuration Pattern                                                         |
| -------------------------- | --------------------------- | ----------------------------------------------------------------------------- |
| **SQLite (Default)** | Local File / Web Upload     | `sqlite:///./data/target.db` or upload `.sqlite`, `.db` directly via UI |
| **CSV Datasets**     | In-Memory SQLite Ingestion  | Upload any `.csv` file via UI; auto-creates normalized relational tables    |
| **PostgreSQL**       | Live Network Server / Cloud | `postgresql://user:password@localhost:5432/my_analytics_db`                 |
| **MySQL / MariaDB**  | Live Network Server / Cloud | `mysql+pymysql://user:password@localhost:3306/my_analytics_db`              |

---

## Presentation & Client Layer (Overview)

While the project's primary academic evaluation resides in backend agent coordination and evaluation, a lightweight modern frontend was built to demonstrate operational capabilities:

* **Interactive Single-Page Application:** Built with **React 19** and **Vite**.
* **Real-Time Agent Thought Streaming:** Live WebSocket feed (`/api/query/stream`) visualizing agent transitions in real time (*Schema Linking* $\rightarrow$ *Query Planning* $\rightarrow$ *SQL Generation* $\rightarrow$ *Result Validation*).
* **Dynamic Business Intelligence Visualizations:** Client-side charting via **Recharts**, automatically rendering Bar Charts, Line Trends, Pie Distributions, or Data Tables based on the Validator's recommendation.
* **Live Database & Dataset Management:** Connect to live PostgreSQL / MySQL databases or upload custom CSV / SQLite files on-the-fly directly from the Settings dialog.

---

## Project Directory Structure

```
agentic-data-analyst/
├── backend/
│   ├── app/
│   │   ├── agents/
│   │   │   ├── schema_linker.py      # Character n-gram & token schema retriever & pruner
│   │   │   ├── query_planner.py      # Multi-step analytical decomposer
│   │   │   ├── sql_generator.py      # Dialect-accurate SQL generation & self-correction
│   │   │   └── validator.py          # Result verification & business insight synthesis
│   │   ├── api/
│   │   │   ├── query.py              # Synchronous, WebSocket, & Async endpoints
│   │   │   └── auth.py               # JWT authentication & session management
│   │   ├── core/
│   │   │   ├── config.py             # Environment settings & LLM provider configurations
│   │   │   └── security.py           # Password hashing & JWT token validation
│   │   ├── db/
│   │   │   ├── target.py             # Sandboxed SQL execution (lexical + sqlglot AST)
│   │   │   └── system_db.py          # Relational store for users, sessions, and chat history
│   │   ├── llm/
│   │   │   ├── base.py               # Abstract Base LLM Provider interface
│   │   │   ├── factory.py            # Dynamic multi-provider instantiation factory
│   │   │   ├── groq.py               # Groq LPU API client
│   │   │   ├── gemini.py             # Google Gemini API client
│   │   │   ├── sambanova.py          # SambaNova API client
│   │   │   ├── ollama.py             # Local Ollama client (offline privacy mode)
│   │   │   ├── openai.py             # OpenAI API client
│   │   │   └── anthropic.py          # Anthropic Claude API client
│   │   ├── schemas/
│   │   │   └── query.py              # Pydantic validation schemas
│   │   ├── services/
│   │   │   ├── pipeline.py           # WorkflowStateMachine orchestrator
│   │   │   └── experience_bank.py    # Analyst Experience Replay (AER) memory engine
│   │   └── main.py                   # FastAPI application root & dataset upload endpoints
│   ├── eval/
│   │   ├── aer_benchmark_dataset.json# 70-question train/test partitioned benchmark suite
│   │   ├── generate_aer_dataset.py   # Dataset builder & ground-truth database validator
│   │   ├── run_aer_experiment.py     # 3-condition empirical test harness with Wilson CIs
│   │   ├── aer_experiment_results.json# Raw per-query evaluation traces & CIs
│   │   ├── small_aer_rerun.json      # Paced diagnostic evaluation traces (AER-off, 24/35)
│   │   ├── benchmark_dataset.json    # 21-question analytical benchmark suite
│   │   ├── run_deep_benchmark.py     # Multi-agent vs monolithic comparative evaluation
│   │   └── run_eval.py               # Benchmark evaluation harness
│   ├── tasks/
│   │   ├── tasks.py                  # Celery background tasks for async query execution
│   │   └── worker.py                 # Celery app initialization with Redis broker
│   ├── tests/
│   │   ├── test_safety.py            # Unit tests for sqlglot AST & lexical blocklist
│   │   ├── test_pipeline.py          # Agent pipeline orchestration unit tests
│   │   ├── test_llm.py               # Unified LLMFactory multi-provider unit tests
│   │   ├── test_auth.py              # JWT authentication tests
│   │   └── test_main.py              # Endpoint routing tests
│   ├── seed_ecommerce_db.py          # Synthetic e-commerce database generator
│   └── Dockerfile                    # Container definition
│
├── frontend/
│   ├── src/
│   │   ├── components/
│   │   │   ├── SettingsModal.jsx     # Database connection & agent routing modal
│   │   │   ├── UserDashboard.jsx     # Personal analytics & KPI dashboard
│   │   │   └── AuthModal.jsx         # Sign-in & registration dialog
│   │   ├── App.jsx                   # Primary chat workspace & WebSocket handler
│   │   └── index.css                 # Responsive stylesheet
│   └── package.json                  # Frontend dependencies
│
├── docker-compose.yml                # Unified multi-service deployment
├── requirements.txt                  # Python dependencies
└── README.md                         # Technical documentation & project report
```

---

## Summary for Academic & Supervisory Review

| Question                                         | Architectural Answer                                                                                                                                                                                                                                                                                                                                                                              |
| ------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **What is the core contribution?**         | Decomposition of text-to-SQL into a 4-agent pipeline with bounded self-healing retries and an **Analyst Experience Replay (AER)** memory component that stores and retrieves validated query exemplars intended to reduce hallucinations.                                                                                                                                                   |
| **How does it perform vs. single LLMs?**   | On the 21-question development suite, execution accuracy increases from **52.4% (11/21)** with `gpt-oss-20b` and **71.4% (15/21)** with `gpt-oss-120b` to **90.5% (19/21)** for the multi-agent pipeline, and final Valid SQL Rate reaches **100.0% (21/21)**. On the held-out set, baseline 62.9% vs. paced pipeline 68.6%, statistically indistinguishable at n=35. |
| **Does AER actually improve performance?** | Not reliably measured; the evaluation was confounded by API aborts. Inconclusive.                                                                                                                                                                                                                                                                                                                 |
| **How is database safety ensured?**        | Multi-layered defense: Keyword-based lexical filtering and sqlglot AST parsing (blocking non-SELECT statements and DDL/DML mutations), connection-level read-only flags (`mode=ro`), and execution time limits.                                                                                                                                                                                 |
| **Can it scale to enterprise RDBMS?**      | Supports connecting to **PostgreSQL**, **MySQL**, and **SQLite**; evaluated only on a small synthetic SQLite database.                                                                                                                                                                                                                                                          |

---

## License

This project is developed as a Major Project for the Bachelor of Technology degree in Computer Science and Engineering and is licensed under the **MIT License**.
