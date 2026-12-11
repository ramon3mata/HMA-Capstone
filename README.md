# HMA AI-BOT — Capstone II

HMA AI-BOT is a capstone prototype for a human-reviewed WhatsApp support workflow. It combines an operator desktop, customer profiles, outreach review, a signed Meta webhook receiver, and a private retrieval-augmented AI service. This source copy uses test fixtures intended to be fictional and generic configuration examples. Customer-related literals identified during the privacy review were replaced with independently invented inputs. It does not include a production knowledge index.

## Project Recognition

Team B received the Best Team Award - Second Place at the FIU Fall 2026 Capstone Showcase on December 4, 2026.

## Architecture

```text
Meta webhook -> signed receiver -> customer profiles / messages
                                      |
Operator desktop -> operator backend -> private RAG -> model gateway
       |                 |
       +-- human review  +-- outreach eligibility and delivery state
```

The Electron desktop communicates with an operator backend. The backend can use a private RAG API over a Unix socket or private HTTP. The RAG service combines retrieval, customer-scoped memory and reviewed feedback with a configured chat and embedding gateway. Meta messaging uses a separately configured provider; a local Baileys bridge remains available for legacy development. Secrets must remain outside the source and desktop renderer.

## Features

- Operator-reviewed drafts, explicit sending, delivery states and duplicate-send safeguards.
- Customer profiles, bounded customer memory and multilingual English, Spanish and Portuguese interface support.
- Human-reviewed outreach candidate selection with opt-out, inactivity and cadence safeguards.
- Signed Meta webhook processing, private operator authentication, and reviewed PDF/DOCX handling.
- An isolated synthetic showcase with simulated model responses and messaging.

## Prerequisites and setup

For development use Python 3.13 and a compatible Node.js/npm installation; see the pinned Python requirements and npm lockfile. The documented prior build used Python 3.13.16, Node 24.13.0 and npm 11.6.2. From the project root:

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements-dev.txt -r apps/windows-client/requirements.txt
Set-Location apps/windows-client/webapp
$env:PUPPETEER_SKIP_DOWNLOAD='true'
npm ci
```

These installation commands need access to the package registries. Use protected environment configuration: see `apps/windows-client/.env.example` and `backend/rag-service.env.example`. Examples are not automatically loaded. Never commit real credentials, customer data, live databases or WhatsApp session state. Live Meta and AI services require separately authorized accounts, secure endpoints and infrastructure.

## Run the synthetic demo

In a development terminal at the project root:

```powershell
$env:HMA_ENV='production'
$env:VALENTINA_OPERATOR_TOKEN='synthetic-presentation-token'
.\.venv\Scripts\python scripts/sprint5_demo.py --showcase
```

In another terminal:

```powershell
Set-Location apps/windows-client/webapp
$env:HMA_ENV='production'
$env:VALENTINA_OPERATOR_TOKEN='synthetic-presentation-token'
npm run dev
```

Open `http://127.0.0.1:5173`. The demo binds locally, uses temporary synthetic data, and simulates AI and WhatsApp sends. Stop both processes with Ctrl+C. Do not point it at live services.

## Testing

With test dependencies installed, from the project root:

```powershell
$env:PYTHONPATH="$PWD\backend;$PWD\backend\tests;$PWD\apps\windows-client\backend;$PWD"
.\.venv\Scripts\python -m unittest discover -s backend/tests -v
Set-Location apps/windows-client/webapp
npm test
npm run build
npm run test:ui
```

The UI suite uses local ports 8000 and 5173; stop conflicting development servers first. Some tests use temporary local servers and mock external boundaries. Review expected failures and skips; do not interpret a test run as authorization to contact production or send messages.

### Verification of this sanitized copy

The sanitized-copy verification used isolated test data: the backend suite ran 478 tests with four skips and six expected failures; the AI-quality functional suite passed 46 tests; and the Node suite passed 26 tests. The frontend build passed and the browser/Electron suite passed 19 tests. Following subsequent fixture substitutions, targeted memory, outreach, Meta-flow, human-review and profile tests were rerun. These checks used existing local dependencies and mocks; they do not establish live WhatsApp, model or production deployment behavior. Earlier capstone integration reports described the private baseline and are not results of this sanitized copy.

## Known limitations

Meta-approved proactive messaging templates and WhatsApp voice calling are not implemented. AI output requires human review and can be incorrect. The historical corpus ingestion/index-building pipeline is not included; do not assume an arbitrary index or embedding model is compatible. Production identity, role-based access, backup/recovery, deployment supervision, security review and live-provider validation require further work. Archived customer memory is not comprehensive deletion across all stores. The synthetic demo is not a production deployment.

## Contributors and attribution

The project was developed by two capstone teams:

**Team A - customer memory and context**

- Jose Rodriguez
- Daniel Losa
- Diego Sanchez
- Andry Valdes
- Adrian Sintas

**Team B - Meta WhatsApp integration, messaging, customer profiling, proactive outreach and the Windows operator application**

- Ramon Mata - Team Lead
- Zachri Hall
- Mauro Angelini
- Camila Perez Triana

Both teams contributed to integration and testing.

**Project contacts**

- Alejandro Arrieta - Product Owner and source contributor
- Sebastian Marroquin - Technical Mentor

No contributor email addresses or private Git history are included in this copy. GitHub contributor counts reflect this fresh sanitized repository history; the list above credits the original project contributors.

## License and publication status

No new project license has been assigned. The source distribution includes dependency manifests and a lockfile; it does not include installed dependencies, compiled applications or model files. Dependencies have their own licenses, including GPL- and LGPL-family terms. Anyone distributing a built application or bundled dependencies must review the applicable source, license and notice obligations for that distribution.
