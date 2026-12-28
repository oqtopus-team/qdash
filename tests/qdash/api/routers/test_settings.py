"""Tests for settings API."""

from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.identity.user import UserDocument


def test_get_settings_has_no_slack_settings(test_client, init_db) -> None:
    """GET /settings carries no Slack setting: Slack belongs to the qdash-slack plugin."""
    UserDocument(
        username="settings-user",
        hashed_password="hashed",
        access_token="settings-token",
        system_info=SystemInfoModel(),
    ).insert()

    response = test_client.get("/settings", headers={"Authorization": "Bearer settings-token"})

    assert response.status_code == 200
    data = response.json()
    assert not [key for key in data if key.startswith("slack_")]
