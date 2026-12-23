# SPDX-License-Identifier: Apache-2.0
# Copyright © 2026 Norvitex OÜ (AltaStor.com)

from __future__ import annotations

import ssl
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

from python.srv.core import tls_bootstrap, tls_renewal
from python.srv.core.mongo_db_wrapper import AGENT_TOKENS, AGENTS, SYSTEM_STATE
from python.srv.services import agent_trust, rbac, tls_certificate_service
from python.tests.srv.agents.test_agents_api import MACHINE
from python.tests.srv.rbac.rbac_case import RbacApiCase

NONCE = "5a" * 32


def verify(server_key: str, nonce: str, fingerprint: str, signature: str) -> None:
    """What the agent does (abr-disk-tools, agent/src/server_proof.cpp)."""
    point, rs = bytes.fromhex(server_key), bytes.fromhex(signature)
    key = ec.EllipticCurvePublicNumbers(
        int.from_bytes(point[:32], "big"), int.from_bytes(point[32:], "big"), ec.SECP256R1()
    ).public_key()
    key.verify(
        encode_dss_signature(int.from_bytes(rs[:32], "big"), int.from_bytes(rs[32:], "big")),
        f"SYS-PROTECT agent server proof v1\n{nonce}\n{fingerprint}\n".encode(),
        ec.ECDSA(hashes.SHA256()),
    )


class AgentTrustTests(RbacApiCase):
    def setUp(self) -> None:
        super().setUp()
        for mapping in (AGENTS, AGENT_TOKENS):
            mapping.clear()
            self.addCleanup(mapping.clear)
        SYSTEM_STATE.pop(agent_trust.STATE_ID, None)
        agent_trust.reset()
        self.addCleanup(agent_trust.reset)
        self.addCleanup(SYSTEM_STATE.pop, agent_trust.STATE_ID, None)

        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.cert, self.key = Path(folder.name) / "server.crt", Path(folder.name) / "server.key"
        self.addresses("10.0.0.5")
        tls_bootstrap.ensure_self_signed_cert(self.cert, self.key)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(self.cert, self.key)
        self.context = context
        tls_certificate_service.register_live_tls(self.cert, self.key, context)
        self.addCleanup(tls_certificate_service.clear_live_tls)

    def addresses(self, *found: str) -> None:
        patcher = patch.object(tls_bootstrap, "_detect_local_ips", return_value=list(found))
        patcher.start()
        self.addCleanup(patcher.stop)

    def sign_up(self) -> dict:
        token = self.client.post(
            "/api/v1/agents/registration-tokens", json={}, headers=self.headers(rbac.ADMINISTRATOR)
        ).json()["token"]
        response = self.client.post("https://backup.example:8443/agent/v1/register", json={**MACHINE, "token": token})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def report(self, agent: dict, **more) -> dict:
        body = {**MACHINE, "agent_id": agent["agent_id"], "agent_key": agent["agent_key"], **more}
        response = self.client.post("https://backup.example:8443/agent/v1/heartbeat", json=body)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def prove(self, nonce: str = NONCE) -> dict:
        response = self.client.post("/agent/v1/server-proof", json={"nonce": nonce})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def shown(self, agent: dict) -> dict:
        return self.client.get(f"/api/v1/agents/{agent['agent_id']}", headers=self.headers(rbac.AUDITOR)).json()

    def served(self) -> str:
        return tls_certificate_service.served_fingerprint().replace(":", "")

    def renew(self) -> bool:
        return tls_renewal.check_and_renew(self.cert, self.key, self.context)

    def test_the_server_proves_a_new_certificate_with_the_key_it_gave_before(self) -> None:
        agent = self.sign_up()
        before = self.served()
        # A replacement with a fresh HTTPS key, as after Settings > Security.
        self.cert.unlink()
        self.key.unlink()
        tls_bootstrap.ensure_self_signed_cert(self.cert, self.key)
        self.assertNotEqual(self.served(), before)
        proof = self.prove()
        self.assertEqual(proof["certificate_sha256"], self.served())
        verify(agent["server_key"], NONCE, self.served(), proof["signature"])

    def test_a_proof_holds_for_one_nonce_and_one_certificate(self) -> None:
        key, proof = self.sign_up()["server_key"], self.prove()
        for nonce, fingerprint in (("5b" * 32, self.served()), (NONCE, "AB" * 32)):
            with self.assertRaises(InvalidSignature):
                verify(key, nonce, fingerprint, proof["signature"])

    def test_a_nonce_is_32_bytes(self) -> None:
        for nonce in ("", "zz" * 32, "5a" * 31, "5a" * 33, NONCE + "\n"):
            response = self.client.post("/agent/v1/server-proof", json={"nonce": nonce})
            self.assertEqual(response.status_code, 422, nonce)

    def test_the_key_outlives_a_restart_and_is_stored_encrypted(self) -> None:
        key = self.sign_up()["server_key"]
        self.assertTrue(SYSTEM_STATE[agent_trust.STATE_ID]["private_key"].startswith("abr-enc:"))
        agent_trust.reset()
        self.assertEqual(agent_trust.public_key(), key)

    def test_the_answers_name_the_servers_addresses_with_the_port_in_use(self) -> None:
        with patch("socket.gethostname", return_value="backup"), patch("socket.getfqdn", return_value="backup.corp.example"):
            urls = self.report(self.sign_up())["server_urls"]
        self.assertEqual(
            urls, ["https://backup:8443", "https://backup.corp.example:8443", "https://10.0.0.5:8443"]
        )

    def test_no_addresses_without_https(self) -> None:
        self.assertEqual(agent_trust.introduction(secure=False, port=80)["server_urls"], [])

    def test_an_agent_follows_once_it_reports_the_key(self) -> None:
        agent = self.sign_up()
        self.assertFalse(self.shown(agent)["follows_certificate"])
        self.report(agent)
        self.assertFalse(self.shown(agent)["follows_certificate"])
        self.report(agent, server_key="AB" * 64)
        self.assertFalse(self.shown(agent)["follows_certificate"])
        self.report(agent, server_key=agent["server_key"])
        self.assertTrue(self.shown(agent)["follows_certificate"])

    def test_the_certificate_names_the_agents_that_would_be_lost(self) -> None:
        def warnings() -> list[dict]:
            answer = self.client.get("/api/v1/system/tls-certificate", headers=self.headers(rbac.ADMINISTRATOR)).json()
            return [w for w in answer["warnings"] if w["code"] == "agents_know_only_this_certificate"]

        self.assertEqual(warnings(), [])
        agent = self.sign_up()
        [warning] = warnings()
        self.assertEqual(warning["agents"], ["FS01"])
        self.report(agent, server_key=agent["server_key"])
        self.assertEqual(warnings(), [])

    def test_a_new_address_renews_only_when_every_agent_follows(self) -> None:
        agent = self.sign_up()
        before = self.served()
        self.addresses("10.0.0.6")
        self.assertFalse(self.renew())
        self.assertEqual(self.served(), before)
        self.report(agent, server_key=agent["server_key"])
        self.assertTrue(self.renew())
        self.assertNotEqual(self.served(), before)

    def test_removing_the_last_older_agent_ends_the_wait(self) -> None:
        agent = self.sign_up()
        self.assertEqual(tls_bootstrap.read_agent_hold(self.cert), 1)
        self.client.delete(f"/api/v1/agents/{agent['agent_id']}", headers=self.headers(rbac.ADMINISTRATOR))
        self.assertEqual(tls_bootstrap.read_agent_hold(self.cert), 0)

    def test_the_wait_ends_before_the_certificate_expires(self) -> None:
        self.sign_up()
        expires = x509.load_pem_x509_certificate(self.cert.read_bytes()).not_valid_after_utc
        for days_left, renewed in ((20, False), (5, True)):
            with patch.object(tls_bootstrap, "datetime", wraps=datetime) as clock:
                clock.now.side_effect = lambda tz=None, d=days_left: (expires - timedelta(days=d)).astimezone(
                    tz or timezone.utc
                )
                self.assertEqual(tls_bootstrap.ensure_self_signed_cert(self.cert, self.key), renewed)

    def test_before_the_catalog_is_open_a_renewal_waits_for_it(self) -> None:
        self.addresses("10.0.0.6")
        self.assertIsNone(tls_bootstrap.read_agent_hold(self.cert))
        self.assertFalse(tls_bootstrap.ensure_self_signed_cert(self.cert, self.key, agents_unknown=True))
        tls_bootstrap.write_agent_hold(self.cert, 0)
        self.assertTrue(tls_bootstrap.ensure_self_signed_cert(self.cert, self.key, agents_unknown=True))
