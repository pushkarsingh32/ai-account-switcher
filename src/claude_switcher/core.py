"""Business logic for account management."""

import json
import re
import shutil
import subprocess
import functools
import time
from pathlib import Path

from claude_switcher import keychain
from claude_switcher.config import (
    AccountInfo,
    add_account,
    get_active_account,
    load_accounts,
    remove_account,
    set_active_account,
    DEFAULT_CONFIG_PATH,
)

CLAUDE_SERVICE = keychain.CLAUDE_SERVICE
CLAUDE_STATE_FILE = Path.home() / ".claude.json"

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _validate_email(email: str) -> str:
    """Validate email before using it in Keychain service names."""
    if not _EMAIL_RE.match(email) or len(email) > 254:
        raise RuntimeError(f"Invalid email format: {email}")
    return email


def _read_oauth_account() -> dict | None:
    """Read the oauthAccount object from ~/.claude.json."""
    try:
        data = json.loads(CLAUDE_STATE_FILE.read_text(encoding="utf-8"))
        return data.get("oauthAccount")
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return None


def _write_oauth_account(oauth_account: dict) -> None:
    """Write the oauthAccount object into ~/.claude.json (merge, not overwrite)."""
    try:
        data = json.loads(CLAUDE_STATE_FILE.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return
    data["oauthAccount"] = oauth_account
    CLAUDE_STATE_FILE.write_text(json.dumps(data), encoding="utf-8")


_EXTRA_PATHS = [
    Path.home() / ".local" / "bin",
    Path("/usr/local/bin"),
    Path("/opt/homebrew/bin"),
]


def _find_claude() -> str | None:
    """Find the claude binary, checking common install locations beyond PATH."""
    found = shutil.which("claude")
    if found:
        return found
    for d in _EXTRA_PATHS:
        candidate = d / "claude"
        if candidate.is_file():
            return str(candidate)
    return None


def check_claude_cli() -> bool:
    """Check if the claude CLI is available."""
    return _find_claude() is not None


def _claude_cmd() -> str:
    """Return the path to the claude binary, or 'claude' as fallback."""
    return _find_claude() or "claude"


def get_auth_status() -> dict | None:
    """Run `claude auth status --json` and return parsed JSON, or None on failure."""
    result = subprocess.run(
        [_claude_cmd(), "auth", "status", "--json"],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        return None
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError:
        return None


def run_auth_logout() -> None:
    """Run `claude auth logout`."""
    subprocess.run([_claude_cmd(), "auth", "logout"], capture_output=True, text=True)


def run_auth_login() -> bool:
    """Run `claude auth login`. Returns True if successful (exit code 0)."""
    result = subprocess.run([_claude_cmd(), "auth", "login"])
    return result.returncode == 0


def import_current_account(config_path: Path = DEFAULT_CONFIG_PATH) -> AccountInfo | None:
    """Import the currently logged-in Claude Code account. Returns AccountInfo or None."""
    # Retry keychain read — after login, credentials may not be written yet
    creds = None
    for _ in range(5):
        creds = keychain.read_credentials(CLAUDE_SERVICE)
        if creds:
            break
        time.sleep(1)
    if not creds:
        return None

    acct_attr = keychain.read_account_attribute(CLAUDE_SERVICE) or "unknown"

    status = get_auth_status()
    if status and status.get("email"):
        email = status["email"]
        sub_type = status.get("subscriptionType", "unknown")
        org_name = status.get("orgName", "")
    else:
        try:
            email = json.loads(creds).get("email", "unknown@unknown")
        except (json.JSONDecodeError, AttributeError):
            return None
        sub_type = "unknown"
        org_name = ""

    _validate_email(email)
    keychain.write_credentials(f"claude-switcher:{email}", acct_attr, creds)

    oauth_account = _read_oauth_account()

    account = AccountInfo(
        email=email,
        subscription_type=sub_type,
        org_name=org_name,
        active=True,
        keychain_account=acct_attr,
        oauth_account=oauth_account,
        provider="claude",
    )
    add_account(account, config_path)
    set_active_account(email, config_path, provider="claude")
    return account


def _with_credentials_lock(fn):
    """Serialise credential read-modify-write with background token refresh."""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        with keychain.CREDENTIALS_LOCK:
            return fn(*args, **kwargs)
    return wrapper


def _oauth_fields(creds_json: str | None) -> dict:
    try:
        data = json.loads(creds_json or "")
        oauth = data.get("claudeAiOauth")
        return oauth if isinstance(oauth, dict) else {}
    except (json.JSONDecodeError, AttributeError):
        return {}


def is_usable_credentials(creds_json: str | None) -> bool:
    """False for blobs Claude Code blanks on logout (empty access/refresh token)."""
    oauth = _oauth_fields(creds_json)
    return bool(oauth.get("accessToken")) and bool(oauth.get("refreshToken"))


def account_uuid(account: AccountInfo) -> str | None:
    """The account's own uuid, or None if its stored profile belongs to someone else.

    Older versions could copy another account's profile into an entry (switching while
    the live login had changed outside the app), so the profile is only trusted when
    its email matches the entry.
    """
    profile = account.oauth_account or {}
    profile_email = profile.get("emailAddress")
    if profile_email and profile_email != account.email:
        return None
    return profile.get("accountUuid")


def saved_login_belongs_to_account(account: AccountInfo) -> bool:
    """False when the account's Keychain backup holds a different account's tokens."""
    profile_email = (account.oauth_account or {}).get("emailAddress")
    if profile_email and profile_email != account.email:
        return False
    own_uuid = account_uuid(account)
    saved_uuid = _oauth_fields(keychain.read_credentials(f"claude-switcher:{account.email}")).get("accountUuid")
    return not (own_uuid and saved_uuid and own_uuid != saved_uuid)


def identify_live_account(config_path: Path = DEFAULT_CONFIG_PATH) -> AccountInfo | None:
    """Return the saved Claude account that the live Claude Code login belongs to.

    The live login can change outside this app (`/login`, `claude auth login`), so the
    config's `active` flag is not trusted. Match on accountUuid from the live Keychain
    blob, falling back to the email in ~/.claude.json.
    """
    accounts = [a for a in load_accounts(config_path) if a.provider == "claude"]
    live_uuid = _oauth_fields(keychain.read_credentials(CLAUDE_SERVICE)).get("accountUuid")
    if live_uuid:
        for account in accounts:
            if account_uuid(account) == live_uuid:
                return account
    live_email = (_read_oauth_account() or {}).get("emailAddress")
    if live_email:
        for account in accounts:
            if account.email == live_email:
                return account
    return None


@_with_credentials_lock
def reconcile_live_account(config_path: Path = DEFAULT_CONFIG_PATH) -> AccountInfo | None:
    """Make config + backups agree with the live login. Returns the live account.

    Marks the live account active and copies the live tokens into its own backup
    (Claude Code rotates tokens, so the backup would otherwise go stale). A blanked
    blob is never written over a backup.
    """
    live = identify_live_account(config_path)
    creds = keychain.read_credentials(CLAUDE_SERVICE)
    if not live:
        # Logged in as an account the app has never seen: save it rather than lose it.
        if is_usable_credentials(creds) and _oauth_fields(creds).get("accountUuid"):
            return import_current_account(config_path)
        return None
    service = f"claude-switcher:{live.email}"
    if is_usable_credentials(creds) and keychain.read_credentials(service) != creds:
        keychain.write_credentials(service, live.keychain_account, creds)
    current_oauth = _read_oauth_account()
    if current_oauth and current_oauth.get("emailAddress") == live.email and current_oauth != live.oauth_account:
        live.oauth_account = current_oauth
        add_account(live, config_path)
    if not live.active:
        set_active_account(live.email, config_path, provider="claude")
        live.active = True
    return live


@_with_credentials_lock
def switch_account(target_email: str, config_path: Path = DEFAULT_CONFIG_PATH) -> None:
    """Switch to a different account. Saves the live credentials under their real owner first."""
    reconcile_live_account(config_path)

    _validate_email(target_email)
    target_creds = keychain.read_credentials(f"claude-switcher:{target_email}")
    if not target_creds:
        raise RuntimeError(f"Credentials not found in Keychain for {target_email}")

    accounts = load_accounts(config_path)
    target_account = next(
        (a for a in accounts if a.email == target_email and a.provider == "claude"), None
    )
    if not target_account:
        raise RuntimeError(f"Account {target_email} not found in config")
    if not saved_login_belongs_to_account(target_account):
        raise RuntimeError(
            f"The saved login for {target_email} belongs to another account. "
            "Remove it and add it again."
        )
    if not is_usable_credentials(target_creds):
        raise RuntimeError(f"The saved login for {target_email} was logged out. Add the account again.")

    keychain.write_credentials(CLAUDE_SERVICE, target_account.keychain_account, target_creds)

    # Restore target's oauthAccount into ~/.claude.json
    if target_account.oauth_account:
        _write_oauth_account(target_account.oauth_account)

    set_active_account(target_email, config_path, provider="claude")


def add_new_account(config_path: Path = DEFAULT_CONFIG_PATH) -> AccountInfo | None:
    """Add a new account via claude auth login. Returns AccountInfo or None if cancelled."""
    active = reconcile_live_account(config_path) or get_active_account(config_path)

    run_auth_logout()

    # Ensure all "Claude Code-credentials" entries are gone before login.
    # claude auth logout may not clean up the Keychain properly, and leftover
    # entries cause security find-generic-password -w to return the OLD token
    # instead of the freshly-issued one after login.
    while keychain.delete_credentials(CLAUDE_SERVICE):
        pass

    if not run_auth_login():
        if active:
            prev_creds = keychain.read_credentials(f"claude-switcher:{active.email}")
            if prev_creds:
                keychain.write_credentials(CLAUDE_SERVICE, active.keychain_account, prev_creds)
        return None

    try:
        return import_current_account(config_path)
    except Exception:
        # Login succeeded but import failed — restore previous account
        if active:
            prev_creds = keychain.read_credentials(f"claude-switcher:{active.email}")
            if prev_creds:
                keychain.write_credentials(CLAUDE_SERVICE, active.keychain_account, prev_creds)
        return None


def remove_saved_account(email: str, config_path: Path = DEFAULT_CONFIG_PATH) -> None:
    """Remove a saved account from config and Keychain."""
    keychain.delete_credentials(f"claude-switcher:{email}")
    remove_account(email, config_path)
