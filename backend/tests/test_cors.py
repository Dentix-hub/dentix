"""
Test: CORS Configuration
Verifies that CORS headers are set correctly for cross-origin requests.
"""


def test_cors_options_request(client):
    """Test that OPTIONS preflight request returns correct CORS headers."""
    headers = {
        "Origin": "http://localhost:5173",
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "content-type",
    }
    response = client.options("/api/v1/auth/token", headers=headers)
    assert response.status_code == 200
    assert "access-control-allow-origin" in response.headers


def test_cors_allows_localhost_origin(client):
    """Test that localhost origins are allowed."""
    headers = {
        "Origin": "http://localhost:5173",
    }
    response = client.get("/api/v1/health", headers=headers)
    assert response.status_code == 200


def test_cors_headers_present_on_csrf_403_rejection(client):
    """Cross-origin 403 CSRF rejections must include CORS headers so browsers do not report Network Error."""
    headers = {
        "Origin": "http://localhost:5173",
    }
    response = client.post(
        "/api/v1/patients",
        json={"name": "Test"},
        headers=headers,
        cookies={"access_token": "dummy-cookie-token"},
    )
    assert response.status_code == 403
    assert response.headers.get("access-control-allow-origin") == "http://localhost:5173"
    assert response.headers.get("access-control-allow-credentials") == "true"
