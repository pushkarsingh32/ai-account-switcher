from claude_switcher.account_display import account_rows, logo_candidates_from_html
from claude_switcher.config import AccountInfo


def acct(email, sub, org="", provider="claude"):
    return AccountInfo(email, sub, org, False, "u", provider=provider)


def test_team_account_shows_org_name_and_company_domain():
    (row,) = account_rows([acct("jane@acme.io", "team", "Acme-Labs")])
    assert row.kind == "company"
    assert row.label == "Acme Labs (team)"
    assert row.domain == "acme.io"
    assert "jane@acme.io" in row.tooltip


def test_public_mail_domain_is_personal_even_on_team_plan():
    (row,) = account_rows([acct("jane@gmail.com", "team", "Jane Doe")])
    assert row.kind == "personal"
    assert row.domain is None


def test_personal_plan_on_custom_domain_is_personal():
    (row,) = account_rows([acct("me@janedoe.dev", "pro", "Jane Doe")])
    assert row.kind == "personal"
    assert row.label == "Personal (pro)"


def test_same_label_is_disambiguated_with_email_local_part():
    rows = account_rows([
        acct("a@gmail.com", "pro"), acct("b@outlook.com", "max"),
        acct("x@acme.io", "team", "Acme"), acct("y@acme.io", "team", "Acme"),
        acct("solo@other.com", "team", "Other"),
    ])
    labels = {r.email: r.label for r in rows}
    assert labels["a@gmail.com"] == "Personal · a (pro)"
    assert labels["b@outlook.com"] == "Personal · b (max)"
    assert labels["x@acme.io"] == "Acme · x (team)"
    assert labels["y@acme.io"] == "Acme · y (team)"
    assert labels["solo@other.com"] == "Other (team)"


def test_missing_org_name_falls_back_to_domain():
    (row,) = account_rows([acct("j@bigcorp.com", "enterprise", "")])
    assert row.label == "Bigcorp (enterprise)"


def test_org_name_that_is_an_email_is_not_shown():
    (row,) = account_rows([acct("j@bigcorp.com", "team", "j@bigcorp.com's Organization")])
    assert "@" not in row.label


def test_logo_candidates_prefer_largest_declared_icon():
    html = '''<head>
      <link rel="icon" href="/favicon-16.png" sizes="16x16">
      <link rel="apple-touch-icon" href="https://cdn.acme.io/touch.png">
      <link rel="shortcut icon" href="img/fav.ico">
    </head>'''
    urls = logo_candidates_from_html(html, "https://acme.io/")
    assert urls[0] == "https://cdn.acme.io/touch.png"
    assert "https://acme.io/favicon-16.png" in urls
    assert "https://acme.io/img/fav.ico" in urls
    assert urls[-1] == "https://acme.io/favicon.ico"


def test_avatar_letter_and_stable_color():
    from claude_switcher.account_display import AVATAR_COLORS, avatar_color, avatar_letter
    assert avatar_letter("pushkar@gmail.com") == "P"
    assert avatar_letter("_9lives@outlook.com") == "9"
    assert avatar_letter("@weird") == "?"
    assert avatar_color("a@b.com") == avatar_color("A@B.com ")  # same account, same color
    assert avatar_color("a@b.com") in AVATAR_COLORS
    assert len({avatar_color(f"user{i}@x.com") for i in range(40)}) > 3  # colors vary
