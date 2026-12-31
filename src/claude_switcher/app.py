"""macOS menu bar application using rumps."""

import threading
import time
from dataclasses import dataclass, replace
from pathlib import Path

import rumps
from AppKit import NSImage
from Foundation import NSOperationQueue

from claude_switcher import keychain, logos, menu_bar, menu_views, settings_menu
from claude_switcher.account_card import MAX_SHORTCUTS, Suggestion, build_card, shown_percent, suggest_switch
from claude_switcher.account_display import AccountRow, account_rows, avatar_color, avatar_letter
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
from claude_switcher.card_views import BANNER_HEIGHT, AccountCardView, SuggestionView
from claude_switcher.config import (
    AccountInfo,
    BAR_NAME_MAX,
    BAR_STYLE_CUSTOM,
    get_short_name,
    set_short_name,
    load_accounts,
    get_active_account,
    load_settings,
    update_settings,
    REFRESH_MINUTES_CHOICES,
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


@dataclass
class CardRow:
    """One account's card in the current menu, with what is needed to redraw it."""

    account: AccountInfo
    row: AccountRow
    position: int
    has_login: bool
    image: object
    item: rumps.MenuItem
    view: AccountCardView


class ClaudeSwitcherApp(rumps.App):
    def __init__(self):
        icon_path = Path(__file__).parent / "resources" / "icon.png"
        super().__init__("", icon=str(icon_path), template=True, quit_button=None)
        self._app_icon = self._icon_nsimage
        self.config_path = DEFAULT_CONFIG_PATH
        self._usage_state_cache: dict[tuple[str, str], UsageState] = {}
        self._card_rows: list[CardRow] = []
        self._suggestions: dict[str, Suggestion | None] = {}
        self._suggestion_items: dict[str, tuple[rumps.MenuItem, SuggestionView]] = {}
        self._refresh_labels: list = []
        self._last_auto_switch_attempt: dict[str, float] = {}
        self._refresh_in_progress = False
        self._switch_in_progress: set[str] = set()
        self._last_hello: dict[str, float] = {}
        self._codex_last_asked: dict[str, float] = {}
        self._claude_poller = claude_rows.UsagePoller(store_path=claude_rows.LAST_USAGE_PATH)
        self._logo_fetching: set[str] = set()
        self._last_fetch_started = 0.0
        # The account Claude Code is really logged in to; None when logged out or not known yet.
        self._live_claude_email: str | None = None
        # Refresh when the menu opens. NSMenu holds its delegate weakly, so keep a reference.
        self._menu_delegate = menu_views.MenuOpenDelegate.alloc().initWithOpen_close_(self._on_menu_open, self._on_menu_close)
        self._menu_is_open = False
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
        self._card_rows, self._suggestion_items, self._refresh_labels = [], {}, []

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
        add_menu = settings_menu.with_symbol(rumps.MenuItem("Add Account"), "plus.circle", "Add account")
        add_menu.add(rumps.MenuItem(f"{PROVIDER_LABELS['claude']}\u2026", callback=self._on_add_claude_account))
        add_menu.add(rumps.MenuItem(f"{PROVIDER_LABELS['codex']}\u2026", callback=self._on_add_codex_account))
        self.menu.add(add_menu)

        settings = load_settings(self.config_path)
        self.menu.add(settings_menu.build(self, settings, accounts, PROVIDER_LABELS, self._bar_example, APP_NAME))
        self._update_cards()

    def _sync_menu(self, logins: dict[tuple[str, str], bool] | None = None):
        """After a switch or refresh: update the cards in place. The menu is only rebuilt when
        accounts were added, removed or changed, because a rebuild makes an open menu jump.

        logins: which accounts have a saved login, if already read off the main thread.
        """
        logins = logins or {}
        accounts = {account_key(a): a for a in load_accounts(self.config_path)}

        def identity(account, has_login):
            return (account_key(account), account.subscription_type, account.org_name, has_login)

        shown = [identity(r.account, r.has_login) for r in self._card_rows]
        current = [
            identity(a, logins[key] if key in logins else self._has_credentials(a)) for key, a in accounts.items()
        ]
        if sorted(shown) != sorted(current):
            self._rebuild_menu()
            return
        for card_row in self._card_rows:
            card_row.account = accounts[account_key(card_row.account)]
        self._update_cards()

    def _add_provider_section(self, provider: str, accounts, with_refresh: bool = False):
        header = rumps.MenuItem(PROVIDER_LABELS[provider])
        header.set_callback(None)
        header_view, refresh_label = menu_views.section_header(
            PROVIDER_LABELS[provider],
            on_refresh=(lambda: self._on_refresh_usage(None)) if with_refresh else None,
        )
        header._menuitem.setView_(header_view)
        self.menu.add(header)
        if with_refresh:
            self._refresh_labels.append(refresh_label)

        # Always in the menu, hidden until there is something to suggest: showing it later
        # does not need a rebuild, which would disturb an open menu.
        suggestion = rumps.MenuItem(f"suggestion:{provider}", callback=self._on_suggestion_click)
        suggestion._provider = provider
        view = SuggestionView.alloc().initWithHeight_(BANNER_HEIGHT)
        suggestion._menuitem.setView_(view)
        suggestion._menuitem.setHidden_(True)
        self._suggestion_items[provider] = (suggestion, view)
        self.menu.add(suggestion)

        callback = self._on_claude_account_click if provider == "claude" else self._on_codex_account_click
        for account, row in zip(accounts, account_rows(accounts)):
            has_login = self._has_credentials(account)
            position = len(self._card_rows) + 1
            # The title is only the item's key in self.menu.
            item = rumps.MenuItem(
                f"{provider}:{account.email}",
                callback=callback if has_login else None,
                key=str(position) if has_login and position <= MAX_SHORTCUTS else "",
            )
            item._email = account.email
            item._provider = provider
            view = AccountCardView.alloc().initWithHeight_(1)  # show() sets the real height
            item._menuitem.setView_(view)
            self.menu.add(item)
            item._menuitem.setTitle_("")  # the menu's width follows titles, even hidden ones
            self._card_rows.append(CardRow(account, row, position, has_login, self._row_image(row), item, view))

    def _update_cards(self):
        """Redraw every card and suggestion in place from the latest numbers."""
        settings = load_settings(self.config_path)
        now = time.time()
        for card_row in self._card_rows:
            card = build_card(
                card_row.row,
                self._usage_state_cache.get(account_key(card_row.account)),
                active=card_row.account.active,
                has_login=card_row.has_login,
                remaining=settings.show_remaining,
                position=card_row.position,
                now=now,
                format_time=menu_views.friendly_time,
            )
            card_row.view.show(card, card_row.image)
            menu_views.set_spoken_text(card_row.item._menuitem, card.spoken)
        for provider, (item, view) in self._suggestion_items.items():
            self._update_suggestion(provider, item, view, settings)
        for label in self._refresh_labels:
            label.setHidden_(not self._refresh_in_progress)

    def _update_suggestion(self, provider: str, item, view, settings):
        suggestion = self._suggestions.get(provider)
        rows = {r.account.email: r for r in self._card_rows if r.account.provider == provider}
        active = rows.get(suggestion.active_email) if suggestion else None
        target = rows.get(suggestion.target_email) if suggestion else None
        # A switch or removal since the last refresh makes the suggestion outdated.
        visible = bool(active and target and active.account.active)
        if self._menu_is_open:
            # Appearing or disappearing now would push the cards away from the pointer.
            visible = visible and not item._menuitem.isHidden()
            if not visible:
                return
        item._menuitem.setHidden_(not visible)
        if not visible:
            return
        names = {
            r.account.email: get_short_name(settings, provider, r.account.email) or r.row.name for r in (active, target)
        }
        room = shown_percent(suggestion.target_percent, settings.show_remaining)
        title = f"{names[suggestion.active_email]} is near its limit"
        detail = f"{names[suggestion.target_email]} has the most room: {room} {'left' if settings.show_remaining else 'used'}"
        item._email = suggestion.target_email
        menu_views.set_spoken_text(item._menuitem, f"{title}. Switch: {detail}")
        view.show(title, detail)

    def _row_image(self, row):
        """Personal: Gravatar photo (opt-in). Company: logo. Otherwise a letter."""
        personal = row.kind == "personal"
        if personal:
            wanted = load_settings(self.config_path).profile_photos
            key, cached, needs_fetch, fetch = row.email, logos.cached_avatar, logos.avatar_needs_fetch, logos.fetch_avatar
        else:
            wanted = True
            key, cached, needs_fetch, fetch = row.domain, logos.cached_logo, logos.needs_fetch, logos.fetch_logo
        if wanted:
            if needs_fetch(key):
                self._fetch_image_in_background(key, fetch)
            path = cached(key)
            image = NSImage.alloc().initWithContentsOfFile_(str(path)) if path else None
            if image is not None:
                return menu_views.clipped(image, circle=personal)
        letter_from = row.email if personal else row.name
        return menu_views.letter_avatar(avatar_letter(letter_from), avatar_color(key), circle=personal)

    def _fetch_image_in_background(self, key: str, fetch):
        """Run fetch(key) off the main thread once; show the image if one arrived."""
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
                    for card_row in self._card_rows:
                        card_row.image = self._row_image(card_row.row)
                    self._update_cards()
                    self._update_title()

            _on_main_thread(_finish)

        threading.Thread(target=_work, daemon=True).start()

    def _on_choose_bar_style(self, sender):
        update_settings(self.config_path, bar_style=sender._style)
        self._settings_changed()

    def _on_toggle_bar_part(self, sender):
        """Changing a part moves to the custom style, starting from its own saved choices."""
        settings = load_settings(self.config_path)
        changes = {"bar_style": BAR_STYLE_CUSTOM}
        # From a ready-made style the switches look off, so a click there means "show this".
        changes[sender._setting] = settings.bar_style != BAR_STYLE_CUSTOM or not getattr(settings, sender._setting)
        update_settings(self.config_path, **changes)
        self._settings_changed()

    def _on_choose_usage_display(self, sender):
        update_settings(self.config_path, show_remaining=sender._remaining)
        self._settings_changed()

    def _on_edit_short_name(self, sender):
        current = get_short_name(load_settings(self.config_path), sender._provider, sender._email)
        window = rumps.Window(
            title=f"Short name for {sender._name}",
            message=f"Shown in the menu bar, up to {BAR_NAME_MAX} characters. Leave empty for the automatic name.",
            default_text=current or menu_bar.default_short_name(sender._name),
            ok="Save",
            cancel="Cancel",
            dimensions=(220, 24),
        )
        menu_views.bring_to_front()
        response = window.run()
        if response.clicked != 1:
            return
        set_short_name(sender._provider, sender._email, response.text, self.config_path)
        self._settings_changed()

    def _settings_changed(self):
        self._rebuild_menu()
        self._update_title()

    def _on_choose_refresh_minutes(self, sender):
        update_settings(self.config_path, refresh_minutes=sender._minutes)
        # Re-plan from the last refresh, so a shorter choice takes effect at once.
        self._next_refresh_at = self._last_fetch_started + next_refresh_delay(sender._minutes)
        self._rebuild_menu()

    def _on_toggle_setting(self, sender):
        enabled = not getattr(load_settings(self.config_path), sender._setting)
        update_settings(self.config_path, **{sender._setting: enabled})
        self._settings_changed()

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

    def _on_suggestion_click(self, sender):
        self._switch_account(sender._provider, sender._email)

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
                    self._live_claude_email = email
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
                self._sync_menu()
                self._update_title()  # the last known numbers of the new account, at once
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
                self._claude_poller.poll_now()  # a new login replaces what the old one showed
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
        for label in self._refresh_labels:
            label.setHidden_(False)

        def _fetch():
            auto_switch_results = []
            logins = {}
            try:
                # The live login can change outside the app (/login in Claude Code), so
                # all_rows works out who is live from the Keychain before reading usage.
                settings = load_settings(self.config_path)
                claude_live, claude_states = self._claude_poller.all_rows(
                    self.config_path, settings.auto_start_window, self._may_send_hello
                )
                self._live_claude_email = claude_live.email if claude_live else None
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

                for provider in ("claude", "codex"):
                    result = self._attempt_auto_switch(provider)
                    if result:
                        auto_switch_results.append(result)
                accounts = load_accounts(self.config_path)
                logins = {account_key(account): self._has_credentials(account) for account in accounts}
                usage_now = self._current_usage()
                self._suggestions = {
                    provider: suggest_switch(provider, accounts, usage_now, self._can_auto_switch_to)
                    for provider in PROVIDER_LABELS
                }
            finally:
                def _finish():
                    self._refresh_in_progress = False
                    self._sync_menu(logins)
                    self._update_title()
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

    def _bar_inputs(self, settings):
        """What menu_bar needs to describe the live Claude account."""
        accounts = load_accounts(self.config_path)
        live = next((a for a in accounts if a.provider == "claude" and a.email == self._live_claude_email), None)
        if live is None:
            return None, None, settings, None
        return self._current_usage().get(account_key(live)), *self._bar_names(live, settings)

    @staticmethod
    def _bar_names(account, settings):
        # One account at a time, so no '· name' suffix that tells apart same-company rows.
        return account_rows([account])[0].name, settings, get_short_name(settings, account.provider, account.email)

    def _current_usage(self) -> dict[tuple[str, str], UsageState]:
        """Last read usage, without windows that have reset since."""
        now = time.time()
        return {key: state.at(now) for key, state in self._usage_state_cache.items()}

    def _bar_example(self, style: str) -> str:
        settings = replace(load_settings(self.config_path), bar_style=style)
        return menu_bar.bar_title(*self._bar_inputs(settings))

    def _update_title(self):
        """Text and icon in the menu bar, as chosen in Settings -> Menu bar."""
        settings = load_settings(self.config_path)
        pieces = menu_bar.bar_parts(*self._bar_inputs(settings))
        self.title = menu_bar.SEPARATOR.join(text for text, _ in pieces)

        image = None
        if settings.bar_logo:
            image = next((r.image for r in self._card_rows if r.account.provider == "claude" and r.account.active), None)
        self._icon_nsimage = menu_views.bar_icon(image) if image is not None else self._app_icon
        status_app = getattr(self, "_nsapp", None)  # exists once run() has started
        if status_app is not None:
            status_app.setStatusBarIcon()
            reserve = [
                menu_bar.usual_width_example(*self._bar_names(account, settings))
                for account in load_accounts(self.config_path) if account.provider == "claude"
            ]
            menu_views.style_status_item(status_app.nsstatusitem, pieces, menu_bar.SEPARATOR, reserve)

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
            return replace(codex_usage_state(usage), read_at=now)
        except Exception:
            return UsageState(available=False, display="Usage unavailable")

    def _attempt_auto_switch(self, provider: str) -> dict | None:
        settings = load_settings(self.config_path)
        active = get_active_account(self.config_path, provider=provider)
        if not active:
            return None

        usage_now = self._current_usage()
        active_state = usage_now.get(account_key(active))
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
            usage_by_account=usage_now,
            has_credentials=self._can_auto_switch_to,
            threshold=settings.auto_switch_threshold,
        )
        if not target:
            return {"status": "no_target", "provider": provider, "email": active.email}

        try:
            if provider == "claude":
                switch_account(target.email, self.config_path)
                self._live_claude_email = target.email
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

    def _on_refresh_usage(self, _):
        """Refresh usage data for all accounts."""
        self._claude_poller.poll_now()
        self._fetch_all_usage()

    def _on_menu_close(self):
        self._menu_is_open = False

    def _on_menu_open(self):
        settings_menu.refresh_examples(self.menu["Settings"], self._bar_example)
        self._menu_is_open = False  # not on screen yet, so the suggestion may still change
        self._update_cards()  # "updated 3m ago" and reset countdowns move on between refreshes
        self._menu_is_open = True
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

        def refuse_if_active() -> bool:
            active = get_active_account(self.config_path, provider=provider)
            if not active or active.email != email:
                return False
            rumps.alert(
                title="Cannot remove",
                message=f"You cannot remove the active {PROVIDER_LABELS[provider]} account. Switch first.",
            )
            return True

        if refuse_if_active():
            return
        menu_views.bring_to_front()
        confirmed = rumps.alert(
            title=f"Remove {email}?",
            message=(
                f"This deletes the saved {PROVIDER_LABELS[provider]} login from this Mac. "
                "To use the account here again, add it and sign in."
            ),
            ok="Remove",
            cancel="Cancel",
        )
        # Asked again: auto-switch may have made it the active one while the question was open.
        if confirmed != 1 or refuse_if_active():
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
