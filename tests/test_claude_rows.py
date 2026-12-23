"""The user's symptom: with 3+ accounts, a row showed another account's usage or none."""

import json
from unittest.mock import patch

import pytest

from claude_switcher import claude_rows, core, usage
from claude_switcher.config import AccountInfo, add_account

from tests.test_live_account import FakeKeychain, LIVE, blob

PERCENT_BY_TOKEN = {"live-b": 34.0, "saved-a": 63.0, "saved-c": 10.0}


def fake_request(token):
    if token not in PERCENT_BY_TOKEN:
        return {"error": {"code": "unauthorized"}}
    return {"five_hour": {"utilization": PERCENT_BY_TOKEN[token], "resets_at": "2099-01-01T00:00:00Z"}}


@pytest.fixture
def three_accounts(tmp_path):
    """Config says A is active; the live login is B (changed via /login); C is idle."""
    config = tmp_path / "accounts.json"
    for email, active in (("a@x.com", True), ("b@x.com", False), ("c@x.com", False)):
        uuid = "uuid-" + email[0]
        add_account(AccountInfo(email, "max", "", active, "user",
                                oauth_account={"emailAddress": email, "accountUuid": uuid}), config)
    kc = FakeKeychain({
        LIVE: blob("uuid-b", "live-b"),
        "claude-switcher:a@x.com": blob("uuid-a", "saved-a"),
        "claude-switcher:b@x.com": blob("uuid-b", "", ""),
        "claude-switcher:c@x.com": blob("uuid-c", "saved-c"),
    })
    with patch.object(core, "keychain", kc), patch.object(usage, "keychain", kc), \
         patch.object(core, "_read_oauth_account", return_value={"emailAddress": "b@x.com", "accountUuid": "uuid-b"}), \
         patch.object(core, "_write_oauth_account"), \
         patch.object(usage, "_request_usage", side_effect=fake_request):
        yield config, kc


def test_each_row_shows_its_own_account(three_accounts):
    config, _ = three_accounts
    live, states = claude_rows.all_rows(config)
    assert live.email == "b@x.com"
    assert states["a@x.com"].windows[0].percent == 63.0
    assert states["b@x.com"].windows[0].percent == 34.0
    assert states["c@x.com"].windows[0].percent == 10.0
