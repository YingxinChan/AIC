import pytest

DEFAULT = {"interests": [], "environment_preference": "balanced"}
PROFILE = {"interests": ["architecture"], "environment_preference": "outdoor"}
PROFILE_URL = "/api/preferences"


@pytest.fixture
def trip_url(auth_client, monkeypatch):
    monkeypatch.setattr("services.geocoding_service.geocode", lambda destination: None)
    response = auth_client.post("/api/trips/", json={
        "name": "Weekend", "start_date": "2027-01-02", "end_date": "2027-01-04",
    })
    return f"/api/trips/{response.json()['id']}/preferences"


def test_preference_lifecycle(auth_client, trip_url):
    def snapshot(override, effective):
        return {"trip_preferences": override, "effective_preferences": effective}

    assert auth_client.get(PROFILE_URL).json() == DEFAULT
    assert auth_client.get(trip_url).json() == snapshot(None, DEFAULT)
    duplicate = {**PROFILE, "interests": ["architecture", "architecture"]}
    assert auth_client.put(PROFILE_URL, json=duplicate).json() == PROFILE
    assert auth_client.get(trip_url).json() == snapshot(None, PROFILE)
    assert auth_client.put(trip_url, json=DEFAULT).json() == snapshot(DEFAULT, DEFAULT)
    assert auth_client.get(trip_url).json() == snapshot(DEFAULT, DEFAULT)
    assert auth_client.get(PROFILE_URL).json() == PROFILE
    assert auth_client.delete(trip_url).json() == snapshot(None, PROFILE)
    assert auth_client.get(trip_url).json() == snapshot(None, PROFILE)
    assert auth_client.put(trip_url + "?save_to_profile=true", json=DEFAULT).json() == snapshot(DEFAULT, DEFAULT)
    assert auth_client.get(PROFILE_URL).json() == DEFAULT


@pytest.mark.parametrize("body", [
    {"interests": ["unknown"]}, {"environment_preference": "either"}, {"user_id": 1},
])
def test_invalid_preferences(auth_client, trip_url, body):
    for url in (PROFILE_URL, trip_url):
        assert auth_client.put(url, json=body).status_code == 422


def test_access_control(client, auth_client, other_auth_client, trip_url):
    auth_client.put(PROFILE_URL, json=PROFILE)
    assert other_auth_client.get(PROFILE_URL).json() == DEFAULT
    for method, kwargs in [("get", {}), ("put", {"json": DEFAULT}), ("delete", {})]:
        assert client.request(method, trip_url, **kwargs).status_code == 401
        assert other_auth_client.request(method, trip_url + "?save_to_profile=true", **kwargs).status_code == 404
    assert auth_client.get(PROFILE_URL).json() == PROFILE
    assert client.get(PROFILE_URL).status_code == 401
    assert client.put(PROFILE_URL, json=PROFILE).status_code == 401
