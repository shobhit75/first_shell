# EnterpriseX ERP Copilot (Streamlit)

A Streamlit version of the `enterprisex` domain from [shobhit75/app_shell](https://github.com/shobhit75/app_shell):
a grounded ERP assistant (vendor payment terms, stock reorder levels, purchase approval limits) with a **double-entry
ledger** and **approval-gated fund transfers**.

It runs as **one process**: the FastAPI engine is mounted in-process, so there is no separate API server to deploy.
Every visitor gets a private in-memory sandbox (own ledger, own approvals).

## Run locally
```bash
pip install -r requirements.txt
streamlit run streamlit_app.py          # http://localhost:8501
```
Python 3.10+. No API key or network needed: the default model is a deterministic mock and all data is synthetic.

## Deploy on Streamlit Community Cloud
Create an app from this repo with **main file path = `streamlit_app.py`**. `requirements.txt` is picked up automatically.

## Try the money flow (about a minute)
Nobody can approve their own transfer, so use two roles via the sidebar:

1. **Role: Procurement Officer** → *Agent actions* tab → click the transfer example → **Run agent**.
   Status is `awaiting_approval` and no money has moved.
2. **Role: Finance Officer** (user id `bob`) → *Approvals* tab → **Approve**.
   The *Ledger* tab now shows the transfer `pending` and the funds held in clearing.
3. *Ledger* tab → **Settlement provider simulator** → **Deliver** (`settlement.succeeded`). The transfer settles.
4. Press **Deliver** again with the same event id → `duplicate_ignored`. Press **New id** then **Deliver** →
   `ignored_invalid_state`. The balances do not change, and the trial balance stays **Balanced ✅**.
5. *Approvals* tab → **Undo (compensate)** reverses a settled transfer exactly once.

Choosing `settlement.failed` instead of `succeeded` releases the hold back to the source account.

## What each role sees
Roles come from `domains/enterprisex/domain.yaml`; tabs and buttons follow each role's scopes. For example, the sales
user can ask questions and read records but cannot see ledger balances, and only roles with `tools:approve` see the
Approvals tab and the settlement simulator.

## Use a real model (optional, untested here)
Set these as environment variables (on Streamlit Community Cloud, top-level secrets are exposed as environment variables):

```
APP_LLM_PROVIDER = "openai_compat"
APP_LLM_BASE_URL = "https://your-endpoint/v1"
APP_LLM_MODEL    = "your-model"
APP_LLM_API_KEY  = "..."
```
The key stays server-side. I only tested the mock model; the OpenAI-compatible path is the upstream engine's, unchanged.

## Tests
```bash
pip install -r requirements-dev.txt
python -m pytest -q
```
`tests/test_streamlit_app.py` drives the real Streamlit script (propose → approve → settle → duplicate webhook →
reverse, self-approval blocked, role gating, assistant answers with sources, per-session isolation).
`tests/test_capstone.py` is the upstream ledger suite (concurrent transfers, duplicate webhooks, failed settlement,
reversal). Checked on Streamlit 1.50.0 (the minimum in `requirements.txt`) and 1.68.0.

## Layout
| Path | What |
|---|---|
| `streamlit_app.py` | The app (entrypoint) |
| `engine/`, `prompts/` | Shared engine, copied unchanged from `app_shell` |
| `domains/enterprisex/` | The domain pack (roles, tools, ledger logic, synthetic data), copied unchanged |
| `ui/client.py` | Helpers for login and SSE streaming, copied unchanged |

Engine, prompts, `domains/enterprisex` and `ui/client.py` come from `app_shell` commit `4019296`.

## Limitations
- **Demo auth.** Identity is a dev token minted in-process from the sidebar. There is no real login; do not put real
  data in it. The app forces `APP_ENV=dev` for that reason.
- **State is in memory.** Reloading the page or pressing *Reset demo data* starts from the seed data, and Streamlit
  Community Cloud may restart idle apps.
- **The settlement simulator is a demo aid.** In production the provider would call a signed webhook; the engine has no
  HTTP endpoint for it, so the simulator calls the ledger function directly and writes an audit event.
- **Mock model by default.** Answers are extractive and the retrieval embedder is lexical (hashing), so quality
  looks better than it would on messy real text. See the upstream README for the full list.
- **Contains only the `enterprisex` pack.** The other eight `app_shell` domains were intentionally left out.
