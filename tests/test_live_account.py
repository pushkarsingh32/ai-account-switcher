"""The live Claude Code login can change outside the app (e.g. `/login` in Claude Code).

These tests cover the drift case: config says account A is active, but the live
Keychain slot holds account B's tokens.
"""

import json
from unittest.mock import patch

import pytest

from claude_switcher import core
from claude_switcher.config import AccountInfo, add_account, get_active_account

LIVE = "Claude Code-credentials"


def blob(uuid: str, token: str = "tok", refresh: str = "ref") -> str:
    return json.dumps({
        "claudeAiOauth": {
            "accessToken": token,
            "refreshToken": refresh,
            "expiresAt": 9999999999999,
            "accountUuid": uuid,
        }
    })


class FakeKeychain:
    CLAUDE_SERVICE = LIVE
    CREDENTIALS_LOCK = __import__("threading").RLock()

    def __init__(self, entries: dict[str, str]):
        self.entries = dict(entries)

    def read_credentials(self, service):
        return self.entries.get(service)

    def write_credentials(self, service, account, password):
        self.entries[service] = password

    def delete_credentials(self, service):
        return self.entries.pop(service, None) is not None

    def read_account_attribute(self, service):
        return "user"


@pytest.fixture
def drift(tmp_path):
    """Config: A active, B saved. Live slot: B's tokens."""
    config = tmp_path / "accounts.json"
    add_account(AccountInfo("a@x.com", "max", "", True, "user",
                            oauth_account={"emailAddress": "a@x.com", "accountUuid": "uuid-a"}), config)
    add_account(AccountInfo("b@x.com", "max", "", False, "user",
                            oauth_account={"emailAddress": "b@x.com", "accountUuid": "uuid-b"}), config)
    kc = FakeKeychain({
        LIVE: blob("uuid-b", "live-b"),
        "claude-switcher:a@x.com": blob("uuid-a", "saved-a"),
        "claude-switcher:b@x.com": blob("uuid-b", "", ""),  # blanked by a logout
    })
    with patch.object(core, "keychain", kc), \
         patch.object(core, "_read_oauth_account", return_value={"emailAddress": "b@x.com", "accountUuid": "uuid-b"}), \
         patch.object(core, "_write_oauth_account"):
        yield config, kc


def test_identifies_live_account_by_uuid(drift):
    config, _ = drift
    live = core.identify_live_account(config)
    assert live is not None and live.email == "b@x.com"


def test_reconcile_marks_live_account_active_and_refreshes_its_backup(drift):
    config, kc = drift
    core.reconcile_live_account(config)
    assert get_active_account(config).email == "b@x.com"
    assert json.loads(kc.entries["claude-switcher:b@x.com"])["claudeAiOauth"]["accessToken"] == "live-b"
    # A's backup must be untouched
    assert json.loads(kc.entries["claude-switcher:a@x.com"])["claudeAiOauth"]["accessToken"] == "saved-a"


def test_switch_under_drift_never_overwrites_other_account_backup(drift):
    config, kc = drift
    core.switch_account("a@x.com", config)
    assert json.loads(kc.entries["claude-switcher:a@x.com"])["claudeAiOauth"]["accessToken"] == "saved-a"
    assert json.loads(kc.entries["claude-switcher:b@x.com"])["claudeAiOauth"]["accessToken"] == "live-b"
    assert json.loads(kc.entries[LIVE])["claudeAiOauth"]["accessToken"] == "saved-a"
    assert get_active_account(config).email == "a@x.com"


def test_blank_live_blob_is_never_backed_up(drift):
    config, kc = drift
    kc.entries[LIVE] = blob("uuid-a", "", "")  # logged out, tokens blanked
    core.reconcile_live_account(config)
    assert json.loads(kc.entries["claude-switcher:a@x.com"])["claudeAiOauth"]["accessToken"] == "saved-a"


@pytest.fixture
def clobbered(tmp_path):
    """Real state seen 2026-12-23 after an old-version switch under drift:
    A's entry and backup were overwritten with B's profile and tokens."""
    config = tmp_path / "accounts.json"
    add_account(AccountInfo("a@x.com", "max", "", True, "user",
                            oauth_account={"emailAddress": "b@x.com", "accountUuid": "uuid-b"}), config)
    add_account(AccountInfo("b@x.com", "max", "", False, "user",
                            oauth_account={"emailAddress": "b@x.com", "accountUuid": "uuid-b"}), config)
    kc = FakeKeychain({
        LIVE: blob("uuid-b", "live-b"),
        "claude-switcher:a@x.com": blob("uuid-b", "stale-b"),
        "claude-switcher:b@x.com": blob("uuid-b", "", ""),
    })
    with patch.object(core, "keychain", kc), \
         patch.object(core, "_read_oauth_account", return_value={"emailAddress": "b@x.com", "accountUuid": "uuid-b"}), \
         patch.object(core, "_write_oauth_account"):
        yield config, kc


def test_clobbered_entry_is_not_mistaken_for_live_account(clobbered):
    config, kc = clobbered
    assert core.identify_live_account(config).email == "b@x.com"
    core.reconcile_live_account(config)
    assert get_active_account(config).email == "b@x.com"
    assert json.loads(kc.entries["claude-switcher:b@x.com"])["claudeAiOauth"]["accessToken"] == "live-b"


def test_clobbered_entry_is_flagged(clobbered):
    config, _ = clobbered
    from claude_switcher.config import load_accounts
    by_email = {a.email: a for a in load_accounts(config)}
    assert core.saved_login_belongs_to_account(by_email["a@x.com"]) is False
    assert core.saved_login_belongs_to_account(by_email["b@x.com"]) is True


def test_switch_to_clobbered_entry_is_refused(clobbered):
    config, kc = clobbered
    with pytest.raises(RuntimeError, match="belongs to another account"):
        core.switch_account("a@x.com", config)
    assert json.loads(kc.entries[LIVE])["claudeAiOauth"]["accessToken"] == "live-b"


def test_switch_to_logged_out_backup_is_refused(drift):
    config, kc = drift
    kc.entries[LIVE] = blob("uuid-a", "live-a")
    kc.entries["claude-switcher:b@x.com"] = blob("uuid-b", "", "")
    with patch.object(core, "_read_oauth_account", return_value={"emailAddress": "a@x.com", "accountUuid": "uuid-a"}):
        with pytest.raises(RuntimeError, match="logged out"):
            core.switch_account("b@x.com", config)
    assert json.loads(kc.entries[LIVE])["claudeAiOauth"]["accessToken"] == "live-a"
