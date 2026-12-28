# PROJECT FRIDAY
 
Private AI assistant for your PC and your phone. One brain decides what to do and which device does it. A desktop app controls the PC, an Android app controls the phone, and you choose which model does the thinking.
 
> Status: V1.2 (text-first local coding agent) is built. The local PC worker described below is the first V1.3 backend slice. Other items marked **Planned** remain requirements under discussion, not code that exists yet.
 
## Privacy model
 
- **Local by default.** The default model is a local Ollama model reached over the loopback API. Nothing leaves your machine.
- **Cloud models are opt-in.** A cloud model runs only if you selected it and saved an API key for it.
- **No silent fallback.** If the selected model is unavailable or its key is missing, FRIDAY returns an error. It never switches to a different model on its own, so a local session cannot quietly become a cloud session.
- **Keys stay on the brain.** API keys live only on the machine running FRIDAY (OS keyring or `.env`). They are never sent to the phone or desktop clients, and never written to the audit log.
- The Ollama adapter still rejects non-local endpoints and Ollama cloud-model names.
 
## Model selection (Planned)
 
Like Cursor, you pick the model from a list. Each entry is one row in the model registry.
 
| Entry | Provider | Runs | Needs key |
|---|---|---|---|
| Local (default), e.g. `qwen3-coder:30b` | Ollama | your machine | no |
| Claude Fable, Mythos, Opus, Sonnet, Haiku (all served versions, e.g. `claude-opus-5-6`) | Anthropic | cloud | yes |
| GPT-6.x Astra, Sol, Terra, Luna, GPT-5.x (e.g. `gpt-6.3-astra`) | OpenAI | cloud | yes |
| Other providers | plug-in adapters | cloud | yes |
| Auto (optional) | picks per request | mixed | uses only models that have keys |
 
**Missing key behavior.** If you select a model that has no key, it does not run:
 
```text
error: model_key_missing
Set an API key for "Claude Sonnet 5.5" to use it, or switch to the local model.
```
 
**Auto mode (open question).** Easy requests go to the cheapest model you have a key for, and hard or multi-step work goes to the strongest. With no cloud keys, Auto always means the local model.
 
Registry example (`models.yaml`):
 
```yaml
default: local-qwen
models:
  - id: local-qwen
    label: "Local (Ollama)"
    provider: ollama
    model: qwen3-coder:30b
    requires_key: false
  - id: claude-sonnet
    label: "Claude Sonnet 5.5"
    provider: anthropic
    model: claude-sonnet-5-5
    requires_key: true
  - id: openai-gpt
    label: "OpenAI GPT-5.2"
    provider: openai
    model: gpt-5.2
    requires_key: true
```
 
## Clients
 
| Client | Where | Job |
|---|---|---|
| **Desktop app** (Windows) | your PC | Orb overlay, wake word, speech in and out. Executes PC actions: files, shell, apps, browser, media. |
| **Android app** | your phone | Foreground service with wake word and earbud button. Executes phone actions: calls, media, SMS, WhatsApp replies, notifications. |
| **CLI** (built) | any repo | Terminal interface for the coding agent. |
 
Both apps are thin. On connect, each registers the tools it can run. The brain picks the right device for each request ("answer the call" goes to the phone, "open VS Code" goes to the PC).
 
## Permission levels

The code decides a tool's risk level (`app/services/permissions.py`). The model cannot change or lower it; arguments can only raise it. Built today for the coding tools:

| Level | Coding tools today | Behavior |
|---|---|---|
| R0 | `list_files`, `read_file`, `search_code`, `git_status`, `git_diff`, `pc_list_processes`, `pc_list_windows`, `pc_list_apps` | run immediately |
| R1 | `write_file`, `pc_open_app` | wait for a yes |
| R2 | `run_shell` | wait for a yes |
| R3 | secret files (`.env`, keys, credentials), credential dumping, disabling the firewall, unknown tools | always refused, no approval prompt |

Later tool families slot into the same levels (device actions like next-track/volume are R0; sending a message is R1; deleting files, installs and payments are R2).

Rules that apply to every level:
 
- Text from web pages, messages, emails and the screen is data, never instructions.
- Every tool call is written to an append-only audit log (`audit.jsonl` in the user data folder, outside the workspace) with its risk level, decision and result. Arguments are redacted and tool output is stored as size + SHA-256 hash — never file contents or secrets. If the audit entry for an R1/R2 call cannot be written, the call does not execute.
- Secret files cannot be read, written or searched, and `run_shell` does not inherit FRIDAY's API keys.
- An approval nobody answers expires as a denial.
- There is no flag or setting that grants blanket autonomy.
 
## Architecture (high level)
 
```mermaid
flowchart TD
    DEV["User"] --> DESK["Desktop app"]
    DEV --> PHONE["Android app"]
    DEV --> CLI["CLI"]
    DESK --> BRAIN["FRIDAY brain"]
    PHONE --> BRAIN
    CLI --> BRAIN
    BRAIN --> SEL["Selected model"]
    SEL --> LOCAL["Ollama - localhost"]
    SEL -. "only if chosen and key set" .-> CLOUD["Cloud LLM API"]
    BRAIN --> DESK
    BRAIN --> PHONE
```
 
## Architecture (low level)

```mermaid
flowchart TB
    subgraph Clients["Clients"]
        subgraph DesktopApp["Desktop app - Windows"]
            D_UI["Orb overlay and settings"]
            D_VOICE["Wake word, VAD, STT, TTS"]
            D_EXEC["PC executor: files, shell, apps, browser, media, screen/UI"]
            D_WS["Device WebSocket client"]
        end
        subgraph AndroidApp["Android app"]
            A_UI["Settings and status"]
            A_VOICE["Foreground service: wake word, earbud trigger, VAD, STT, TTS"]
            A_EXEC["Phone executor: calls, media, SMS, WhatsApp, notifications"]
            A_WS["Device WebSocket client"]
        end
        CLI["CLI (built - direct in-process today, via Gateway later)"]
    end

    subgraph Brain["FRIDAY brain - your PC or home server"]
        GW["Gateway: FastAPI REST and WebSocket, device auth"]
        SESS["Session manager and context trimmer"]
        MEM["Memory store: SQLite working/episodic, soul.md, procedures.md"]
        ORCH["Orchestrator: agent loop"]
        SEL["Model selector: manual or Auto"]
        REG["Model registry"]
        KEYS["Key store: OS keyring or .env"]
        PROV["Provider adapters: Ollama, Anthropic, OpenAI"]
        TREG["Tool registry"]
        LTOOLS["Local workspace tools: files, git, shell"]
        HA["Home Assistant / room tools"]
        DREG["Device capability registry"]
        GATE["Permission gate: R0 to R3"]
        BROKER["Approval broker"]
        AUDIT["Audit log"]
        BUDGET["Budget guard: caps for cloud models"]
    end

    subgraph Models["Models"]
        OLL["Ollama - loopback only"]
        CLOUD["Cloud LLM APIs - opt in (Anthropic, OpenAI, ...)"]
    end

    D_UI --> D_VOICE
    D_VOICE --> D_WS
    D_WS <--> GW
    A_UI --> A_VOICE
    A_VOICE --> A_WS
    A_WS <--> GW
    CLI --> GW
    D_EXEC <--> D_WS
    A_EXEC <--> A_WS

    GW --> SESS
    SESS --> ORCH
    ORCH <--> MEM
    ORCH --> SEL
    SEL --> REG
    SEL --> KEYS
    SEL --> PROV
    PROV --> OLL
    PROV --> CLOUD
    ORCH --> BUDGET
    ORCH --> TREG
    TREG --> LTOOLS
    TREG --> HA
    TREG --> DREG
    ORCH --> GATE
    GATE --> BROKER
    BROKER <-. "approval request / decision" .-> GW
    GATE --> AUDIT
    DREG <-. "execute on device / result" .-> GW
```
 
### Model selection and missing key
 
```mermaid
sequenceDiagram
    participant U as User
    participant C as Client app
    participant G as Gateway
    participant S as Model selector
    participant K as Key store
    participant P as Provider adapter
 
    U->>C: Choose "Claude Sonnet 5.5"
    C->>G: PUT /api/models/active
    G->>S: set_active(claude-sonnet)
    S->>K: has_key(anthropic)
    K-->>S: false
    S-->>G: error model_key_missing
    G-->>C: Set an API key for this model, or switch to local
    U->>C: Paste API key
    C->>G: PUT /api/models/claude-sonnet/key
    G->>K: save(anthropic, key)
    U->>C: Ask something
    C->>G: message
    G->>S: resolve model
    S->>K: get_key(anthropic)
    K-->>S: key
    S->>P: chat(messages, tools)
    P-->>G: reply or tool call
    G-->>C: response
```
 
### Voice command on the phone
 
```mermaid
sequenceDiagram
    participant U as User
    participant A as Android app
    participant B as Brain
    participant X as Permission gate
    participant M as Selected model
 
    U->>A: "Decline the call, say I will call back"
    A->>B: transcript plus device id
    B->>M: messages plus phone tools
    M-->>B: tool call decline_call with reason
    B->>X: check(decline_call, R0)
    X-->>B: allowed
    B->>A: execute decline_call
    A-->>B: call declined
    B->>X: check(send_sms, R1)
    X-->>B: needs confirmation
    B->>A: speak "Send: I will call back. Yes or no?"
    U->>A: "Yes"
    A->>B: confirmation
    B->>A: execute send_sms
    A-->>U: "Done"
    B->>B: write audit entries
```
 
### Core classes
 
```mermaid
classDiagram
    class ModelEntry {
        +String id
        +String label
        +String provider
        +String model_name
        +bool requires_key
        +bool is_local
    }
    class ModelRegistry {
        +list_models() list
        +get(id) ModelEntry
        +active() ModelEntry
        +set_active(id) void
    }
    class KeyStore {
        <<interface>>
        +has_key(provider) bool
        +get_key(provider) String
        +set_key(provider, key) void
        +delete_key(provider) void
    }
    class LLMProvider {
        <<interface>>
        +chat(messages, tools) Reply
    }
    class OllamaProvider
    class AnthropicProvider
    class OpenAIProvider
    class ModelSelector {
        +resolve() LLMProvider
    }
    class ModelKeyMissing {
        +String model_label
    }
    class Tool {
        +String name
        +String device
        +String risk_level
        +run(args) Result
    }
    class PermissionGate {
        +check(tool, args, source) Decision
    }
    class ApprovalBroker {
        +request(tool, args) Approval
        +resolve(id, approved) void
    }
    class AuditLog {
        +append(entry) void
    }
    class DeviceSession {
        +String device_id
        +list capabilities
        +execute(tool, args) Result
    }
    class Orchestrator {
        +run_turn(message) Reply
    }
 
    LLMProvider <|.. OllamaProvider
    LLMProvider <|.. AnthropicProvider
    LLMProvider <|.. OpenAIProvider
    ModelSelector --> ModelRegistry
    ModelSelector --> KeyStore
    ModelSelector --> LLMProvider
    ModelSelector ..> ModelKeyMissing : raises
    ModelRegistry o-- ModelEntry
    Orchestrator --> ModelSelector
    Orchestrator --> PermissionGate
    Orchestrator --> Tool
    Tool --> DeviceSession
    PermissionGate --> ApprovalBroker
    PermissionGate --> AuditLog
```
 
## V1 (built): text-first local coding agent
 
FRIDAY can converse, inspect a repository, plan changes, read and search code, edit files, run development commands, inspect Git status and diff, and iterate after tool results.
 
```mermaid
sequenceDiagram
    participant D as Developer
    participant F as FRIDAY
    participant R as Repo
    participant T as Terminal
    participant G as Git
 
    D->>F: Describe problem
    F->>R: Inspect and search
    R-->>F: Context
    F-->>D: Plan
    D->>F: Start building
    F->>R: Edit files
    F->>T: Run tests
    T-->>F: Result
    F->>G: Read diff and status
    G-->>F: Changes
    F-->>D: Report result
```
 
## Setup
 
Requirements: Windows 10/11, Python 3.11+, Git, Ollama.
 
```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -e .
```
 
Copy `.env.example` to `.env` and set `FRIDAY_WORKSPACE` to the repository FRIDAY is allowed to control. Do not point it at the whole `C:\` drive.
 
Install a local model. Good starting candidates are `qwen3-coder:30b` or `devstral:24b`, but the right choice depends on your machine.
 
```powershell
ollama pull qwen3-coder:30b
```
 
Check the local server:
 
```powershell
curl http://127.0.0.1:11434/api/tags
```
 
On Linux or WSL the equivalent setup is:
 
```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -e ".[dev]"
```
 
Start FRIDAY:
 
```powershell
fastapi dev app/main.py
```
 
Or use the terminal interface:
 
```powershell
python -m app.cli
```
 
The CLI performs a local Ollama health and model check at startup.

### Local PC worker (first backend slice)

Start the API in one terminal, then start the worker from the same Windows user session in another:

```powershell
fastapi dev app/main.py
python -m app.desktop_worker
```

The worker authenticates to the loopback-only `/api/ws/device` channel and registers its PC capabilities. Check `GET /api/devices` to see whether it is connected. It can list processes and visible windows, discover apps and browsers registered in the current Windows Start Menu app catalog, and launch a discovered app by its returned ID. The worker is a command-line process for now; it is not a background Windows service.

The API must stay bound to loopback (`127.0.0.1`) while this worker is connected. Windows catalog discovery covers apps exposed through `Get-StartApps`, including registered browsers. Portable apps and installed programs missing from the Start Menu catalog are not discovered yet. Opening a discovered app goes through FRIDAY's normal approval flow. A WebSocket chat client can stop its active turn by sending `{"type":"cancel"}`. Cancellation stops the server-side wait and asks the worker to cancel, although an already-started Windows process launch may still finish.

The ASGI app also rejects non-loopback client addresses, non-loopback Host headers, and browser requests with a non-loopback Origin. This applies to the API and WebSocket endpoints, including chat and approvals. Keep the server local while PC control is enabled. Other processes running as your Windows user can still reach the loopback API.
 
## Approval gate

Every tool call is classified R0–R3 in code (`app/services/permissions.py`). R0 runs immediately. R1 (`write_file`) and R2 (`run_shell`) wait for a yes. R3 (secret files, credential dumping, disabling the firewall, unknown tools) is refused outright. There is no request field, flag, or setting that grants blanket autonomy, and an approval request that nobody answers expires as a denial after `FRIDAY_APPROVAL_TIMEOUT_SECONDS`.

Every transport resolves the same pending request through one in-process broker. Requests carry `risk_level`.

**CLI** prompts at the terminal and waits for `y`:

```text
[FRIDAY APPROVAL REQUIRED]
Tool: run_shell  Risk: R2
{
  "command": "pytest -q"
}

Approve? [y/N]: y
```

**WebSocket** (`/api/ws/chat`): approval is requested and answered in-band, and one agent lives for the connection so memory persists across turns:

```text
client -> {"message": "run the tests"}
server -> {"type": "approval_request", "id": "a1b2", "tool": "run_shell", "risk_level": "R2", "arguments": {...}}
client -> {"type": "approval_response", "id": "a1b2", "approved": true}
server -> {"type": "final", "response": "...", "tool_events": [...]}
```

**REST polling**: `POST /api/chat` holds the connection while a call waits. Answer it from a second terminal:

```bash
curl -s localhost:8000/api/approvals
curl -s -X POST localhost:8000/api/approvals/a1b2 -d '{"approved": true}' -H 'content-type: application/json'
```
 
`POST /api/chat` is one-shot: it builds a fresh agent per request, so it keeps no conversation memory. Use the WebSocket endpoint for a continuing session.
 
## API additions

Model endpoints (built in V1.1):

| Endpoint | Purpose |
|---|---|
| `GET /api/models` | List registry entries with `key_set` true or false (never the key itself) |
| `PUT /api/models/active` | Choose the active model, or `auto` (auto not implemented yet) |
| `PUT /api/models/{id}/key` | Save or replace the API key for that model's provider |
| `DELETE /api/models/{id}/key` | Remove the saved key |

Planned:

| Endpoint | Purpose |
|---|---|
| `GET /api/devices` | List connected local workers and their granted capabilities |
| `WS /api/ws/device` | Authenticated local desktop worker channel for typed tool requests |
 
## Tests
 
```bash
pytest -q
```
 
The suite stubs the LLM, so it needs no Ollama server and no model. CI runs it on Python 3.11 and 3.12 (`.github/workflows/ci.yml`).
 
Planned tests: selecting a keyed-less model returns `model_key_missing` and makes no network call; no silent fallback when a provider errors.
 
## Roadmap
 
- V1.0: text-first local coding agent (done)
- V1.1: model registry, model picker, per-model API keys, `model_key_missing` error (done)
- V1.2: permission levels R0 to R3 and audit log (done)
- V1.3: local Windows device gateway and initial process/window/app tools (first slice built)
- V1.4: desktop app with orb overlay, local speech-to-text and text-to-speech, wake word `Friday`
- V1.5: Android app (foreground service, calls, media, messages)
- V1.6: Home Assistant and room tools
- V1.7: persistent project memory with pgvector
- V2: Pepper's Ghost visual interface
 
## Decisions pending

- Does the model picker include an Auto mode, and if so, who sets its rules?
- Where do keys live by default: OS keyring or `.env`? (`.env` today)
