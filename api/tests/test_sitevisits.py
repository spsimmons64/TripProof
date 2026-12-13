###################################################################################################
# Website Visitors: the public site's visits counted by where they came from, campaign and page.
###################################################################################################
import json

from app.routers.sitevisits import source_of


def test_where_a_visit_came_from():
    assert source_of("", "https://l.facebook.com/l.php?u=x") == ("facebook", "l.facebook.com")
    assert source_of("", "https://www.linkedin.com/feed/") == ("linkedin", "linkedin.com")
    assert source_of("", "https://lnkd.in/abc") == ("linkedin", "lnkd.in")
    assert source_of("", "https://www.google.com/") == ("search", "google.com")
    assert source_of("", "https://mail.google.com/mail/u/0/") == ("email", "mail.google.com")
    assert source_of("", "https://someblog.example/post") == ("other", "someblog.example")
    assert source_of("", "") == ("direct", None)
    # The link's own tag wins over the site it came through.
    assert source_of("email", "https://www.google.com/")[0] == "email"
    assert source_of("Facebook", "")[0] == "facebook"
    assert source_of("somethingelse", "")[0] == "other"
    # Moving between our own pages is not a referral.
    assert source_of("", "https://tripproofonline.com/pricing/") == ("direct", None)


def test_visits_are_counted_and_reported(client, db):
    from app.cli import create_admin
    create_admin("visits-admin@tripproof.test", "Visits Admin", "admin password 123", "superadmin")
    tok = client.post("/api/auth/login", json={"email": "visits-admin@tripproof.test", "password": "admin password 123"}).json()["token"]
    h = {"Authorization": f"Bearer {tok}"}
    before = client.get("/api/admin/site-visitors?period=today", headers=h).json()

    def visit(**b):
        r = client.post("/api/site/visit", content=json.dumps(b), headers={"Content-Type": "text/plain", "User-Agent": "Mozilla/5.0"})
        assert r.status_code == 204

    visit(v="A1", p="/", r="https://m.facebook.com/")
    visit(v="A1", p="/pricing/", r="https://m.facebook.com/")
    visit(v="A1", k="signup", p="/pricing/", r="https://m.facebook.com/")
    visit(v="B2", p="/", s="email", c="december-pricing")
    visit(v="C3", p="/")
    # A crawler is not a visitor.
    client.post("/api/site/visit", content=json.dumps({"v": "BOT", "p": "/"}), headers={"User-Agent": "facebookexternalhit/1.1"})
    # Nonsense is ignored, never an error.
    assert client.post("/api/site/visit", content=b"not json").status_code == 204

    got = client.get("/api/admin/site-visitors?period=today", headers=h).json()
    assert got["visits"] - before["visits"] == 4 and got["visitors"] - before["visitors"] == 3
    assert got["signups"] - before["signups"] == 1
    fb = next(s for s in got["sources"] if s["source"] == "facebook")
    assert fb["label"] == "Facebook" and fb["visits"] >= 2 and fb["signups"] >= 1
    assert any(c["campaign"] == "DECEMBER-PRICING" and c["label"] == "Email" for c in got["campaigns"])
    assert any(p["page"] == "Pricing" for p in got["pages"])
    # The admin's, not a company's.
    assert client.get("/api/admin/site-visitors").status_code in (401, 403)
