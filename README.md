# LogLens AI

**Evidence-driven incident investigation for software systems.**

LogLens AI helps developers investigate technical incidents without manually searching through fragmented logs, runbooks and technical documentation.

The platform analyzes operational evidence to identify failure patterns, surface potential root causes and provide actionable troubleshooting guidance. Investigation findings are supported by source evidence, with uncertainty communicated when the available information is insufficient.

## Live Demo

[Explore LogLens AI](https://loglens-ai-x44s.onrender.com/)

| Role | Username | Password |
|---|---|---|
| Standard User | `loglens_test` | `TestPassword123!` |

The public demo contains sample data and is intended for portfolio and recruiter evaluation. Administrative access is not publicly available.

**Note:** The demo is hosted on Render's free tier and may require additional time to start after inactivity. The deployed version may not include the latest development features described below.

## Application Preview

![LogLens AI Sign-in Interface](docs/images/loglens-login.png)

## The Problem

Investigating software failures often requires engineers to search thousands of log records, identify relationships between service failures and consult technical documentation.

Traditional keyword search can help locate individual errors, but it does not necessarily explain how failures are related or which evidence is most relevant.

LogLens brings these investigation workflows into a single platform, helping users move from fragmented operational data toward structured, evidence-backed findings.

## Core Capabilities

| Capability | Description |
|---|---|
| Incident Investigation | Identify potential root causes, affected services and relationships between failures. |
| Intelligent Log Processing | Parse, index and group related log events across structured and unstructured formats. |
| Hybrid Retrieval | Combine semantic and lexical search to retrieve relevant logs and technical documentation. |
| Investigation Orchestration | Analyze failure patterns, temporal relationships and competing explanations through multi-stage investigation workflows. |
| Evidence-Backed Guidance | Present supporting log records, relevant runbook guidance and recommended next steps. |
| Contextual Follow-ups | Explore investigation findings through natural-language questions. |
| Secure Workspaces | Manage incidents, documents and investigation history within isolated, authenticated workspaces. |
| Feedback and Analytics | Collect investigation feedback and monitor application usage. |

## How It Works

1. Upload system logs, runbooks and technical documentation.
2. Create an incident and describe the observed problem.
3. LogLens retrieves and analyzes relevant operational evidence.
4. Review potential causes, supporting evidence and troubleshooting guidance.
5. Ask follow-up questions to investigate specific findings.

### Investigation Pipeline

```mermaid
flowchart TD
    A[System Logs] --> C[Ingestion and Processing]
    B[Runbooks and Documentation] --> C
    C --> D[Structured Storage and Vector Embeddings]
    E[Incident Description or Question] --> F[Query Interpretation]
    D --> G[Hybrid Evidence Retrieval]
    F --> G
    G --> H[Multi-Stage Investigation]
    H --> I[Evidence Ranking and Grounding Checks]
    I --> J[Investigation Findings]
    J --> K[Supporting Evidence and Next Steps]
    K --> L[Contextual Follow-up]
    L --> F
```

LogLens combines retrieval-augmented generation techniques with deterministic investigation orchestration. Rather than relying entirely on a language model, the system evaluates operational evidence, ranks potential explanations and communicates uncertainty.

Local language models have also been evaluated for query interpretation and investigation assistance. Model-assisted query interpretation remains optional.

## Engineering and Performance

Development has focused on investigation quality, retrieval effectiveness, scalability and application reliability.

| Metric | Result |
|---|---|
| Evidence Recall@10 | 26% to 80% |
| Top-ranked root-cause identification | 3/26 to 20/26 scenarios |
| PostgreSQL scalability | 500,000 log records |
| Investigation latency at 500,000 records | 840 ms warm median |
| PostgreSQL backend tests | 1,726 passed |
| SQLite backend tests | 1,381 passed |
| Frontend unit tests | 156 passed |

Accuracy results are based on internally authored synthetic evaluation scenarios, not independent or real-world validation. Performance results were measured in controlled local environments.

## Technology Stack

| Layer | Technologies |
|---|---|
| Frontend | React, TypeScript, Vite, CSS |
| Backend | Python, FastAPI, REST APIs, SQLAlchemy |
| AI and Retrieval | Hybrid RAG, Sentence Transformers, Vector Embeddings, Semantic and Lexical Search |
| Investigation Engine | Deterministic Orchestration, Evidence Ranking, Grounding Checks |
| Model Evaluation | Ollama |
| Database | PostgreSQL, pgvector, SQLite |
| Authentication | JWT, Refresh Token Rotation, Workspace-Based Access Control |
| Testing | Pytest, Vitest, Playwright |
| Infrastructure | Docker, Docker Compose, Alembic |

## Security and Reliability

The application includes:

- Workspace-level data isolation and authorization.
- Email verification and password recovery.
- Refresh token rotation and session revocation.
- Secure configuration and database migrations.
- Grounding checks and prompt injection defenses.
- Automated backend, frontend and browser testing.

Investigation findings are presented as potential explanations rather than guaranteed diagnoses. The system can abstain from providing a diagnosis when supporting evidence is insufficient.

## Running Locally

<details>
<summary>Local development setup</summary>

### 1. Clone the repository

```bash
git clone https://github.com/amina-waqar/knowledgehub-ai.git
cd knowledgehub-ai
```

### 2. Create a virtual environment

Windows:

```powershell
python -m venv venv
.\venv\Scripts\Activate.ps1
```

macOS/Linux:

```bash
python3 -m venv venv
source venv/bin/activate
```

### 3. Install backend dependencies

```bash
pip install -r requirements.txt
```

### 4. Install frontend dependencies

```bash
cd frontend
npm install
```

### 5. Configure the application

Configure the backend environment variables for database access,
authentication and local development.

Create `frontend/.env.local`:

```env
VITE_API_URL=http://localhost:8000
```

### 6. Start the backend

From the project root:

```bash
python migrate.py
uvicorn main:app --reload --port 8000
```

### 7. Start the frontend

In a separate terminal:

```bash
cd frontend
npm run dev
```

### Running tests

```bash
pip install -r requirements-dev.txt
python -m pytest
```

### Production frontend build

```bash
cd frontend
npm run build
```

The compiled frontend is generated in `frontend/dist`
and can be served through FastAPI.

</details>

## Project Status

LogLens AI is under active development and is being prepared for controlled private beta testing.

The current development version has undergone automated testing, synthetic investigation evaluations, PostgreSQL scalability benchmarks and containerized deployment verification.

Independent evaluation and supervised usability testing are planned to assess investigation accuracy, usability and real-world effectiveness.

The upcoming beta is restricted to synthetic, non-confidential data.

## Author

**Amina Waqar**

Computer Science | Intelligent Systems Specialization  
University of California, Irvine

[LinkedIn](https://www.linkedin.com/in/amina-waqar/) |
[GitHub](https://github.com/waqara1-ui) |
[Portfolio](https://waqara1-ui.github.io/)
