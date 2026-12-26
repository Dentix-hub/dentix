"""Public documents served by the API host, without Vercel rewrites."""

import pytest
from fastapi.testclient import TestClient

from backend import main


@pytest.mark.parametrize("lang", ["ar", "en"])
def test_marketing_documents(tmp_path, monkeypatch, lang):
    monkeypatch.setattr(main, "static_dir", tmp_path)
    client = TestClient(main.app, follow_redirects=False)
    for slug in (
        "plans",
        "contact",
        "terms",
        "privacy",
        "about",
        "faq",
        "dental-clinic-management-software",
        "dental-patient-records",
        "appointments-finance",
        "dental-odontogram-guide",
        "how-to-choose-dental-clinic-software",
        "paper-vs-cloud-dental-software",
    ):
        route = f"/{lang}/{slug}"
        page = tmp_path / lang / slug / "index.html"
        page.parent.mkdir(parents=True)
        page.write_text(slug)
        response = client.get(route)
        assert response.status_code == 200, route
        assert response.text == slug
        assert response.headers["content-type"].startswith("text/html")
        for suffix in ("/", "/index.html"):
            redirect = client.get(f"{route}{suffix}?utm_source=demo")
            assert redirect.status_code == 308
            assert redirect.headers["location"] == f"{route}?utm_source=demo"

    assert client.get(f"/{lang}/pricing?ref=ad").headers["location"] == f"/{lang}?ref=ad#pricing"
    assert client.get(f"/{lang}/unknown").status_code == 404
    assert client.get(f"/{lang}/about/other").status_code == 404
