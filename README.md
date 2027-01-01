# Nebulus Gantry

### Self-Hosted AI Chat Interface with Memory & RAG

A production-ready web application for deploying your own AI assistant. Works with any OpenAI-compatible API (TabbyAPI, Ollama, vLLM) and includes document search, long-term memory, and enterprise admin features.

Coding agents should read [AGENTS.md](AGENTS.md).

[🚀 Quick Start](#-quick-start) • [📚 Wiki](../../wiki) • [🎯 Features](#-features) • [🏗️ Architecture](#%EF%B8%8F-architecture)

[![License](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.12+-blue.svg)](https://www.python.org/downloads/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.109-009688.svg)](https://fastapi.tiangolo.com/)
[![React](https://img.shields.io/badge/React-19-61dafb.svg)](https://react.dev/)

![Gantry Chat Interface](docs/images/gantry-interface.png)

---

## ✨ Features

### 🎨 Beautiful Chat Interface

- **Selectable themes** - Gantry Dark, Light, Cyberpunk, Dracula, Nord, Monokai, Solarized Dark, Railscasts, and Grok Bot
- **Real-time streaming** - SSE-powered responses with typewriter effect
- **Markdown rendering** - Code blocks with syntax highlighting, tables, lists
- **Mobile responsive** - Collapsible sidebar, adaptive layout
- **Conversation management** - Search, pin, export, and organize chats

### 🧠 Long-Term Memory

- **Vector Search** - ChromaDB semantic search across all conversation history
- **Knowledge Graphs** - Automatic entity extraction and relationship mapping with NetworkX
- **Contextual Awareness** - Relevant history automatically injected into each response
- **Cross-conversation memory** - AI remembers context from past sessions

### 📚 Knowledge Vault (RAG)

- **Document upload** - Supports PDF, DOCX, TXT, CSV formats
- **Automatic processing** - Smart chunking (2000 chars) with overlap for context preservation
- **Semantic search** - Vector embeddings for accurate document retrieval
- **Source citations** - Responses include references to specific document chunks
- **Collection management** - Organize documents into searchable collections
- **Persistence verified** - All uploads survive container rebuilds

### 👥 Multi-User & Admin

- **Role-based authentication** - Admin and user roles with session-based auth
- **User management** - Create, update, delete users via admin dashboard
- **Model switching** - Hot-swap between LLMs without restart (TabbyAPI integration)
- **Service monitoring** - View and manage Docker container status
- **Real-time logs** - Stream logs from backend, frontend, or LLM services
- **Audit trail** - Track user actions and system events

### 🔌 Flexible Backend Support

- **LLM**: Works with any OpenAI-compatible API
  - TabbyAPI (ExLlamaV2, llama.cpp)
  - Ollama (Llama, Mistral, Qwen, etc.)
  - vLLM (production inference server)
  - LocalAI, LM Studio, text-generation-webui
- **Memory**: ChromaDB for vector embeddings and semantic search
- **Database**: SQLite by default (PostgreSQL, MySQL via SQLAlchemy)
- **Deployment**: Docker Compose with hot-reload for development

---

## 🚀 Quick Start

### Prerequisites

- **Docker & Docker Compose** (recommended path)
- **OpenAI-compatible LLM API** (TabbyAPI, Ollama, vLLM, etc.)
- **ChromaDB instance** (optional but recommended for memory features)

### 1. Clone & Configure

```bash
git clone git@github.com:westailabs/nebulus-gantry.git
cd nebulus-gantry

# Optional: names-only template; every variable has a safe default in docker-compose.yml
cp .env.example .env
```

Set `NEBULUS_LLM_URL` for your model server (see `.env.example`). Never commit `.env`.

### 2. Run with Docker

```bash
bin/gantry start                # runs scripts/gantry_start.py (isolation gate, then compose)
bin/gantry start --ollama       # also start the bundled Ollama (profile "ollama")
# detached: ./scripts/gantry-start --detach
```

**Access Points:**

- 🌐 **Web UI**: <http://127.0.0.1:3002> (the only published port; change with `GANTRY_HOST_PORT`, bind with `GANTRY_HOST_BIND`)
- 🔧 The API, runner and apply services run on an internal Docker network and are not published. The API is reachable through the web proxy under `/api/`.
- 🛠️ Tasks can plan with the mock, Grok CLI, or local coding-agent adapter (`GANTRY_RUNNER_ADAPTER`). The local adapter talks to a private Ollama model and returns a preview diff. Sandboxed `run_command` stays off unless `GANTRY_LOCAL_AGENT_SANDBOX` is enabled; see `docs/local-testing.md`.

The stack uses no host networking and no Docker socket. Work containers stay on
`gantry-internal` (`internal: true`). The start gate refuses extra_hosts and a
second network on those containers, so `docker-compose.egress.yml` does not
start. Use in-compose Ollama (`--profile ollama`) after seeding models.
The previous host-network stack is kept for reference in `deploy/legacy/docker-compose.host.yml`.

### 3. Create Admin User

```bash
docker compose exec gantry-api python -c "
from backend.services.auth_service import AuthService
from backend.database import get_engine, get_session_maker
engine = get_engine()
Session = get_session_maker(engine)
db = Session()
auth = AuthService(db)
user = auth.create_user(
    email='admin@example.com',
    password='your-secure-password',
    role='admin',
    display_name='Admin'
)
print(f'Created admin user: {user.email}')
db.close()
"
```

### 4. Start Chatting

Navigate to <http://127.0.0.1:3002>, log in with your admin credentials, and start your first conversation. The AI will remember context across sessions and you can upload documents for RAG-powered answers.

---

## 🏗️ Architecture

```text
┌─────────────────────────────────────────────────────────────┐
│                    Browser (React SPA)                       │
│  ┌──────────┬──────────┬──────────┬──────────┬──────────┐  │
│  │ Chat UI  │ Knowledge│ Admin    │ Settings │ Search   │  │
│  │          │ Vault    │ Panel    │          │ (Ctrl+K) │  │
│  └──────────┴──────────┴──────────┴──────────┴──────────┘  │
└────────────────────┬────────────────────────────────────────┘
                     │ HTTP / SSE Streaming
┌────────────────────▼────────────────────────────────────────┐
│              FastAPI Backend (:8000)                         │
│  ┌──────────────────────────────────────────────────────┐  │
│  │ Routers:  /auth  /chat  /admin  /documents           │  │
│  ├──────────────────────────────────────────────────────┤  │
│  │ Services: Auth │ Chat │ LLM │ Memory │ Graph │ Docs  │  │
│  └──────────────────────────────────────────────────────┘  │
│                                                              │
│  ┌───────────┬────────────┬─────────────┬─────────────┐   │
│  │ SQLite    │ ChromaDB   │ NetworkX    │ LLM API     │   │
│  │ (users,   │ (vector    │ (knowledge  │ (streaming  │   │
│  │ messages, │ embeddings)│ graph JSON) │ responses)  │   │
│  │ docs)     │            │             │             │   │
│  └───────────┴────────────┴─────────────┴─────────────┘   │
└─────────────────────────────────────────────────────────────┘
```

**Technology Stack:**

| Layer | Technology | Purpose |
|-------|-----------|---------|
| **Frontend** | React 19, TypeScript, Vite 7 | Modern SPA with hot reload |
| **Styling** | Tailwind CSS v4 | Utility-first, dark theme |
| **State** | Zustand | Lightweight global state |
| **Backend** | FastAPI 0.109, Python 3.12 | Async API with auto docs |
| **ORM** | SQLAlchemy 2 | Type-safe database queries |
| **Database** | SQLite (default) | Zero-config, file-based DB |
| **Vectors** | ChromaDB | Semantic search & embeddings |
| **Graphs** | NetworkX | Entity relationship mapping |
| **Auth** | Session cookies, bcrypt | Secure, httponly sessions |
| **Streaming** | SSE (Server-Sent Events) | Real-time chat responses |
| **LLM** | OpenAI-compatible API | TabbyAPI, Ollama, vLLM, etc. |
| **Containers** | Docker Compose | Orchestrated deployment |

---

## 📖 Documentation

Comprehensive guides available in the [GitHub Wiki](../../wiki):

| Guide | Description |
|-------|-------------|
| **[Installation](../../wiki/Installation)** | Detailed setup for Docker and manual deployment |
| **[Configuration](../../wiki/Configuration)** | Environment variables, LLM backends, ChromaDB |
| **[Knowledge Vault](../../wiki/Knowledge-Vault)** | Document upload, RAG setup, search optimization |
| **[Long-Term Memory](../../wiki/Long-Term-Memory)** | Vector search, knowledge graphs, context injection |
| **[Admin Dashboard](../../wiki/Admin-Dashboard)** | User management, model switching, logs |
| **[API Reference](../../wiki/API-Reference)** | REST endpoints, SSE streaming, authentication |
| **[Architecture](../../wiki/Architecture)** | System design, data flow, service interaction |
| **[Deployment](../../wiki/Deployment)** | Production checklist, HTTPS, reverse proxy, scaling |
| **[Developer Guide](../../wiki/Developer-Guide)** | Local setup, testing, contributing |

---

## 🎯 Use Cases

### For Developers

- ✅ **Self-hosted ChatGPT alternative** - Complete control over your AI infrastructure
- ✅ **Clean architecture** - FastAPI + React with proper separation of concerns
- ✅ **Full API access** - Build integrations, bots, or custom frontends
- ✅ **Docker-first** - Reproducible environments, easy deployment
- ✅ **Open to extend** - Add custom models, tools, or integrations

### For Enterprises

- 🔒 **Private deployment** - No data leaves your infrastructure
- 📋 **Compliance-friendly** - GDPR, HIPAA, SOC2 compatible when self-hosted
- 👥 **Multi-user with RBAC** - Admin and user roles, session management
- 📊 **Audit controls** - User actions, system logs, conversation exports
- 🔐 **Security-first** - Bcrypt passwords, httponly cookies, CORS controls

### For AI Enthusiasts

- 🦙 **Beautiful UI for local LLMs** - Llama, Mistral, Qwen, Yi, DeepSeek, etc.
- 📚 **Built-in RAG** - Upload PDFs, query your documents with citations
- 🧠 **Memory system** - AI remembers context across sessions
- 🐳 **One-command deploy** - `bin/gantry start` (via `scripts/gantry_start.py`) and you're running
- 🎨 **Claude.AI-inspired UX** - Professional dark theme, smooth animations

---

## 🔧 Development

### Local Setup (without Docker)

**Backend:**

```bash
cd backend
python3 -m venv venv
source venv/bin/activate  # On Windows: venv\Scripts\activate
pip install -r requirements.txt
uvicorn main:app --reload --port 8000
```

**Frontend:**

```bash
cd frontend
npm install
npm run dev
```

Frontend dev server: <http://localhost:5173>
Backend API: <http://localhost:8000>

### Testing

```bash
cd backend
pytest tests/ -v

# Run with coverage
pytest tests/ --cov=backend --cov-report=html
```

**Current test status:** 276 tests passing

### Contributing

See [Contributing Guide](../../wiki/Contributing) for:

- Code style guidelines (Black, Flake8, ESLint)
- Commit conventions (Conventional Commits)
- Pull request process
- Development workflow

---

## 📦 Deployment

### Docker Compose (Recommended)

```bash
# Production deployment
./scripts/gantry-start --detach

# View logs
docker compose logs -f

# Restart services
docker compose restart gantry-api gantry-web
```

### Production Checklist

Before deploying to production:

- [ ] **Change `SECRET_KEY`** to a random 32+ character string
- [ ] **Configure HTTPS** via reverse proxy (nginx, Caddy, Traefik)
- [ ] **Set up backups** for the `gantry-data` Docker volume (SQLite, knowledge graphs)
- [ ] **Review CORS settings** in `backend/main.py`
- [ ] **Create strong admin password** (min 12 chars, mixed case, symbols)
- [ ] **Configure ChromaDB persistence** with external volume
- [ ] **Set `SESSION_EXPIRE_HOURS`** to appropriate value (default: 24)
- [ ] **Enable firewall** rules (allow 80/443, only `GANTRY_HOST_PORT` is published; keep it on loopback behind the TLS proxy)
- [ ] **Set up monitoring** (uptime, logs, resource usage)

See [Production Deployment Guide](../../wiki/Deployment) for detailed instructions.

---

## 🛠️ Configuration

Key environment variables:

| Variable | Default | Description |
|----------|---------|-------------|
| `DATABASE_URL` | `sqlite:///./data/gantry.db` | SQLAlchemy database connection string |
| `SECRET_KEY` | *(unset)* | Reserved signing secret. Sessions are random DB-stored tokens, so nothing signs with it yet. Unset or blank: a random key is generated once and persisted in `data/.secret_key` (0600); concurrent workers agree on one key. If set, use a random 32+ character value |
| `NEBULUS_CHROMA_URL` | `http://localhost:8001` | Private ChromaDB endpoint (legacy alias: `CHROMA_HOST`) |
| `NEBULUS_LLM_URL` | `http://localhost:5000` | OpenAI-compatible LLM endpoint (legacy alias: `TABBY_HOST`) |
| `SESSION_EXPIRE_HOURS` | `24` | Session cookie lifetime in hours |
| `VITE_API_URL` | `http://localhost:8000` | Backend URL for frontend (build-time) |

Full configuration guide: [Wiki > Configuration](../../wiki/Configuration)

---

## 🤝 Contributing

Contributions are welcome! Please:

1. Fork the repository
2. Create a feature branch (`git checkout -b feat/amazing-feature`)
3. Commit your changes (`git commit -m 'feat: add amazing feature'`)
4. Push to the branch (`git push origin feat/amazing-feature`)
5. Open a Pull Request

See [CONTRIBUTING.md](CONTRIBUTING.md) for detailed guidelines.

---

## 📊 Project Status

- ✅ **v2.3.1** - CI lint and test fixes so GitHub Actions passes
- ✅ **v2.3.0** - MIT license, AGENTS.md baseline, and develop/main reconciliation
- ✅ **v2.0** - Complete rewrite (FastAPI + React)
- ✅ **Streaming chat** - SSE real-time responses
- ✅ **Long-term memory** - ChromaDB + NetworkX
- ✅ **Knowledge Vault** - RAG with document upload
- ✅ **Admin panel** - Users, models, services, logs
- ✅ **Model switching** - Hot-swap LLMs via TabbyAPI
- ✅ **Conversation export** - JSON, PDF, and Excel formats
- ✅ **Searchable history** - Ctrl+K command palette
- ✅ **Personas** - Custom system prompts
- 🚧 **Multi-modal** - Image upload support (planned)

---

## 📄 License

This project is licensed under the MIT License — see the [LICENSE](LICENSE) file for details.

---

## 🌟 Acknowledgments

Built with excellent open-source tools:

- [FastAPI](https://fastapi.tiangolo.com/) - Modern Python web framework
- [React](https://react.dev/) - UI library
- [ChromaDB](https://www.trychroma.com/) - Vector database
- [Tailwind CSS](https://tailwindcss.com/) - Utility-first CSS
- [Zustand](https://github.com/pmndrs/zustand) - State management
- [NetworkX](https://networkx.org/) - Graph algorithms

UI design inspired by [Claude.AI](https://claude.ai) and [ChatGPT](https://chat.openai.com).

---

## 🔗 Related Projects

Part of the **Nebulus AI Ecosystem**:

- **[Nebulus Prime](https://github.com/jlwestsr/nebulus-prime)** - Complete local AI infrastructure (Linux/NVIDIA)
- **[Nebulus Edge](https://github.com/jlwestsr/nebulus-edge)** - macOS deployment with MLX (Apple Silicon)
- **[Nebulus Core](https://github.com/jlwestsr/nebulus-core)** - Shared Python library and CLI framework

---

**[⬆ Back to Top](#nebulus-gantry)**

*Made with ❤️ for the self-hosted AI community*
