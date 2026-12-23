# SPDX-License-Identifier: Apache-2.0
# Copyright © 2026 Norvitex OÜ (AltaStor.com)

from __future__ import annotations

import shutil
import subprocess
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from python.srv.core.mongo_db_wrapper import AGENT_TOKENS, AGENTS
from python.srv.services import agents as agent_service
from python.srv.services import rbac
from python.tests.srv.rbac.rbac_case import RbacApiCase

MACHINE = {
    "machine_id": "6f1c1a2e-0b7d-4a0e-9d55-5c3b2b0f0a11",
    "hostname": "FS01",
    "domain": "corp.example",
    "os_name": "Windows Server 2022 Standard",
    "os_version": "10.0.20348",
    "os_kind": "server",
    "agent_version": "0.1.0",
    "volumes": [
        {"mount_point": "C:\\", "label": "System", "file_system": "NTFS", "size_bytes": 128 << 30, "free_bytes": 40 << 30},
        {"mount_point": "D:\\", "label": "Data", "file_system": "NTFS", "size_bytes": 1 << 40, "free_bytes": 1 << 39},
    ],
}


class AgentApiTests(RbacApiCase):
    def setUp(self) -> None:
        super().setUp()
        AGENTS.clear()
        AGENT_TOKENS.clear()
        self.addCleanup(AGENTS.clear)
        self.addCleanup(AGENT_TOKENS.clear)

    def new_token(self, role: str = rbac.ADMINISTRATOR, **body) -> dict:
        response = self.client.post("/api/v1/agents/registration-tokens", json=body, headers=self.headers(role))
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def sign_up(self, token: str, **changes) -> dict:
        response = self.client.post("/agent/v1/register", json={**MACHINE, "token": token, **changes})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def report(self, agent: dict, key: str | None = None, **changes):
        return self.client.post(
            "/agent/v1/heartbeat",
            json={**{k: v for k, v in MACHINE.items() if k != "machine_id"}, **changes},
            headers={"X-ABR-Agent-Id": agent["agent_id"], "Authorization": f"Bearer {key or agent['agent_key']}"},
        )

    def test_a_token_comes_with_the_install_command_and_is_listed_without_its_value(self) -> None:
        created = self.new_token()
        self.assertTrue(created["token"].startswith("abrt_"))
        self.assertIn(f'TOKEN="{created["token"]}"', created["install_command"])
        self.assertIn(f'SERVER="{created["server_url"]}"', created["install_command"])
        self.assertTrue(created["install_command"].startswith("msiexec /i abr-agent.msi /qn"))
        self.assertEqual(created["created_by"], "admin")

        listed = self.client.get("/api/v1/agents/registration-tokens", headers=self.headers(rbac.AUDITOR)).json()
        [item] = listed["items"]
        self.assertEqual(item["id"], created["id"])
        self.assertNotIn("token", item)
        self.assertNotIn(created["token"], str(AGENT_TOKENS))

    def test_an_agent_signs_up_and_shows_online_with_its_volumes(self) -> None:
        agent = self.sign_up(self.new_token()["token"])
        self.assertEqual(agent["poll_seconds"], agent_service.POLL_SECONDS)

        [listed] = self.client.get("/api/v1/agents", headers=self.headers(rbac.AUDITOR)).json()["items"]
        self.assertEqual(listed["id"], agent["agent_id"])
        self.assertEqual((listed["hostname"], listed["os_kind"], listed["status"]), ("FS01", "server", "online"))
        self.assertEqual([volume["mount_point"] for volume in listed["volumes"]], ["C:\\", "D:\\"])
        self.assertNotIn("key_digest", listed)

        tokens = self.client.get("/api/v1/agents/registration-tokens", headers=self.headers(rbac.AUDITOR)).json()
        self.assertEqual(tokens["items"][0]["registrations"], 1)

    def test_a_report_updates_the_machine_and_answers_when_to_report_again(self) -> None:
        agent = self.sign_up(self.new_token()["token"])
        response = self.report(agent, hostname="FS01-NEW", volumes=[])
        self.assertEqual(response.status_code, 200, response.text)
        answer = response.json()
        self.assertEqual((answer["poll_seconds"], answer["orders"]), (agent_service.POLL_SECONDS, []))
        record = self.client.get(f"/api/v1/agents/{agent['agent_id']}", headers=self.headers(rbac.AUDITOR)).json()
        self.assertEqual((record["hostname"], record["volumes"]), ("FS01-NEW", []))

    def test_an_agent_not_heard_from_shows_offline(self) -> None:
        agent = self.sign_up(self.new_token()["token"])
        stale = datetime.now(timezone.utc) - timedelta(seconds=agent_service.OFFLINE_AFTER_SECONDS + 1)
        AGENTS[agent["agent_id"]]["last_seen_at"] = stale.isoformat()
        self.assertEqual(agent_service.get_agent(agent["agent_id"])["status"], "offline")

    def test_unknown_or_expired_tokens_sign_nothing_up(self) -> None:
        response = self.client.post("/agent/v1/register", json={**MACHINE, "token": "abrt_nope"})
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()["error"]["code"], "registration_refused")

        created = self.new_token()
        for record in AGENT_TOKENS.values():
            record["expires_at"] = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
        response = self.client.post("/agent/v1/register", json={**MACHINE, "token": created["token"]})
        self.assertEqual(response.status_code, 401)
        self.assertEqual(AGENTS, {})
        self.assertEqual(AGENT_TOKENS, {})

    def test_a_revoked_token_signs_nothing_up(self) -> None:
        created = self.new_token()
        response = self.client.delete(
            f"/api/v1/agents/registration-tokens/{created['id']}", headers=self.headers(rbac.ADMINISTRATOR)
        )
        self.assertEqual(response.status_code, 200, response.text)
        response = self.client.post("/agent/v1/register", json={**MACHINE, "token": created["token"]})
        self.assertEqual(response.status_code, 401)

    def test_one_token_signs_up_many_machines(self) -> None:
        token = self.new_token()["token"]
        first = self.sign_up(token)
        second = self.sign_up(token, machine_id="a-second-machine", hostname="WS17", os_kind="client")
        self.assertNotEqual(first["agent_id"], second["agent_id"])
        self.assertEqual(len(AGENTS), 2)

    def test_signing_up_again_keeps_the_agent_and_replaces_its_key(self) -> None:
        token = self.new_token()["token"]
        first = self.sign_up(token)
        again = self.sign_up(token)
        self.assertEqual(first["agent_id"], again["agent_id"])
        self.assertEqual(self.report(first).status_code, 401)
        self.assertEqual(self.report(again).status_code, 200)

    def test_a_wrong_key_or_a_removed_agent_is_refused(self) -> None:
        agent = self.sign_up(self.new_token()["token"])
        response = self.report(agent, key="abra_wrong")
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()["error"]["code"], "agent_unauthorized")

        response = self.client.delete(f"/api/v1/agents/{agent['agent_id']}", headers=self.headers(rbac.ADMINISTRATOR))
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.report(agent).status_code, 401)

    def test_the_agent_may_send_its_credentials_in_the_body(self) -> None:
        agent = self.sign_up(self.new_token()["token"])
        body = {"hostname": "FS01", "agent_id": agent["agent_id"], "agent_key": agent["agent_key"]}
        self.assertEqual(self.client.post("/agent/v1/heartbeat", json=body).status_code, 200)
        body["agent_key"] = "abra_wrong"
        self.assertEqual(self.client.post("/agent/v1/heartbeat", json=body).status_code, 401)

    def test_a_heartbeat_without_credentials_is_refused(self) -> None:
        self.sign_up(self.new_token()["token"])
        self.assertEqual(self.client.post("/agent/v1/heartbeat", json={"hostname": "x"}).status_code, 401)

    def test_a_malformed_report_is_refused(self) -> None:
        token = self.new_token()["token"]
        for changes in (
            {"hostname": ""},
            {"hostname": "bad\nname"},
            {"machine_id": "has spaces"},
            {"os_kind": "toaster"},
            {"volumes": [{"mount_point": "C:\\", "size_bytes": -1}]},
            {"volumes": "C:"},
        ):
            with self.subTest(changes=changes):
                response = self.client.post("/agent/v1/register", json={**MACHINE, "token": token, **changes})
                self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(AGENTS, {})

    def test_token_lifetime_is_bounded(self) -> None:
        for days in (0, agent_service.TOKEN_DAYS_MAX + 1):
            with self.subTest(days=days):
                response = self.client.post(
                    "/api/v1/agents/registration-tokens", json={"valid_days": days}, headers=self.headers(rbac.ADMINISTRATOR)
                )
                self.assertEqual(response.status_code, 422, response.text)
        created = self.new_token(valid_days=1)
        expires = datetime.fromisoformat(created["expires_at"])
        self.assertLess(expires - datetime.now(timezone.utc), timedelta(days=1, minutes=1))

    def test_only_roles_that_add_inventories_make_tokens(self) -> None:
        response = self.client.post(
            "/api/v1/agents/registration-tokens", json={}, headers=self.headers(rbac.BACKUP_OPERATOR)
        )
        self.assertEqual(response.status_code, 403)
        self.new_token(rbac.BACKUP_ADMINISTRATOR)

    def test_the_installer_is_downloaded_when_the_server_has_one(self) -> None:
        with patch.object(agent_service, "installer_path", return_value=None):
            response = self.client.get("/api/v1/agents/installer", headers=self.headers(rbac.AUDITOR))
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["error"]["code"], "agent_installer_missing")

        with tempfile.TemporaryDirectory() as folder:
            msi = Path(folder) / "abr-agent.msi"
            msi.write_bytes(b"MSI-BYTES")
            with patch.dict("os.environ", {agent_service.INSTALLER_ENV: str(msi)}):
                response = self.client.get("/api/v1/agents/installer", headers=self.headers(rbac.AUDITOR))
                created = self.new_token()
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.content, b"MSI-BYTES")
        self.assertIn("abr-agent.msi", response.headers["content-disposition"])
        self.assertTrue(created["installer_available"])


    def test_the_installer_comes_with_the_settings_written_in(self) -> None:
        if not shutil.which("msibuild") or not shutil.which("msiinfo"):
            self.skipTest("msitools is not installed")
        with tempfile.TemporaryDirectory() as folder:
            msi = Path(folder) / "abr-agent.msi"
            subprocess.run(["msibuild", str(msi), "-q", "CREATE TABLE `Property` (`Property` CHAR(72) NOT NULL, "
                            "`Value` LONGCHAR NOT NULL LOCALIZABLE PRIMARY KEY `Property`)"], check=True)
            with patch.dict("os.environ", {agent_service.INSTALLER_ENV: str(msi)}):
                created = self.new_token()
                response = self.client.post(
                    "/api/v1/agents/installer", json={"token": created["token"]}, headers=self.headers(rbac.ADMINISTRATOR)
                )
                refused = self.client.post(
                    "/api/v1/agents/installer", json={"token": "abrt_nope"}, headers=self.headers(rbac.ADMINISTRATOR)
                )
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(refused.status_code, 401)
            configured = Path(folder) / "configured.msi"
            configured.write_bytes(response.content)
            table = subprocess.run(["msiinfo", "export", str(configured), "Property"], capture_output=True, text=True).stdout
        self.assertIn(f"TOKEN\t{created['token']}", table)
        self.assertIn(f"SERVER\t{created['server_url']}", table)

    def test_only_roles_that_add_inventories_get_a_configured_installer(self) -> None:
        response = self.client.post(
            "/api/v1/agents/installer", json={"token": "x"}, headers=self.headers(rbac.BACKUP_OPERATOR)
        )
        self.assertEqual(response.status_code, 403)
