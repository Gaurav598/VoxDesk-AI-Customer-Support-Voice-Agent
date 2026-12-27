import base64
import hashlib
import hmac
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from voice_agent.local_server import create_handler
from voice_agent.platform import PlatformService
from voice_agent.postgres_store import PostgresStore
from voice_agent.pstn_bridge import PSTNMediaBridge, PSTNStreamState, pcm16_to_ulaw, pcm16_to_wav, ulaw_to_pcm16
from voice_agent.security import (
    RateLimiter,
    cors_origin_header,
    create_access_token,
    hash_password,
    verify_access_token,
    verify_password,
)
from voice_agent.storage import SQLiteStore
from voice_agent.telephony import PlivoAdapter, build_stream_xml, verify_exotel_signature, verify_plivo_signature
from voice_agent.tts_engine import SilentTTSEngine
from voice_agent.vector_store import ChromaVectorStore, HashEmbeddingProvider, cosine_similarity, format_pgvector_literal


class FakeTranscriber:
    def __init__(self, text: str = "My payment of 500 was deducted and order is missing") -> None:
        self.text = text

    def transcribe_file(self, audio_path, language=None) -> str:
        return self.text

    def transcribe_bytes(self, audio_bytes: bytes, suffix: str = ".wav", language=None) -> str:
        if not audio_bytes:
            raise ValueError("empty audio")
        return self.text


class MissingTranscriber:
    def transcribe_file(self, audio_path, language=None) -> str:
        raise RuntimeError("faster-whisper is not installed")

    def transcribe_bytes(self, audio_bytes: bytes, suffix: str = ".wav", language=None) -> str:
        raise RuntimeError("faster-whisper is not installed")


class FakeHTTPResponse:
    def __init__(self, body: dict) -> None:
        self._data = json.dumps(body).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self) -> bytes:
        return self._data


class ProductionFeaturesTests(unittest.TestCase):
    def test_password_hash_and_jwt_lifecycle(self):
        hashed = hash_password("StrongPass!123")
        self.assertTrue(verify_password("StrongPass!123", hashed))
        self.assertFalse(verify_password("wrong-pass", hashed))

        token = create_access_token(
            user_id="USR-1",
            email="admin@voxdesk.dev",
            organization_id="org-1",
            role="admin",
            secret="unit-secret",
            ttl_seconds=3600,
        )
        claims = verify_access_token(token, secret="unit-secret")
        self.assertIsNotNone(claims)
        self.assertEqual(claims["role"], "admin")
        self.assertIsNone(verify_access_token(token + "x", secret="unit-secret"))
        self.assertIsNone(verify_access_token(token, secret="other-secret"))

        expired = create_access_token(
            user_id="USR-1",
            email="admin@voxdesk.dev",
            organization_id="org-1",
            role="admin",
            secret="unit-secret",
            ttl_seconds=-10,
        )
        self.assertIsNone(verify_access_token(expired, secret="unit-secret"))

    def test_rbac_bootstrap_and_permissions(self):
        with tempfile.TemporaryDirectory() as td:
            svc = PlatformService.local(store=SQLiteStore(Path(td) / "rbac.db"))
            router = create_handler(svc, api_token="svc-secret", tts_engine=SilentTTSEngine(), transcriber=FakeTranscriber())

            # First user bootstraps as admin
            s1, _h, b1 = router.handle_json(
                "POST",
                "/auth/register",
                {"organization_id": "org-1", "email": "boss@org.com", "name": "Boss", "password": "password123"},
            )
            self.assertEqual(s1, 201)
            admin_data = json.loads(b1)
            self.assertEqual(admin_data["user"]["role"], "admin")
            self.assertTrue(admin_data["bootstrap"])
            admin_hdr = {"Authorization": f"Bearer {admin_data['access_token']}"}

            # Anonymous cannot register second user
            s_unauth, _h, _b = router.handle_json(
                "POST",
                "/auth/register",
                {"organization_id": "org-1", "email": "sneak@org.com", "password": "password123"},
            )
            self.assertEqual(s_unauth, 403)

            # Admin registers viewer & agent
            _, _h, b_viewer = router.handle_json(
                "POST",
                "/auth/register",
                {"organization_id": "org-1", "email": "view@org.com", "password": "password123", "role": "viewer"},
                headers=admin_hdr,
            )
            viewer_hdr = {"Authorization": f"Bearer {json.loads(b_viewer)['access_token']}"}
            _, _h, b_agent = router.handle_json(
                "POST",
                "/auth/register",
                {"organization_id": "org-1", "email": "agent@org.com", "password": "password123", "role": "agent"},
                headers=admin_hdr,
            )
            agent_hdr = {"Authorization": f"Bearer {json.loads(b_agent)['access_token']}"}

            # Viewer can read, cannot write
            vs_read, _h, _b = router.handle_json("GET", "/tickets?organization_id=org-1", headers=viewer_hdr)
            self.assertEqual(vs_read, 200)
            vs_write, _h, _b = router.handle_json(
                "POST",
                "/knowledge",
                {"organization_id": "org-1", "text": "nope"},
                headers=viewer_hdr,
            )
            self.assertEqual(vs_write, 403)

            # Agent can write KB but cannot delete KB or list users
            ag_write, _h, ag_body = router.handle_json(
                "POST",
                "/knowledge",
                {"organization_id": "org-1", "text": "Agent policy"},
                headers=agent_hdr,
            )
            self.assertEqual(ag_write, 200)
            doc_id = json.loads(ag_body)["document_id"]
            ag_del, _h, _b = router.handle_json("DELETE", f"/knowledge/{doc_id}", headers=agent_hdr)
            self.assertEqual(ag_del, 403)
            ag_users, _h, _b = router.handle_json("GET", "/auth/users", headers=agent_hdr)
            self.assertEqual(ag_users, 403)

            # Admin can delete KB and manage users
            ad_del, _h, _b = router.handle_json("DELETE", f"/knowledge/{doc_id}", headers=admin_hdr)
            self.assertEqual(ad_del, 200)
            ad_users, _h, ad_ub = router.handle_json("GET", "/auth/users", headers=admin_hdr)
            self.assertEqual(ad_users, 200)
            self.assertEqual(len(json.loads(ad_ub)["users"]), 3)

            # Login works
            login_s, _h, login_b = router.handle_json(
                "POST",
                "/auth/login",
                {"email": "agent@org.com", "password": "password123"},
            )
            self.assertEqual(login_s, 200)
            self.assertIn("access_token", json.loads(login_b))

    def test_cors_allowlist_and_rate_limiter(self):
        origin, vary = cors_origin_header("http://localhost:3001", ["http://localhost:3001"])
        self.assertEqual(origin, "http://localhost:3001")
        self.assertTrue(vary)
        bad_origin, bad_vary = cors_origin_header("https://evil.example", ["http://localhost:3001"])
        self.assertIsNone(bad_origin)
        self.assertTrue(bad_vary)

        with tempfile.TemporaryDirectory() as td:
            svc = PlatformService.local(store=SQLiteStore(Path(td) / "rl.db"))
            limiter = RateLimiter(max_requests=2, window_seconds=60)
            router = create_handler(svc, api_token="tok", rate_limiter=limiter)
            hdr = {"X-Voice-Agent-Token": "tok"}
            self.assertEqual(router.handle_json("GET", "/tickets", headers=hdr, client_ip="9.9.9.9")[0], 200)
            self.assertEqual(router.handle_json("GET", "/tickets", headers=hdr, client_ip="9.9.9.9")[0], 200)
            s3, h3, _b3 = router.handle_json("GET", "/tickets", headers=hdr, client_ip="9.9.9.9")
            self.assertEqual(s3, 429)
            self.assertIn("Retry-After", h3)

    def test_exotel_and_plivo_signature_verification_and_xml(self):
        params = {"CallSid": "EX123", "From": "999"}
        canonical = "CallSid=EX123&From=999"
        valid_hex = hmac.new(b"exo-secret", canonical.encode(), hashlib.sha256).hexdigest()
        self.assertTrue(verify_exotel_signature(payload_or_params=params, signature_header=valid_hex, secret="exo-secret", dry_run=False))
        self.assertFalse(verify_exotel_signature(payload_or_params=params, signature_header="wrong", secret="exo-secret", dry_run=False))

        url = "https://example.com/webhooks/plivo/inbound"
        plivo_params = {"CallUUID": "PL-99", "From": "9876543210", "To": "08012345"}
        nonce = "abc-nonce"
        base = url + nonce + "CallUUIDPL-99From9876543210To08012345"
        sig_v3 = base64.b64encode(hmac.new(b"plivo-tok", base.encode(), hashlib.sha256).digest()).decode()
        self.assertTrue(verify_plivo_signature(url=url, params=plivo_params, signature_header=sig_v3, auth_token="plivo-tok", nonce=nonce, dry_run=False))
        self.assertFalse(verify_plivo_signature(url=url, params=plivo_params, signature_header="bad", auth_token="plivo-tok", nonce=nonce, dry_run=False))

        evt = PlivoAdapter().parse_inbound_call(plivo_params)
        self.assertEqual(evt.call_id, "PL-99")

        exo_xml = build_stream_xml(provider="exotel", stream_url="wss://vox.example/ws/telephony/exotel", call_id="EX1", organization_id="org-1")
        plv_xml = build_stream_xml(provider="plivo", stream_url="wss://vox.example/ws/telephony/plivo", call_id="PL1", organization_id="org-1")
        self.assertIn("<Connect><Stream", exo_xml)
        self.assertIn("bidirectional=\"true\"", plv_xml)

        with tempfile.TemporaryDirectory() as td:
            svc = PlatformService.local(store=SQLiteStore(Path(td) / "wh.db"))
            router = create_handler(svc, api_token="tok")
            with patch.dict(os.environ, {"EXOTEL_WEBHOOK_SECRET": "exo-secret", "EXOTEL_DRY_RUN": "false"}, clear=False):
                bad_s, _h, _b = router.handle_json("GET", "/webhooks/exotel/inbound?CallSid=EX123&From=999")
                self.assertEqual(bad_s, 401)
                xml_params = {"CallSid": "EX123", "From": "999", "format": "xml"}
                xml_sig = hmac.new(
                    b"exo-secret",
                    "CallSid=EX123&From=999&format=xml".encode(),
                    hashlib.sha256,
                ).hexdigest()
                ok_s, ok_h, ok_b = router.handle_json(
                    "GET",
                    "/webhooks/exotel/inbound?CallSid=EX123&From=999&format=xml",
                    headers={"X-Exotel-Signature": xml_sig},
                )
                self.assertEqual(ok_s, 200)
                self.assertIn("application/xml", ok_h["Content-Type"])
                self.assertIn("<Stream", ok_b)

    def test_pstn_media_bridge_streaming_roundtrip(self):
        pcm = b"\x00\x01\x10\x02\x20\x03" * 20
        mulaw = pcm16_to_ulaw(pcm)
        decoded = ulaw_to_pcm16(mulaw)
        self.assertEqual(len(decoded), len(pcm))
        wav = pcm16_to_wav(decoded, sample_rate=8000)
        self.assertTrue(wav.startswith(b"RIFF"))

        with tempfile.TemporaryDirectory() as td:
            svc = PlatformService.local(store=SQLiteStore(Path(td) / "pstn.db"))
            bridge = PSTNMediaBridge(
                service=svc,
                transcriber=FakeTranscriber("payment deducted order missing"),
                tts_engine=SilentTTSEngine(),
                provider="exotel",
            )
            state = PSTNStreamState(provider="exotel")
            self.assertEqual(bridge.handle_event(state, {"event": "connected"})[0]["event"], "connected_ack")
            started = bridge.handle_event(
                state,
                {
                    "event": "start",
                    "start": {
                        "streamSid": "ST-1",
                        "callSid": "CA-1",
                        "customParameters": {"organization_id": "org-1", "caller_phone": "+919999999999"},
                    },
                },
            )
            self.assertEqual(started[0]["call_id"], "CA-1")
            bridge.handle_event(state, {"event": "dtmf", "dtmf": {"digit": "1"}})
            self.assertEqual(state.dtmf_digits, ["1"])

            media_out = bridge.handle_event(
                state,
                {"event": "media", "media": {"payload": base64.b64encode(mulaw).decode()}},
            )
            self.assertEqual(media_out, [])
            flushed = bridge.handle_event(state, {"event": "flush"})
            self.assertEqual(flushed[0]["event"], "turn_result")
            self.assertIsNotNone(flushed[0]["ticket_id"])
            self.assertEqual(flushed[1]["event"], "media")
            stopped = bridge.handle_event(state, {"event": "stop"})
            self.assertEqual(stopped[0]["event"], "stopped")
            self.assertEqual(svc.get_call("CA-1")["status"], "completed")

    def test_vector_embeddings_chroma_client_and_pgvector_sql(self):
        emb = HashEmbeddingProvider(dim=64)
        v1 = emb.embed("payment deducted order missing")
        v2 = emb.embed("paise deducted order invisible")
        v3 = emb.embed("completely unrelated banana recipe")
        self.assertEqual(len(v1), 64)
        self.assertGreater(cosine_similarity(v1, v2), cosine_similarity(v1, v3))
        self.assertTrue(format_pgvector_literal(v1).startswith("["))

        pg = PostgresStore(database_url="postgresql://user:pass@localhost:5432/db", embedding_provider=emb)
        sql, params = pg.build_pgvector_query("org-1", v1, limit=3)
        self.assertIn("knowledge_vectors", sql)
        self.assertIn("<=>", sql)
        self.assertEqual(params[1], "org-1")

        # Mocked Chroma REST upsert + query
        chroma = ChromaVectorStore(base_url="http://chroma:8000")
        responses = [
            FakeHTTPResponse({"id": "col-1"}),
            FakeHTTPResponse({}),
            FakeHTTPResponse({
                "ids": [["DOC-1"]],
                "documents": [["Refunds take 2-3 days"]],
                "metadatas": [[{"title": "Refunds", "category": "refunds"}]],
                "distances": [[0.2]],
            }),
        ]
        with patch("voice_agent.vector_store.urllib.request.urlopen", side_effect=responses):
            chroma.upsert(document_id="DOC-1", organization_id="org-1", text="Refunds take 2-3 days", embedding=v1)
            hits = chroma.query(organization_id="org-1", embedding=v1, limit=1)
        self.assertEqual(hits[0].document_id, "DOC-1")
        self.assertGreater(hits[0].score, 0.7)

        # HTTP hybrid semantic search endpoint
        with tempfile.TemporaryDirectory() as td:
            svc = PlatformService.local(store=SQLiteStore(Path(td) / "vec.db"))
            svc.seed_demo_knowledge("org-1")
            router = create_handler(svc, api_token="tok")
            s, _h, b = router.handle_json(
                "GET",
                "/knowledge/search?organization_id=org-1&q=UPI+refund+timeline&limit=2",
                headers={"X-Voice-Agent-Token": "tok"},
            )
            self.assertEqual(s, 200)
            data = json.loads(b)
            self.assertEqual(data["retrieval_mode"], "hybrid_sqlite")
            self.assertGreater(len(data["hits"]), 0)

    def test_server_side_stt_and_voice_turn(self):
        audio_b64 = base64.b64encode(b"RIFFfake-wav-data").decode()
        with tempfile.TemporaryDirectory() as td:
            svc = PlatformService.local(store=SQLiteStore(Path(td) / "stt.db"))
            router = create_handler(svc, api_token="tok", transcriber=FakeTranscriber())
            hdr = {"X-Voice-Agent-Token": "tok"}
            s1, _h, b1 = router.handle_json("POST", "/stt/transcribe", {"audio_base64": audio_b64, "format": "wav", "language": "en-IN"}, headers=hdr)
            self.assertEqual(s1, 200)
            self.assertIn("payment", json.loads(b1)["text"].lower())

            s2, _h, b2 = router.handle_json(
                "POST",
                "/calls/voice-turn",
                {"organization_id": "org-1", "caller_phone": "+919876543210", "audio_base64": audio_b64, "format": "wav"},
                headers=hdr,
            )
            self.assertEqual(s2, 200)
            turn = json.loads(b2)
            self.assertIsNotNone(turn["ticket_id"])
            self.assertIn("transcript", turn)

            # Graceful 503 when faster-whisper is not installed
            router_missing = create_handler(svc, api_token="tok", transcriber=MissingTranscriber())
            s3, _h, b3 = router_missing.handle_json("POST", "/stt/transcribe", {"audio_base64": audio_b64}, headers=hdr)
            self.assertEqual(s3, 503)
            self.assertEqual(json.loads(b3)["error"], "stt_unavailable")


if __name__ == "__main__":
    unittest.main()
