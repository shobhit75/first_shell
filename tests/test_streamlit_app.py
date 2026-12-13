"""Drives the real Streamlit script (streamlit.testing AppTest) end to end with the mock model."""
import pytest
from streamlit.testing.v1 import AppTest

from conftest import ROOT

APP = str(ROOT / "streamlit_app.py")
TRANSFER = "Transfer 5000 cents from ACC-1001 to ACC-1002"


@pytest.fixture
def app():
    at = AppTest.from_file(APP, default_timeout=60).run()
    assert not at.exception, at.exception
    return at


def as_user(at, role, user):
    at.sidebar.selectbox[1].select(role).run()  # changing role gives a fresh user-id widget
    at.sidebar.text_input[0].set_value(user).run()
    assert not at.exception, at.exception


def store(at):
    return at.session_state["sandbox"][0].store


def balance(at, acc, tenant="acme"):
    return store(at).one("SELECT balance FROM ledger_accounts WHERE tenant_id=? AND id=?", (tenant, acc))["balance"]


def propose(at, text=TRANSFER):
    at.text_input(key="agent_q").set_value(text).run()
    at.button(key="run_agent").click().run()
    assert not at.exception, at.exception
    return at.session_state["agent_run"]["body"]


def pending_approval(at):
    return store(at).one("SELECT id FROM approvals WHERE status='pending'")["id"]


def test_renders_all_tabs(app):
    assert app.title[0].value == "EnterpriseX ERP Copilot"
    assert len(app.tabs) == 6
    assert len(app.sidebar.selectbox) == 2  # tenant + role


def test_transfer_needs_second_person_then_settles_exactly_once(app):
    as_user(app, "procurement_officer", "alice")
    run = propose(app)
    assert run["status"] == "awaiting_approval"
    assert balance(app, "ACC-1001") == 100_000  # nothing moves before approval

    as_user(app, "finance_officer", "bob")
    app.button(key="a" + pending_approval(app)).click().run()
    assert app.session_state["last_decision"]["ok"], app.session_state["last_decision"]
    assert balance(app, "ACC-1001") == 95_000 and balance(app, "ACC-1002") == 50_000  # held in clearing

    app.button(key="wh_deliver").click().run()  # settlement.succeeded, evt-1
    assert app.session_state["last_webhook"]["outcome"] == "applied"
    assert balance(app, "ACC-1002") == 55_000 and balance(app, "SYS-CLEARING") == 0

    app.button(key="wh_deliver").click().run()  # same provider event id again
    assert app.session_state["last_webhook"]["outcome"] == "duplicate_ignored"
    app.button(key="wh_new").click().run()
    app.button(key="wh_deliver").click().run()  # new id for an already-settled transfer
    assert app.session_state["last_webhook"]["outcome"] == "ignored_invalid_state"
    assert balance(app, "ACC-1002") == 55_000 and balance(app, "ACC-1001") == 95_000
    assert not app.exception, app.exception
    assert "Balanced ✅" in [m.value for m in app.metric]  # trial balance still holds after all the retries


def test_failed_settlement_releases_hold(app):
    as_user(app, "procurement_officer", "alice")
    propose(app)
    as_user(app, "finance_officer", "bob")
    app.button(key="a" + pending_approval(app)).click().run()
    app.radio(key="wh_type").set_value("settlement.failed").run()
    app.button(key="wh_deliver").click().run()
    assert app.session_state["last_webhook"]["status"] == "failed"
    assert balance(app, "ACC-1001") == 100_000 and balance(app, "SYS-CLEARING") == 0


def test_undo_reverses_a_settled_transfer(app):
    as_user(app, "procurement_officer", "alice")
    propose(app)
    as_user(app, "finance_officer", "bob")
    approval = pending_approval(app)
    app.button(key="a" + approval).click().run()
    app.button(key="wh_deliver").click().run()
    app.button(key="u" + approval).click().run()
    assert app.session_state["last_decision"]["ok"], app.session_state["last_decision"]
    assert balance(app, "ACC-1001") == 100_000 and balance(app, "ACC-1002") == 50_000


def test_proposer_cannot_approve_own_transfer(app):
    as_user(app, "finance_officer", "bob")  # holds both tools:write and tools:approve
    assert propose(app)["status"] == "awaiting_approval"
    app.button(key="a" + pending_approval(app)).click().run()
    assert not app.session_state["last_decision"]["ok"]
    assert balance(app, "ACC-1001") == 100_000


def test_role_without_ledger_access_sees_nothing_sensitive(app):
    as_user(app, "sales_user", "sam")
    assert any("cannot view ledger" in i.value for i in app.info)
    assert not any(b.key == "wh_deliver" for b in app.button)


def test_assistant_answers_with_sources(app):
    app.chat_input[0].set_value("What is the payment credit period for Alder Supplies?").run()
    assert not app.exception, app.exception
    history = app.session_state["history"]
    assert [h["who"] for h in history] == ["user", "assistant"]
    assert history[1]["text"] and history[1]["citations"]


def test_each_session_has_its_own_ledger():
    a = AppTest.from_file(APP, default_timeout=60).run()
    b = AppTest.from_file(APP, default_timeout=60).run()
    assert store(a) is not store(b)
    store(a).execute("UPDATE ledger_accounts SET balance = 1 WHERE tenant_id='acme' AND id='ACC-1001'")
    assert balance(b, "ACC-1001") == 100_000
