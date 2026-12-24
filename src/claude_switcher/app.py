"""macOS menu bar application using rumps."""

import threading
import time
from pathlib import Path

import rumps
from AppKit import NSImage
from Foundation import NSOperationQueue, NSMakeSize

from claude_switcher import keychain, logos, menu_views
from claude_switcher.account_display import account_rows, avatar_color, avatar_letter
from claude_switcher.auto_switch import (
    account_key,
    choose_auto_switch_target,
    should_auto_switch,
)
from claude_switcher.codex_core import (
    check_codex_cli,
    import_current_codex_account,
    switch_codex_account,
    add_new_codex_account,
    remove_codex_account,
)
from claude_switcher.codex_usage import (
    fetch_active_codex_usage,
    fetch_codex_usage_for_account,
    codex_usage_state,
)
from claude_switcher.config import (
    load_accounts,
    get_active_account,
    load_settings,
    update_settings,
    REFRESH_MINUTES_CHOICES,
    REFRESH_RANDOM,
    next_refresh_delay,
    set_auto_switch_enabled,
    DEFAULT_CONFIG_PATH,
)
from claude_switcher.core import (
    check_claude_cli,
    import_current_account,
    saved_login_belongs_to_account,
    switch_account,
    add_new_account,
    remove_saved_account,
)
from claude_switcher import claude_rows, warmup
from claude_switcher.usage_state import UsageState


PROVIDER_LABELS = {
    "claude": "Claude Code",
    "codex": "Codex CLI",
}
APP_NAME = "AI Account Switcher"
AUTO_SWITCH_COOLDOWN_SECONDS = 60
# The timer only checks whether a refresh is due; no network work happens per tick.
TICK_SECONDS = 30


def _on_main_thread(fn):
    """Schedule fn() to run on the main thread via Cocoa's operation queue."""
    NSOperationQueue.mainQueue().addOperationWithBlock_(fn)


class ClaudeSwitcherApp(rumps.App):
    def __init__(self):
        icon_path = Path(__file__).parent / "resources" / "icon.png"
        super().__init__("", icon=str(icon_path), template=True, quit_button=None)
        self.config_path = DEFAULT_CONFIG_PATH
        self._usage_cache: dict[tuple[str, str], str] = {}
        self._usage_state_cache: dict[tuple[str, str], UsageState] = {}
        self._usage_items: dict[tuple[str, str], rumps.MenuItem] = {}
        self._last_auto_switch_attempt: dict[str, float] = {}
        self._refresh_in_progress = False
        self._switch_in_progress: set[str] = set()
        self._last_hello: dict[str, float] = {}
        self._codex_last_asked: dict[str, float] = {}
        self._claude_poller = claude_rows.UsagePoller(store_path=claude_rows.LAST_USAGE_PATH)
        self._logo_fetching: set[str] = set()
        self._last_fetch_started = 0.0
        # Refresh when the menu opens. NSMenu holds its delegate weakly, so keep a reference.
        self._menu_delegate = menu_views.MenuOpenDelegate.alloc().initWithCallback_(self._on_menu_open)
        self.menu._menu.setDelegate_(self._menu_delegate)
        # The app decides when the active account is due (fixed or random delay); the
        # poller only keeps a floor just under the 2-minute minimum.
        self._claude_poller.live_interval = min(REFRESH_MINUTES_CHOICES) * 60 - TICK_SECONDS
        self._next_refresh_at = 0.0
        self._first_launch()
        self._rebuild_menu()
        self._fetch_all_usage()
        self._auto_switch_timer = rumps.Timer(self._on_tick, TICK_SECONDS)
        self._auto_switch_timer.start()

    def _first_launch(self):
        """Import existing Claude and Codex accounts on first launch."""
        if self.config_path.exists():
            return

        imported_any = False
        claude_available = check_claude_cli()
        codex_available = check_codex_cli()

        if claude_available:
            imported = import_current_account(self.config_path)
            if imported:
                imported_any = True
                self._notify("Claude account imported", f"{imported.email} ({imported.subscription_type})")

        if codex_available:
            try:
                imported = import_current_codex_account(self.config_path)
            except Exception as exc:
                imported = None
                self._notify("Codex import skipped", str(exc))
            if imported:
                imported_any = True
                self._notify("Codex account imported", f"{imported.email} ({imported.subscription_type})")

        if not imported_any and not claude_available and not codex_available:
            rumps.alert(
                title="CLI not found",
                message="Please install Claude Code or Codex CLI before using AI Account Switcher.",
            )

    def _rebuild_menu(self):
        """Rebuild the menu from current account state."""
        accounts = load_accounts(self.config_path)
        self.menu.clear()
        menu_views.release_targets()
        self._usage_items = {}

        claude_accounts = [a for a in accounts if a.provider == "claude"]
        codex_accounts = [a for a in accounts if a.provider == "codex"]

        # The refresh button sits on the first section header (it refreshes everything).
        first = True
        for provider, provider_accounts in (("claude", claude_accounts), ("codex", codex_accounts)):
            if not provider_accounts:
                continue
            if not first:
                self.menu.add(rumps.separator)
            self._add_provider_section(provider, provider_accounts, with_refresh=first)
            first = False

        self.menu.add(rumps.separator)
        add_menu = self._with_symbol(rumps.MenuItem("Add Account"), "plus.circle", "Add account")
        add_menu.add(rumps.MenuItem(f"{PROVIDER_LABELS['claude']}\u2026", callback=self._on_add_claude_account))
        add_menu.add(rumps.MenuItem(f"{PROVIDER_LABELS['codex']}\u2026", callback=self._on_add_codex_account))
        self.menu.add(add_menu)

        if accounts:
            remove_menu = self._with_symbol(rumps.MenuItem("Remove Account"), "minus.circle", "Remove account")
            for account in accounts:
                provider_label = "Claude" if account.provider == "claude" else "Codex"
                # Full email here on purpose: removing is destructive, so show exactly which login.
                item = rumps.MenuItem(f"{account.email} ({provider_label})", callback=self._on_remove_account)
                item._email = account.email
                item._provider = account.provider
                remove_menu.add(item)
            self.menu.add(remove_menu)

        self._add_settings_menu()
        self.menu.add(rumps.separator)
        quit_item = rumps.MenuItem(f"Quit {APP_NAME}", callback=rumps.quit_application, key="q")
        self.menu.add(quit_item)

    @staticmethod
    def _with_symbol(item, name: str, description: str):
        image = menu_views.symbol(name, description)
        if image is not None:
            item._menuitem.setImage_(image)
        return item

    def _add_provider_section(self, provider: str, accounts, with_refresh: bool = False):
        header = rumps.MenuItem(PROVIDER_LABELS[provider])
        header.set_callback(None)
        header._menuitem.setView_(menu_views.section_header(
            PROVIDER_LABELS[provider],
            on_refresh=(lambda: self._on_refresh_usage(None)) if with_refresh else None,
        ))
        self.menu.add(header)

        rows = {row.email: row for row in account_rows(accounts)}
        for account in accounts:
            row = rows[account.email]
            has_creds = self._has_credentials(account)
            if has_creds:
                callback = (
                    self._on_claude_account_click
                    if provider == "claude"
                    else self._on_codex_account_click
                )
                item = rumps.MenuItem(row.label, callback=callback)
            else:
                item = rumps.MenuItem(f"{row.label}: unavailable", callback=None)
            item.state = 1 if account.active else 0
            item._menuitem.setToolTip_(row.tooltip)
            image = self._row_image(row)
            if image is not None:
                item._menuitem.setImage_(image)
            item._email = account.email
            item._provider = provider
            self.menu.add(item)

            if has_creds:
                key = account_key(account)
                cached = self._usage_cache.get(key, "\u2022\u2022\u2022")
                usage_label = rumps.MenuItem(f"       \u2502  {cached}", callback=None)
                usage_label._email = account.email
                usage_label._provider = provider
                self._usage_items[key] = usage_label
                self.menu.add(usage_label)

    def _row_image(self, row):
        """Personal: Gravatar photo (opt-in) or a letter avatar. Company: logo, else a building."""
        if row.kind == "personal":
            return self._personal_image(row.email)
        path = logos.cached_logo(row.domain)
        image = NSImage.alloc().initWithContentsOfFile_(str(path)) if path else None
        if image is None:
            symbol = "person.crop.circle.fill" if row.kind == "personal" else "building.2.fill"
            description = "Personal account" if row.kind == "personal" else "Company account"
            image = NSImage.imageWithSystemSymbolName_accessibilityDescription_(symbol, description)
            if image is not None:
                image.setTemplate_(True)
        if image is not None:
            image.setSize_(NSMakeSize(16, 16))
        if row.domain and logos.needs_fetch(row.domain):
            self._fetch_image_in_background(row.domain, logos.fetch_logo)
        return image

    def _personal_image(self, email: str):
        if load_settings(self.config_path).profile_photos:
            path = logos.cached_avatar(email)
            photo = NSImage.alloc().initWithContentsOfFile_(str(path)) if path else None
            if photo is not None:
                return menu_views.circular(photo)
            if logos.avatar_needs_fetch(email):
                self._fetch_image_in_background(email, logos.fetch_avatar)
        return menu_views.letter_avatar(avatar_letter(email), avatar_color(email))

    def _fetch_image_in_background(self, key: str, fetch):
        """Run fetch(key) off the main thread once; rebuild the menu if an image arrived."""
        if key in self._logo_fetching:
            return
        self._logo_fetching.add(key)

        def _work():
            try:
                found = fetch(key)
            except Exception:
                found = None

            def _finish():
                self._logo_fetching.discard(key)
                if found:
                    self._rebuild_menu()

            _on_main_thread(_finish)

        threading.Thread(target=_work, daemon=True).start()

    def _add_settings_menu(self):
        settings = load_settings(self.config_path)
        settings_menu = self._with_symbol(rumps.MenuItem("Settings"), "gearshape", "Settings")

        auto_menu = rumps.MenuItem("Auto-switch at limit")
        for provider in ("claude", "codex"):
            item = rumps.MenuItem(PROVIDER_LABELS[provider], callback=self._on_toggle_auto_switch)
            item._provider = provider
            item.state = 1 if settings.auto_switch.get(provider, False) else 0
            auto_menu.add(item)
        settings_menu.add(auto_menu)

        bar_menu = rumps.MenuItem("Menu bar shows")
        for title, name in (
            ("Account name", "bar_account"),
            ("5-hour usage", "bar_session"),
            ("Weekly usage", "bar_weekly"),
        ):
            item = rumps.MenuItem(title, callback=self._on_toggle_setting)
            item._setting = name
            item.state = 1 if getattr(settings, name) else 0
            bar_menu.add(item)
        settings_menu.add(bar_menu)

        refresh_menu = rumps.MenuItem("Refresh every")
        for minutes in REFRESH_MINUTES_CHOICES:
            item = rumps.MenuItem(f"{minutes} minutes", callback=self._on_choose_refresh_minutes)
            item._minutes = minutes
            item.state = 1 if settings.refresh_minutes == minutes else 0
            refresh_menu.add(item)
        refresh_menu.add(rumps.separator)
        low, high = min(REFRESH_MINUTES_CHOICES), max(REFRESH_MINUTES_CHOICES)
        item = rumps.MenuItem(f"Random ({low}\u2013{high} minutes)", callback=self._on_choose_refresh_minutes)
        item._minutes = REFRESH_RANDOM
        item.state = 1 if settings.refresh_minutes == REFRESH_RANDOM else 0
        refresh_menu.add(item)
        settings_menu.add(refresh_menu)

        for title, name in (
            ("Auto-start 5h window (Claude)", "auto_start_window"),
            ("Show notifications", "notifications"),
            ("Profile photos (Gravatar)", "profile_photos"),
        ):
            item = rumps.MenuItem(title, callback=self._on_toggle_setting)
            item._setting = name
            item.state = 1 if getattr(settings, name) else 0
            settings_menu.add(item)
        self.menu.add(settings_menu)

    def _on_choose_refresh_minutes(self, sender):
        update_settings(self.config_path, refresh_minutes=sender._minutes)
        # Re-plan from the last refresh, so a shorter choice takes effect at once.
        self._next_refresh_at = self._last_fetch_started + next_refresh_delay(sender._minutes)
        self._rebuild_menu()

    def _on_toggle_setting(self, sender):
        enabled = not getattr(load_settings(self.config_path), sender._setting)
        update_settings(self.config_path, **{sender._setting: enabled})
        sender.state = 1 if enabled else 0
        if sender._setting.startswith("bar_"):
            self._update_title()
        elif sender._setting == "profile_photos":
            self._rebuild_menu()

    def _notify(self, subtitle: str, message: str, important: bool = False):
        """Routine notifications obey the setting; problems (important=True) always show."""
        if important or load_settings(self.config_path).notifications:
            rumps.notification(title=APP_NAME, subtitle=subtitle, message=message)

    def _has_credentials(self, account) -> bool:
        service = (
            f"claude-switcher:{account.email}"
            if account.provider == "claude"
            else f"codex-switcher:{account.email}"
        )
        return keychain.read_credentials(service) is not None

    def _can_auto_switch_to(self, account) -> bool:
        """Skip saved logins that would fail or install another account's tokens."""
        if not self._has_credentials(account):
            return False
        if account.provider != "claude":
            return True
        state = self._usage_state_cache.get(account_key(account))
        if state and state.display in (claude_rows.CLOBBERED_LABEL, claude_rows.LOGIN_REQUIRED_LABEL):
            return False
        return saved_login_belongs_to_account(account)

    def _on_claude_account_click(self, sender):
        self._switch_account("claude", sender._email)

    def _on_codex_account_click(self, sender):
        self._switch_account("codex", sender._email)

    def _switch_account(self, provider: str, email: str):
        active = get_active_account(self.config_path, provider=provider)
        if active and active.email == email:
            return
        if provider in self._switch_in_progress:
            self._notify(f"{PROVIDER_LABELS[provider]} switch already running", "Wait for the current switch to finish.", important=True)
            return

        self._switch_in_progress.add(provider)

        def _switch():
            error = None
            try:
                if provider == "claude":
                    switch_account(email, self.config_path)
                else:
                    switch_codex_account(email, self.config_path)
            except Exception as exc:
                error = str(exc)

            def _finish():
                self._switch_in_progress.discard(provider)
                if error:
                    rumps.alert(title="Error", message=error)
                else:
                    self._notify(f"{PROVIDER_LABELS[provider]} account switched", email)
                self._rebuild_menu()
                self._claude_poller.poll_now()
                self._fetch_all_usage()

            _on_main_thread(_finish)

        threading.Thread(target=_switch, daemon=True).start()

    def _on_add_claude_account(self, _):
        """Add a new Claude Code account via claude auth login."""
        if not check_claude_cli():
            rumps.alert(
                title="Claude CLI not found",
                message="Please install Claude Code before adding an account.",
            )
            return

        def _add():
            try:
                result = add_new_account(self.config_path)
                if result:
                    subtitle, message = (
                        "Claude account added",
                        f"{result.email} ({result.subscription_type})",
                    )
                else:
                    subtitle, message = (
                        "Cancelled",
                        "Login was cancelled or failed.",
                    )
            except Exception as exc:
                subtitle, message = "Error", str(exc)

            def _finish():
                self._notify(subtitle, message, important=subtitle == "Error")
                self._rebuild_menu()
                self._fetch_all_usage()

            _on_main_thread(_finish)

        threading.Thread(target=_add, daemon=True).start()

    def _on_add_codex_account(self, _):
        """Add a new Codex CLI account via codex login."""
        if not check_codex_cli():
            rumps.alert(
                title="Codex CLI not found",
                message="Please install Codex CLI before adding an account.",
            )
            return

        def _add():
            try:
                result = add_new_codex_account(self.config_path)
                if result:
                    subtitle, message = (
                        "Codex account added",
                        f"{result.email} ({result.subscription_type})",
                    )
                else:
                    subtitle, message = (
                        "Cancelled",
                        "Login was cancelled or failed.",
                    )
            except Exception as exc:
                subtitle, message = "Error", str(exc)

            def _finish():
                self._notify(subtitle, message, important=subtitle == "Error")
                self._rebuild_menu()
                self._fetch_all_usage()

            _on_main_thread(_finish)

        threading.Thread(target=_add, daemon=True).start()

    def _on_toggle_auto_switch(self, sender):
        provider = sender._provider
        settings = load_settings(self.config_path)
        enabled = not settings.auto_switch.get(provider, False)
        set_auto_switch_enabled(provider, enabled, self.config_path)
        self._rebuild_menu()
        self._notify(f"Auto-switch {PROVIDER_LABELS[provider]}", "Enabled" if enabled else "Disabled")

    def _fetch_all_usage(self):
        """Fetch usage for all accounts in a background thread."""
        if self._refresh_in_progress:
            return
        self._refresh_in_progress = True
        self._last_fetch_started = time.time()
        # Any refresh (timer, menu open, switch) pushes the next background one back.
        refresh_setting = load_settings(self.config_path).refresh_minutes
        self._next_refresh_at = self._last_fetch_started + next_refresh_delay(refresh_setting)
        before = get_active_account(self.config_path, provider="claude")

        def _fetch():
            auto_switch_results = []
            active_changed = False
            try:
                # The live login can change outside the app (/login in Claude Code), so
                # all_rows works out who is live from the Keychain before reading usage.
                settings = load_settings(self.config_path)
                claude_live, claude_states = self._claude_poller.all_rows(
                    self.config_path, settings.auto_start_window, self._may_send_hello
                )
                after = get_active_account(self.config_path, provider="claude")
                active_changed = (before and before.email) != (after and after.email)
                self._title_state = claude_states.get(claude_live.email) if claude_live else None
                codex_active = get_active_account(self.config_path, provider="codex")

                for account in load_accounts(self.config_path):
                    if account.provider == "claude":
                        state = claude_states.get(account.email)
                        if state is None:
                            continue
                    else:
                        state = self._codex_state(account, codex_active)
                    key = account_key(account)
                    self._usage_state_cache[key] = state
                    self._usage_cache[key] = state.display

                for provider in ("claude", "codex"):
                    result = self._attempt_auto_switch(provider)
                    if result:
                        auto_switch_results.append(result)
            finally:
                def _finish():
                    self._refresh_in_progress = False
                    if active_changed or any(result["status"] == "switched" for result in auto_switch_results):
                        self._rebuild_menu()
                    self._update_title()
                    self._update_usage_labels()
                    for result in auto_switch_results:
                        self._notify_auto_switch_result(result)
                    if any(result["status"] == "switched" for result in auto_switch_results):
                        self._fetch_all_usage()

                _on_main_thread(_finish)

        threading.Thread(target=_fetch, daemon=True).start()

    def _may_send_hello(self, email: str) -> bool:
        now = time.time()
        if now - self._last_hello.get(email, 0) < warmup.COOLDOWN_SECONDS:
            return False
        self._last_hello[email] = now
        return True

    def _update_title(self):
        """Show the parts chosen in Settings -> Menu bar shows next to the icon."""
        live = get_active_account(self.config_path, provider="claude")
        # Only the live account, so no '· name' suffix that tells apart same-company rows.
        row = account_rows([live])[0] if live else None
        self.title = claude_rows.menu_bar_title(
            getattr(self, "_title_state", None), row.name if row else None, load_settings(self.config_path)
        )

    def _codex_state(self, account, active_account) -> UsageState:
        """Codex usage, asked at most once per MIN_GAP_SECONDS per account."""
        now = time.time()
        cached = self._usage_state_cache.get(account_key(account))
        if cached and now - self._codex_last_asked.get(account.email, 0) < claude_rows.MIN_GAP_SECONDS:
            return cached
        self._codex_last_asked[account.email] = now
        try:
            usage = (
                fetch_active_codex_usage()
                if active_account and active_account.email == account.email
                else fetch_codex_usage_for_account(account.email)
            )
            return codex_usage_state(usage)
        except Exception:
            return UsageState(available=False, display="Usage unavailable")

    def _attempt_auto_switch(self, provider: str) -> dict | None:
        settings = load_settings(self.config_path)
        active = get_active_account(self.config_path, provider=provider)
        if not active:
            return None

        active_state = self._usage_state_cache.get(account_key(active))
        if not active_state or not should_auto_switch(
            active_state,
            settings.auto_switch.get(provider, False),
            settings.auto_switch_threshold,
        ):
            return None

        now = time.time()
        last_attempt = self._last_auto_switch_attempt.get(provider, 0)
        if now - last_attempt < AUTO_SWITCH_COOLDOWN_SECONDS:
            return None
        self._last_auto_switch_attempt[provider] = now

        accounts = load_accounts(self.config_path)
        target = choose_auto_switch_target(
            provider=provider,
            accounts=accounts,
            active_email=active.email,
            usage_by_account=self._usage_state_cache,
            has_credentials=self._can_auto_switch_to,
            threshold=settings.auto_switch_threshold,
        )
        if not target:
            return {"status": "no_target", "provider": provider, "email": active.email}

        try:
            if provider == "claude":
                switch_account(target.email, self.config_path)
            else:
                switch_codex_account(target.email, self.config_path)
        except Exception as exc:
            return {
                "status": "error",
                "provider": provider,
                "email": active.email,
                "message": str(exc),
            }

        return {"status": "switched", "provider": provider, "email": target.email}

    def _notify_auto_switch_result(self, result: dict):
        provider = result["provider"]
        label = PROVIDER_LABELS[provider]
        if result["status"] == "switched":
            self._notify(f"Auto-switched {label}", result["email"])
        elif result["status"] == "no_target":
            self._notify(f"{label} limit reached", "No available account to switch to.", important=True)
        elif result["status"] == "error":
            self._notify(f"{label} auto-switch failed", result.get("message", "Unknown error"), important=True)

    def _update_usage_labels(self):
        """Update usage labels in the menu from cache."""
        for key, item in self._usage_items.items():
            usage_text = self._usage_cache.get(key, "Usage unavailable")
            item.title = f"       \u2502  {usage_text}"

    def _on_refresh_usage(self, _):
        """Refresh usage data for all accounts."""
        self._claude_poller.poll_now()
        self._fetch_all_usage()

    def _on_menu_open(self):
        # Floor for the whole refresh (Codex has no per-account poller); Claude accounts
        # are further limited per account by the poller and Retry-After.
        if time.time() - self._last_fetch_started < claude_rows.MENU_OPEN_MIN_AGE_SECONDS:
            return
        self._claude_poller.refresh_stale()
        self._fetch_all_usage()

    def _on_tick(self, _):
        if time.time() >= self._next_refresh_at:
            self._fetch_all_usage()

    def _on_remove_account(self, sender):
        """Remove a saved account."""
        email = sender._email
        provider = sender._provider
        active = get_active_account(self.config_path, provider=provider)

        if active and active.email == email:
            rumps.alert(
                title="Cannot remove",
                message=f"You cannot remove the active {PROVIDER_LABELS[provider]} account. Switch first.",
            )
            return

        if provider == "claude":
            remove_saved_account(email, self.config_path)
        else:
            remove_codex_account(email, self.config_path)
        self._notify(f"{PROVIDER_LABELS[provider]} account removed", email)
        self._rebuild_menu()
        self._fetch_all_usage()


def main():
    ClaudeSwitcherApp().run()


if __name__ == "__main__":
    main()
