"""How an account is shown in the menu: short label, icon kind, hover text.

Everything is derived from the account's own data (email domain, plan, org name),
so it works for any user without configuration.
"""

import hashlib
import re
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import urljoin

from claude_switcher.config import AccountInfo

# Free mailbox providers: an address here is a person, not a company.
PUBLIC_MAIL_DOMAINS = frozenset({
    "gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com", "msn.com",
    "icloud.com", "me.com", "mac.com", "yahoo.com", "ymail.com", "aol.com",
    "proton.me", "protonmail.com", "pm.me", "gmx.com", "gmx.de", "gmx.net",
    "yandex.com", "yandex.ru", "mail.ru", "zoho.com", "fastmail.com", "hey.com",
    "tutanota.com", "tuta.io", "qq.com", "163.com", "126.com", "naver.com",
})
# Individual plans (Claude: free/pro/max; ChatGPT/Codex: free/plus/pro).
PERSONAL_PLANS = frozenset({"free", "pro", "max", "plus"})


@dataclass(frozen=True)
class AccountRow:
    email: str
    provider: str
    kind: str  # "personal" | "company"
    name: str  # short name, e.g. "Acme" or "Personal"
    plan: str
    label: str  # name plus plan, e.g. "Acme (team)"
    tooltip: str
    domain: str | None  # company domain to take the logo from


def _domain(email: str) -> str:
    return email.rsplit("@", 1)[-1].lower()


def _is_personal(account: AccountInfo) -> bool:
    return _domain(account.email) in PUBLIC_MAIL_DOMAINS or (
        (account.subscription_type or "").lower() in PERSONAL_PLANS
    )


def _company_name(account: AccountInfo) -> str:
    org = (account.org_name or "").strip()
    if org and "@" not in org:
        return re.sub(r"[-_]+", " ", org)
    return _domain(account.email).split(".")[0].capitalize()


def account_rows(accounts: list[AccountInfo]) -> list[AccountRow]:
    """Build display rows; rows that would share a label get the email's local part."""
    base = []
    for account in accounts:
        kind = "personal" if _is_personal(account) else "company"
        name = "Personal" if kind == "personal" else _company_name(account)
        base.append((account, kind, name))

    # sam@gmail.com and sam@outlook.com need the whole address to be told apart.
    shorts = [(a.provider, name, a.email.split("@", 1)[0]) for a, _, name in base]
    told_apart_by = {
        (a.provider, a.email): a.email if shorts.count(short) > 1 else short[2] for (a, _, _), short in zip(base, shorts)
    }

    rows = []
    for account, kind, name in base:
        clashes = sum(1 for other in base if other[0].provider == account.provider and other[2] == name)
        shown = f"{name} · {told_apart_by[(account.provider, account.email)]}" if clashes > 1 else name
        plan = account.subscription_type or "unknown"
        tooltip_parts = [account.email, f"Plan: {plan}"]
        if account.org_name and "@" not in account.org_name:
            tooltip_parts.append(f"Org: {account.org_name}")
        rows.append(AccountRow(
            email=account.email,
            provider=account.provider,
            kind=kind,
            name=shown,
            plan=plan,
            label=f"{shown} ({plan})",
            tooltip="\n".join(tooltip_parts),
            domain=None if kind == "personal" else _domain(account.email),
        ))
    return rows


class _IconLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links: list[tuple[int, str]] = []

    def handle_starttag(self, tag, attrs):
        if tag != "link":
            return
        attr = dict(attrs)
        rel = (attr.get("rel") or "").lower()
        href = attr.get("href")
        if not href or "icon" not in rel or "mask-icon" in rel:
            return
        if href.lower().endswith(".svg"):
            return  # NSImage on macOS 12 cannot render SVG
        size = 180 if "apple-touch-icon" in rel else 0
        match = re.match(r"(\d+)x\d+", attr.get("sizes") or "")
        if match:
            size = int(match.group(1))
        self.links.append((size, href))


def logo_candidates_from_html(html: str, base_url: str) -> list[str]:
    """Icon URLs declared by a homepage, largest first, then /favicon.ico."""
    parser = _IconLinks()
    try:
        parser.feed(html)
    except Exception:
        pass
    ordered = [urljoin(base_url, href) for _, href in sorted(parser.links, key=lambda x: -x[0])]
    ordered.append(urljoin(base_url, "/favicon.ico"))
    return list(dict.fromkeys(ordered))


# Letter avatars (personal accounts, companies without a logo): muted system-like colors (RGB 0-1) that keep
# white text readable in light and dark menus.
AVATAR_COLORS = (
    (0.86, 0.33, 0.30), (0.90, 0.55, 0.20), (0.30, 0.62, 0.36), (0.20, 0.55, 0.75),
    (0.40, 0.42, 0.82), (0.62, 0.38, 0.75), (0.80, 0.35, 0.55), (0.45, 0.52, 0.58),
)


def avatar_letter(email: str) -> str:
    """First letter or digit of the address's local part, upper-case; '?' if none."""
    local = email.strip().split("@", 1)[0]
    return next((c.upper() for c in local if c.isalnum()), "?")


def avatar_color(email: str) -> tuple[float, float, float]:
    """Same account, same color, across launches and Macs."""
    digest = hashlib.sha256(email.strip().lower().encode()).digest()
    return AVATAR_COLORS[digest[0] % len(AVATAR_COLORS)]
