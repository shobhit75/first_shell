"""EnterpriseX ERP Copilot - Streamlit app.

Single process: the FastAPI engine runs in-process (no separate server), so this deploys as-is on Streamlit
Community Cloud with `streamlit_app.py` as the main file. Every visitor gets a private in-memory sandbox
(own ledger, own approvals), so one person's transfers never show up in another person's session.

All data is synthetic. The default model is a deterministic mock; configure a real one with APP_LLM_* secrets
(see README).
"""
from __future__ import annotations

import importlib.util
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import streamlit as st  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from engine.api import create_app  # noqa: E402
from engine.config import Settings  # noqa: E402
from engine.runtime import build_runtime  # noqa: E402
from engine.synth import load_dataset  # noqa: E402
from ui.client import login, stream_ask  # noqa: E402

DOMAIN = "enterprisex"

st.set_page_config(page_title="EnterpriseX ERP Copilot", page_icon="🏢", layout="wide")


# ------------------------------------------------------------------ sandbox (one per browser session)
def usd(cents: int) -> str:
    return f"{'-' if cents < 0 else ''}${abs(cents) / 100:,.2f}"


@st.cache_resource(show_spinner=False)
def ledger_module():
    """The pack's ledger functions (trial balance, settlement webhook). Loaded once; it holds no state."""
    spec = importlib.util.spec_from_file_location("enterprisex_ledger", ROOT / "domains" / DOMAIN / "logic.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def sandbox():
    if "sandbox" not in st.session_state:
        with st.spinner("Preparing your private sandbox…"):
            settings = Settings.from_env(
                env="dev", domain=DOMAIN, db_path=":memory:",
                domains_dir=str(ROOT / "domains"), prompts_dir=str(ROOT / "prompts"))
            rt = build_runtime(settings)
            load_dataset(rt)
            st.session_state["sandbox"] = (rt, TestClient(create_app(runtime=rt)))
    return st.session_state["sandbox"]


def reset_sandbox() -> None:
    for k in ("sandbox", "history", "last_cid", "last_decision", "last_webhook", "agent_run"):
        st.session_state.pop(k, None)


rt, c = sandbox()
ledger = ledger_module()


def api(method: str, path: str, headers: dict, **kw) -> dict:
    """Call the in-process API and return {ok, status, body}. Never raises on an HTTP error."""
    r = c.request(method, path, headers=headers, **kw)
    try:
        body = r.json()
    except Exception:
        body = {"raw": r.text[:300]}
    return {"ok": r.status_code < 400, "status": r.status_code, "body": body}


def error_text(res: dict) -> str:
    err = res["body"].get("error", {}) if isinstance(res["body"], dict) else {}
    return f"{res['status']} {err.get('code', 'error')}: {err.get('message', '')}".strip()


def data_or_stop(res: dict) -> dict:
    if not res["ok"]:
        st.error(f"Request failed ({error_text(res)}). Wait a moment and try again.")
        st.stop()
    return res["body"]


# ---------------------------------------------------------------- sidebar: identity
spec = rt.pack.spec
role_desc = {r.name: r.description for r in spec.roles}
with st.sidebar:
    st.header("Session")
    tenant = st.selectbox("Tenant", spec.synth.tenants)
    role = st.selectbox("Role", list(role_desc), format_func=lambda r: r.replace("_", " ").title())
    st.caption(role_desc[role])
    user = st.text_input("User id", f"{role}-1")
    headers = login(c, tenant, user, role)
    info = data_or_stop(api("GET", "/v1/domain", headers))
    st.caption(f"Scopes: {', '.join(info['your_scopes'])}")
    st.caption(f"Prompt qa@{info['prompt_versions']['qa']} · AI {'on' if info['flags']['ai_enabled'] else 'OFF'} · "
               f"Agent {'on' if info['flags']['agent_enabled'] else 'OFF'}")
    st.caption(f"Model: {rt.settings.llm_provider} / {rt.settings.llm_model}")
    st.divider()
    st.button("Reset demo data", on_click=reset_sandbox, help="Throw away this sandbox and start from the seed data.")
    st.caption("Synthetic data only. Your sandbox is private to this browser session.")

st.title(info["title"])
st.caption(info["description"])
scopes = set(info["your_scopes"])
tabs = st.tabs(["Assistant", "Agent actions", "Records", "Approvals", "Ledger", "Audit & ops"])

# ---------------------------------------------------------------- assistant
with tabs[0]:
    st.session_state.setdefault("history", [])
    for turn in st.session_state["history"]:
        with st.chat_message(turn["who"]):
            st.markdown(turn["text"])
            if turn.get("citations"):
                with st.expander(f"Sources ({len(turn['citations'])})"):
                    for ct in turn["citations"]:
                        st.markdown(f"**[{ct['tag']}] {ct['title']}** · `{ct['source_ref']}` · score {ct['score']}")
                        st.caption(ct["snippet"])
    if "ask" not in scopes:
        st.info("Your role cannot use the assistant.")
    q = st.chat_input("Ask about vendor terms, reorder levels or approval limits "
                      "(generated answers are suggestions, not verified facts)") if "ask" in scopes else None
    if q:
        st.session_state["history"].append({"who": "user", "text": q})
        with st.chat_message("user"):
            st.markdown(q)
        with st.chat_message("assistant"):
            box, acc, done = st.empty(), "", None
            box.markdown("_thinking…_")
            try:
                for ev, data in stream_ask(c, headers, q):
                    if ev == "token":
                        acc += data["text"]
                        box.markdown(acc + "▌")
                    elif ev == "done":
                        done = data
                    elif ev == "error":
                        box.error(f"Request failed ({data['status']}). Core records still work in the Records tab.")
            except Exception:  # network/provider failure -> error state, never a stack trace
                box.error("The assistant is unavailable right now. Core records still work in the Records tab.")
            if done:
                box.markdown(done["answer"])
                for w in done["warnings"]:
                    st.warning(w.replace("_", " "))
                if done.get("verified_facts"):
                    st.success("**Verified from authorized records (computed, not generated):**\n\n"
                               + "\n".join("- " + v for v in done["verified_facts"]))
                st.caption(f"{done['label']} · confidence {done['confidence']} · correlation `{done['correlation_id']}`")
                st.session_state["history"].append({"who": "assistant", "text": done["answer"], "citations": done["citations"]})
                st.session_state["last_cid"] = done["correlation_id"]
    if st.session_state.get("last_cid"):
        col1, col2, col3 = st.columns([1, 1, 4])
        correction = col3.text_input("Correct the answer (optional)", key="corr")
        for col, label, rating in ((col1, "👍 Helpful", 1), (col2, "👎 Wrong", -1)):
            if col.button(label, key=f"fb{rating}"):
                api("POST", "/v1/feedback", headers,
                    json={"correlation_id": st.session_state["last_cid"], "rating": rating, "correction": correction or None})
                st.toast("Feedback recorded")
    if st.button("Clear conversation", key="clear_chat"):
        st.session_state["history"] = []
        st.session_state.pop("last_cid", None)
        st.rerun()

# ---------------------------------------------------------------- agent
with tabs[1]:
    st.subheader("Agent team (tools + human approval)" if info["agent_mode"] == "multi" else "Agent (tools + human approval)")
    if info["agent_mode"] == "multi":
        st.caption("A supervisor splits your request between research, lookup and action agents; a reviewer checks the "
                   "results. Separate parts with ';' or 'and then'.")
    examples = {t.name: t.example for t in spec.tools if t.example}
    tools = data_or_stop(api("GET", "/v1/tools", headers)).get("tools", []) if "tools:read" in scopes else []
    if not tools:
        st.info("Your role cannot use agent tools. Ask a role with tool access, such as the warehouse operator.")
    for t in tools:
        kind = "🔒 write (needs approval)" if not t["annotations"]["readOnlyHint"] else "👁 read-only"
        st.markdown(f"- **{t['name']}** — {t['description']} ({kind})")
    if tools:
        st.caption("Try an example:")
        for col, t in zip(st.columns(len(tools)), tools):
            if t["name"] in examples:
                col.button(examples[t["name"]], key=f"ex_{t['name']}",
                           on_click=lambda ex=examples[t["name"]]: st.session_state.update(agent_q=ex))
    goal = st.text_input("Ask the agent to do something", key="agent_q")
    if st.button("Run agent", key="run_agent") and goal:
        res = api("POST", "/v1/agent/runs", headers, json={"question": goal})
        st.session_state["agent_run"] = res
    res = st.session_state.get("agent_run")
    if res:
        if not res["ok"]:
            st.error(f"The agent could not run this ({error_text(res)}).")
        else:
            run = res["body"]
            if run.get("tasks"):
                st.dataframe([{k: t[k] for k in ("id", "agent", "input", "status")} for t in run["tasks"]],
                             width="stretch", hide_index=True)
            st.json({k: run.get(k) for k in ("status", "answer", "approval_id", "trace", "warnings", "error")})
            if run.get("status") == "awaiting_approval":
                st.info("A different person with approval rights must approve this in the Approvals tab "
                        "(switch role in the sidebar). The run is checkpointed and will resume.")
    rid = st.text_input("Resume run id")
    if st.button("Resume", key="resume_run") and rid:
        res = api("POST", f"/v1/agent/runs/{rid}/resume", headers)
        st.json(res["body"]) if res["ok"] else st.error(error_text(res))

# ---------------------------------------------------------------- records
with tabs[2]:
    if "records:read" in scopes:
        recs = data_or_stop(api("GET", "/v1/records", headers))["records"]
        st.dataframe(recs, width="stretch", hide_index=True)
        st.caption("This is the core, non-AI workflow: it keeps working if the model, vector store or agent is down.")
    else:
        st.info("Your role cannot read records.")


# ---------------------------------------------------------------- approvals
def decide(action: str, approval_id: str) -> None:
    """Callbacks run before the next render, so the approvals list below is fresh after a decision."""
    body = {"rationale": st.session_state.get("why" + approval_id, "")} if action != "compensate" else None
    st.session_state["last_decision"] = api("POST", f"/v1/approvals/{approval_id}/{action}", headers,
                                            **({"json": body} if body is not None else {}))


with tabs[3]:
    if "tools:approve" in scopes:
        last = st.session_state.get("last_decision")
        if last:
            if last["ok"]:
                st.success("Decision recorded. Money movement shows up in the Ledger tab.")
                st.json(last["body"])
            else:
                st.error(f"Decision failed ({error_text(last)}).")
        approvals = data_or_stop(api("GET", "/v1/approvals", headers))["approvals"]
        if not approvals:
            st.info("Nothing to approve yet. Propose a transfer in the Agent actions tab as a role with write access.")
        for ap in approvals:
            with st.container(border=True):
                st.markdown(f"**{ap['tool']}** · status `{ap['status']}` · proposed by `{ap['proposed_by']}`")
                st.code(ap["args"])
                if ap["status"] == "pending":
                    st.text_input("Rationale", key="why" + ap["id"])
                    a, b = st.columns(2)
                    a.button("Approve", key="a" + ap["id"], on_click=decide, args=("approve", ap["id"]))
                    b.button("Reject", key="r" + ap["id"], on_click=decide, args=("reject", ap["id"]))
                elif ap["status"] == "executed" and not ap["compensated"]:
                    st.button("Undo (compensate)", key="u" + ap["id"], on_click=decide, args=("compensate", ap["id"]))
    else:
        st.info("Your role cannot approve actions.")


# ---------------------------------------------------------------- ledger
def deliver_webhook() -> None:
    tid, etype, eid = (st.session_state[k] for k in ("wh_transfer", "wh_type", "wh_event"))
    try:
        out = ledger.handle_webhook(rt.store, tenant, eid, tid, etype)
    except Exception as e:  # e.g. LedgerError: the whole transaction already rolled back
        out = {"outcome": "error", "code": getattr(e, "code", type(e).__name__)}
    rt.store.audit("ledger.webhook_simulated", tenant_id=tenant, actor=user, event_id=eid, transfer_id=tid,
                   event_type=etype, outcome=out.get("outcome"))
    st.session_state["last_webhook"] = out


with tabs[4]:
    st.subheader("Double-entry ledger")
    if "tools:read" not in scopes:
        st.info("Your role cannot view ledger balances.")
    else:
        accounts = rt.store.query(
            "SELECT id, balance, opening, system FROM ledger_accounts WHERE tenant_id=? ORDER BY system, id", (tenant,))
        clearing = next((a for a in accounts if a["system"]), None)
        m1, m2, m3 = st.columns(3)
        m1.metric("Total money in ledger", usd(sum(a["balance"] for a in accounts)),
                  help="Transfers move money between accounts; they never create or destroy it.")
        m2.metric("Held in clearing", usd(clearing["balance"] if clearing else 0),
                  help="Funds for transfers that are pending settlement.")
        if scopes & {"audit:read", "ops:read"}:
            tb = ledger.trial_balance(rt.store, tenant)
            m3.metric("Trial balance", "Balanced ✅" if tb["balanced"] else "OUT OF BALANCE ⚠️")
            if not tb["balanced"]:
                st.error(f"Unbalanced transactions: {tb['unbalanced_txns']} · drifted accounts: {tb['drifted_accounts']}")
        else:
            m3.metric("Trial balance", "restricted", help="Needs audit or ops access.")
        st.dataframe([{"Account": a["id"], "Balance": usd(a["balance"]), "Opening": usd(a["opening"])}
                      for a in accounts if not a["system"]], width="stretch", hide_index=True)

        transfers = rt.store.query(
            "SELECT id, src, dst, amount, status FROM ledger_transfers WHERE tenant_id=? ORDER BY rowid DESC", (tenant,))
        st.markdown("#### Transfers")
        if transfers:
            st.dataframe([{"Transfer": t["id"], "From": t["src"], "To": t["dst"], "Amount": usd(t["amount"]),
                           "Status": t["status"]} for t in transfers], width="stretch", hide_index=True)
        else:
            st.caption("No transfers yet. Propose one in the Agent actions tab, then approve it in the Approvals tab.")

        if "audit:read" in scopes:
            with st.expander("Ledger entries (latest 40)"):
                entries = rt.store.query(
                    "SELECT txn_id, account_id, amount FROM ledger_entries WHERE tenant_id=? ORDER BY id DESC LIMIT 40", (tenant,))
                st.dataframe([{"Transaction": e["txn_id"], "Account": e["account_id"], "Amount": usd(e["amount"])}
                              for e in entries], width="stretch", hide_index=True)
                st.caption("Every transaction's entries sum to zero.")

        if "tools:approve" in scopes:
            st.divider()
            st.markdown("#### Settlement provider simulator (demo only)")
            st.caption("In production the provider calls a signed webhook; this panel plays that provider so you can "
                       "see the safeguards. Deliver the same event id twice → `duplicate_ignored`. Deliver a new event id "
                       "for a transfer that is already settled → `ignored_invalid_state`. Neither moves money twice.")
            if transfers:
                st.session_state.setdefault("wh_event", "evt-1")
                st.selectbox("Transfer", [t["id"] for t in transfers], key="wh_transfer")
                st.radio("Provider event", ["settlement.succeeded", "settlement.failed"], key="wh_type", horizontal=True)
                e1, e2, e3 = st.columns([3, 1, 1])
                e1.text_input("Provider event id", key="wh_event")
                e2.button("New id", key="wh_new", on_click=lambda: st.session_state.update(wh_event=f"evt-{uuid.uuid4().hex[:6]}"))
                e3.button("Deliver", key="wh_deliver", type="primary", on_click=deliver_webhook)
                if st.session_state.get("last_webhook"):
                    st.json(st.session_state["last_webhook"])
            else:
                st.caption("Create a transfer first.")

# ---------------------------------------------------------------- audit
with tabs[5]:
    if not scopes & {"audit:read", "ops:read"}:
        st.info("Your role cannot view audit or operations data.")
    if "audit:read" in scopes:
        st.dataframe(data_or_stop(api("GET", "/v1/audit?limit=100", headers))["events"], width="stretch", hide_index=True)
    if "ops:read" in scopes:
        b = data_or_stop(api("GET", "/v1/ops/budget", headers))
        st.metric("p95 latency (ms)", b["p95_latency_ms"])
        st.metric("Tokens today", f"{b['tokens_used_today']} / {b['tenant_budget']}")
        for a in b["alerts"]:
            st.error(f"ALERT {a['alert']}: {a['value']} > {a['threshold']}")
