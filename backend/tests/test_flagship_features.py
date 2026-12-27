import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from voice_agent.knowledge import InMemoryKnowledgeBase, KnowledgeDocument
from voice_agent.llm import RuleBasedFallbackLLM, detect_sentiment, extract_entities
from voice_agent.local_server import create_handler
from voice_agent.platform import PlatformService
from voice_agent.storage import SQLiteStore
from voice_agent.tts_engine import SilentTTSEngine


class FlagshipFeaturesTests(unittest.TestCase):
    def test_unicode_and_synonym_knowledge_search(self):
        kb = InMemoryKnowledgeBase()
        kb.add_document(
            KnowledgeDocument(
                id="doc-hi",
                organization_id="org-1",
                title="भुगतान समाधान",
                category="payments",
                text="यदि भुगतान कट गया है और ऑर्डर नहीं दिख रहा है तो टिकट बनाएं।",
            )
        )
        kb.add_document(
            KnowledgeDocument(
                id="doc-te",
                organization_id="org-1",
                title="Telugu Order Help",
                category="orders",
                text="ఆర్డర్ డెలివరీ ఆలస్యం అయితే సపోర్ట్ టికెట్ క్రియేట్ చేయాలి.",
            )
        )
        kb.add_document(
            KnowledgeDocument(
                id="doc-en",
                organization_id="org-1",
                title="UPI Payment Policy",
                category="refunds",
                text="If money is deducted via UPI, reconciliation completes within 3-5 business days.",
            )
        )

        hi_hits = kb.search("org-1", "मेरा भुगतान ऑर्डर")
        te_hits = kb.search("org-1", "నా ఆర్డర్ డెలివరీ")
        syn_hits = kb.search("org-1", "paise deducted")

        self.assertEqual(hi_hits[0].document_id, "doc-hi")
        self.assertEqual(te_hits[0].document_id, "doc-te")
        self.assertEqual(syn_hits[0].document_id, "doc-en")

    def test_entities_and_sentiment_extraction(self):
        entities = extract_entities("Paid ₹500 for ORD-45821 ref UTR99881122 email user@example.com phone 9876543210")
        self.assertEqual(entities["amount_inr"], "500")
        self.assertEqual(entities["order_id"], "ORD-45821")
        self.assertEqual(entities["payment_ref"], "UTR99881122")
        self.assertEqual(entities["email"], "user@example.com")
        self.assertEqual(entities["phone"], "9876543210")

        self.assertEqual(detect_sentiment("This is urgent, possible scam!"), "urgent")
        self.assertEqual(detect_sentiment("Worst app, I am frustrated"), "frustrated")
        self.assertEqual(detect_sentiment("Thank you, solved!"), "positive")
        self.assertEqual(detect_sentiment("Checking my order status"), "neutral")

    def test_multiturn_session_enriches_ticket_and_generates_summary(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            service = PlatformService.local(store=SQLiteStore(Path(temp_dir) / "v.db"))
            service.seed_demo_knowledge("org-1")

            turn1 = service.handle_support_turn(
                organization_id="org-1",
                caller_phone="+919876543210",
                text="My payment of ₹500 was deducted via UPI but order is missing",
                language="en-IN",
            )
            self.assertIsNotNone(turn1["ticket_id"])
            self.assertTrue(turn1["whatsapp_logged"])
            self.assertGreater(len(turn1["citations"]), 0)

            turn2 = service.handle_support_turn(
                organization_id="org-1",
                caller_phone="+919876543210",
                text="My order ID is ORD-45821 and ref is UTR12345678",
                language="en-IN",
                call_id=turn1["call_id"],
            )
            self.assertEqual(turn2["call_id"], turn1["call_id"])
            self.assertEqual(turn2["ticket_id"], turn1["ticket_id"])
            self.assertTrue(turn2["ticket_updated"])
            self.assertEqual(turn2["turn_count"], 4)
            self.assertEqual(len(service.list_tickets("org-1")), 1)
            self.assertIn("ORD-45821", service.list_tickets("org-1")[0]["description"])

            ended = service.end_call(turn1["call_id"])
            self.assertEqual(ended["status"], "completed")
            self.assertIn("ORD-45821", ended["summary"])
            self.assertIn(turn1["ticket_id"], ended["summary"])

    def test_legacy_sqlite_migration_preserves_existing_rows(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = Path(temp_dir) / "legacy.db"
            conn = sqlite3.connect(db_path)
            conn.executescript(
                """
                CREATE TABLE knowledge_documents (id TEXT PRIMARY KEY, organization_id TEXT NOT NULL, text TEXT NOT NULL);
                CREATE TABLE calls (id TEXT PRIMARY KEY, organization_id TEXT NOT NULL, caller_phone TEXT NOT NULL, mode TEXT NOT NULL, language TEXT NOT NULL);
                CREATE TABLE call_turns (id INTEGER PRIMARY KEY AUTOINCREMENT, call_id TEXT NOT NULL, speaker TEXT NOT NULL, text TEXT NOT NULL);
                CREATE TABLE tickets (id TEXT PRIMARY KEY, organization_id TEXT NOT NULL, caller_phone TEXT NOT NULL, title TEXT NOT NULL, description TEXT NOT NULL, call_id TEXT NOT NULL);
                INSERT INTO knowledge_documents VALUES ('DOC-OLD1', 'org-1', 'Legacy refund policy');
                INSERT INTO tickets VALUES ('TCK-OLD1', 'org-1', '999', 'Legacy', 'Old issue', 'CALL-OLD1');
                """
            )
            conn.commit()
            conn.close()

            store = SQLiteStore(db_path)
            store.migrate()
            self.assertEqual(store.list_knowledge("org-1")[0]["id"], "DOC-OLD1")
            ticket = store.list_tickets("org-1")[0]
            self.assertEqual(ticket.id, "TCK-OLD1")
            self.assertEqual(ticket.status, "open")
            self.assertEqual(ticket.priority, "medium")

    def test_http_crud_filters_analytics_whatsapp_and_error_handling(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            service = PlatformService.local(store=SQLiteStore(Path(temp_dir) / "api.db"))
            router = create_handler(service, api_token="tok-123", tts_engine=SilentTTSEngine())
            hdr = {"x-voice-agent-token": "tok-123"}  # case-insensitive header check

            # Missing required field returns clean 400
            bad_status, _h, bad_body = router.handle_json("POST", "/knowledge", {"organization_id": "org-1"}, headers=hdr)
            self.assertEqual(bad_status, 400)
            self.assertIn("text", bad_body)

            # Seed demo knowledge (idempotent)
            seed_status, _h, seed_body = router.handle_json("POST", "/demo/seed", {"organization_id": "org-a"}, headers=hdr)
            self.assertEqual(seed_status, 200)
            self.assertGreaterEqual(json.loads(seed_body)["added_count"], 5)
            seed2_status, _h, seed2_body = router.handle_json("POST", "/demo/seed", {"organization_id": "org-a"}, headers=hdr)
            self.assertEqual(seed2_status, 200)
            self.assertEqual(json.loads(seed2_body)["added_count"], 0)

            # Knowledge update + delete
            add_s, _h, add_b = router.handle_json(
                "POST",
                "/knowledge/",
                {"organization_id": "org-b", "title": "Temp", "category": "general", "text": "Temporary policy"},
                headers=hdr,
            )
            self.assertEqual(add_s, 200)
            doc_id = json.loads(add_b)["document_id"]
            upd_s, _h, upd_b = router.handle_json(
                "PATCH",
                f"/knowledge/{doc_id}",
                {"title": "Updated Temp"},
                headers=hdr,
            )
            self.assertEqual(upd_s, 200)
            self.assertEqual(json.loads(upd_b)["title"], "Updated Temp")
            del_s, _h, _b = router.handle_json("DELETE", f"/knowledge/{doc_id}", headers=hdr)
            self.assertEqual(del_s, 200)

            # Turn on org-a creates ticket & whatsapp log; org-b sees 0 tickets
            t_s, _h, t_b = router.handle_json(
                "POST",
                "/calls/turn",
                {"organization_id": "org-a", "caller_phone": "+919000000001", "text": "Urgent: login OTP nahi aa raha", "language": "hi-IN"},
                headers=hdr,
            )
            self.assertEqual(t_s, 200)
            turn = json.loads(t_b)
            ticket_id = turn["ticket_id"]
            self.assertIsNotNone(ticket_id)

            _, _h, org_b_tickets = router.handle_json("GET", "/tickets?organization_id=org-b", headers=hdr)
            self.assertEqual(json.loads(org_b_tickets)["tickets"], [])

            # Ticket status update + invalid status rejected
            p_bad, _h, _b = router.handle_json("PATCH", f"/tickets/{ticket_id}", {"status": "bogus"}, headers=hdr)
            self.assertEqual(p_bad, 400)
            p_ok, _h, p_body = router.handle_json("PATCH", f"/tickets/{ticket_id}", {"status": "resolved", "priority": "urgent"}, headers=hdr)
            self.assertEqual(p_ok, 200)
            self.assertEqual(json.loads(p_body)["status"], "resolved")

            # Analytics & WhatsApp & runtime info
            a_s, _h, a_b = router.handle_json("GET", "/analytics?organization_id=org-a", headers=hdr)
            self.assertEqual(a_s, 200)
            analytics = json.loads(a_b)
            self.assertEqual(analytics["total_calls"], 1)
            self.assertEqual(analytics["resolution_rate_pct"], 100.0)
            self.assertEqual(analytics["whatsapp_messages"], 1)

            wa_s, _h, wa_b = router.handle_json("GET", "/whatsapp/logs?organization_id=org-a", headers=hdr)
            self.assertEqual(wa_s, 200)
            self.assertEqual(len(json.loads(wa_b)["messages"]), 1)

            rt_s, _h, rt_b = router.handle_json("GET", "/runtime/info", headers=hdr)
            self.assertEqual(rt_s, 200)
            self.assertEqual(json.loads(rt_b)["tts_provider"], "silent")

            # TTS provider header
            tts_s, tts_h, tts_b = router.handle_json(
                "POST",
                "/tts/synthesize",
                {"text": "hi", "language": "en-IN"},
                headers=hdr,
            )
            self.assertEqual(tts_s, 200)
            self.assertEqual(tts_h["X-VoxDesk-TTS-Provider"], "silent")
            self.assertTrue(tts_b.startswith(b"RIFF"))

            # End call
            end_s, _h, end_b = router.handle_json("POST", f"/calls/{turn['call_id']}/end", headers=hdr)
            self.assertEqual(end_s, 200)
            self.assertEqual(json.loads(end_b)["status"], "completed")

            # Delete ticket
            td_s, _h, _b = router.handle_json("DELETE", f"/tickets/{ticket_id}", headers=hdr)
            self.assertEqual(td_s, 200)

    def test_fallback_answers_from_kb_without_opening_unnecessary_ticket(self):
        client = RuleBasedFallbackLLM()
        from voice_agent.domain import CallMode, CallSession, KnowledgeHit

        session = CallSession(id="c1", organization_id="org-1", caller_phone="123", mode=CallMode.SUPPORT, language="en-IN")
        hits = [KnowledgeHit(document_id="DOC-HOURS", text="Support hours are 9 AM to 9 PM IST Monday through Saturday.", score=0.8)]
        decision = client.decide(session, "What are your support hours?", hits)
        self.assertEqual(decision.intent, "knowledge_answer")
        self.assertEqual(decision.citations, ["DOC-HOURS"])
        self.assertIn("9 AM to 9 PM", decision.reply)


if __name__ == "__main__":
    unittest.main()
