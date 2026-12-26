"""Forge AI tests: no database, no network, scripted fake LLM.   python -m unittest discover -s tests -v"""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("FLOWFORGE_SECRET", "test-secret-for-unit-tests-only-0123456789")

from app import engine, forge_ai as F, nodes as N     # noqa: E402

CREDS = [{"id": "c-groq", "name": "My Groq API", "type": "openai"}, {"id": "c-smtp", "name": "My Email", "type": "smtp"}]
QUOTE = {"action": "build", "name": "Daily quote", "reply": "Roz subah 7 baje quote jayega.",
         "nodes": [{"id": "a", "type": "schedule", "name": "Every day 7 AM", "params": {"mode": "cron", "cron": "0 7 * * *", "timezone": "Asia/Kolkata"}},
                   {"id": "b", "type": "ai_chat", "name": "Write quote", "params": {"prompt": "One short motivational quote.", "system": "You write quotes."}},
                   {"id": "c", "type": "whatsapp", "name": "Send WhatsApp", "params": {"to": "", "text": "{{ $json.text }}"}}],
         "edges": [{"from": "a", "to": "b"}, {"from": "b", "to": "c"}]}
NEWS = {"action": "build", "reply": "Tech news email.", "nodes": [
    {"id": "n1", "type": "schedule", "name": "Daily 8", "params": {"mode": "cron", "cron": "0 8 * * *", "timezone": "Asia/Kolkata"}},
    {"id": "n2", "type": "rss", "name": "Tech feed", "params": {"url": "https://hnrss.org/frontpage", "limit": 5}},
    {"id": "n3", "type": "aggregate", "name": "Collect", "params": {"field": "title", "destination": "titles"}},
    {"id": "n4", "type": "set", "name": "Build body", "params": {"values": [{"name": "body", "value": "News:\n{{ $json.titles | join('\n- ') }}", "type": "string"}]}},
    {"id": "n5", "type": "email_send", "name": "Email", "params": {"to": "", "subject": "Tech news", "body": "{{ $json.body }}"}}],
    "edges": [{"from": "n1", "to": "n2"}, {"from": "n2", "to": "n3"}, {"from": "n3", "to": "n4"}, {"from": "n4", "to": "n5"}]}
IDEA = {"action": "build", "reply": "Idea banega.", "questions": ["Kahan bhejna hai?"], "nodes": [
    {"id": "m", "type": "manual", "name": "Run", "params": {}},
    {"id": "i", "type": "ai_chat", "name": "Startup idea", "params": {"prompt": "Give one original startup idea with a one-line pitch."}}],
    "edges": [{"from": "m", "to": "i"}]}


def run(plan, cur=(), edges=(), creds=CREDS, msg="Roz subah 7 baje quote WhatsApp karo"):
    return F.process_plan(plan, list(cur), list(edges), creds, "c-groq", F.detect_lang(msg))


def overlaps(nodes):
    for i, a in enumerate(nodes):
        for b in nodes[i + 1:]:
            if F._overlap(a["position"], F.node_h(N.NODES[a["type"]]), b["position"], F.node_h(N.NODES[b["type"]]), pad=0):
                return True
    return False


class Catalog(unittest.TestCase):
    def test_only_real_nodes(self):
        cat = F.build_catalog()
        for t in F.allowed_defs():
            self.assertIn(f"- {t} [", cat)
        for t in ("schedule", "webhook", "ai_chat", "set", "http_request", "email_send", "whatsapp"):
            self.assertIn(f"- {t} [", cat)
        self.assertNotIn("- gmail [", cat)
        self.assertLess(len(F.system_prompt()), 14000)       # small enough for free-tier token limits

    def test_examples_are_valid_against_the_validator(self):
        for _, plan in F.EXAMPLES:
            res, errs = run(plan)
            self.assertEqual(errs, [], errs)


class Build(unittest.TestCase):
    def test_quote_whatsapp(self):
        res, errs = run(QUOTE)
        self.assertEqual(errs, [])
        n = res["nodes"]
        self.assertEqual([x["type"] for x in n], ["schedule", "ai_chat", "whatsapp"])
        self.assertEqual(n[0]["params"]["cron"], "0 7 * * *")
        self.assertEqual(n[1]["credentialId"], "c-groq")                           # saved credential reused
        self.assertIsNone(n[2]["credentialId"])                                    # WhatsApp: nothing saved -> left empty
        self.assertEqual(n[2]["params"]["to"], "")                                 # never invented
        kinds = {(x["kind"], x.get("field")) for x in res["needs"]}
        self.assertIn(("credential", None), kinds)
        self.assertIn(("field", "to"), kinds)
        self.assertEqual([n[i]["position"]["x"] for i in range(3)], [60, 340, 620])
        self.assertTrue(all(e["sourcePort"] == 0 and e["targetPort"] == 0 for e in res["edges"]))
        self.assertEqual(engine.validate(res["nodes"], res["edges"])[1], [])       # the project's own validator agrees
        self.assertFalse(overlaps(n))
        self.assertFalse(res["replace"])

    def test_news_email(self):
        res, errs = run(NEWS, msg="Daily tech news email karo")
        self.assertEqual(errs, [])
        self.assertEqual([x["type"] for x in res["nodes"]], ["schedule", "rss", "aggregate", "set", "email_send"])
        em = res["nodes"][-1]
        self.assertEqual(em["credentialId"], "c-smtp")
        self.assertEqual(em["params"]["to"], "")
        self.assertIn(("field", "to"), {(x["kind"], x.get("field")) for x in res["needs"]})
        self.assertNotIn("credential", {x["kind"] for x in res["needs"]})          # SMTP is saved
        self.assertIn("\\n", res["nodes"][3]["params"]["values"][0]["value"])      # real newline inside the expression was escaped
        self.assertFalse(overlaps(res["nodes"]))

    def test_idea_builds_and_asks_where(self):
        res, errs = run(IDEA, msg="Startup idea generate karke bhejo")
        self.assertEqual(errs, [])
        self.assertEqual([x["type"] for x in res["nodes"]], ["manual", "ai_chat"])
        self.assertEqual(res["questions"], ["Kahan bhejna hai?"])

    def test_branching_layout_has_no_overlap(self):
        plan = {"action": "build", "reply": "x", "nodes": [
            {"id": "t", "type": "manual", "params": {}},
            {"id": "i", "type": "if", "name": "Check", "params": {"conditions": [{"left": "{{ $json.a }}", "op": "equals", "right": "1"}]}},
            {"id": "y", "type": "set", "name": "Yes", "params": {"values": [{"name": "r", "value": "yes"}]}},
            {"id": "n", "type": "set", "name": "No", "params": {"values": [{"name": "r", "value": "no"}]}},
            {"id": "m", "type": "merge", "name": "Join", "params": {}}],
            "edges": [{"from": "t", "to": "i"}, {"from": "i", "fromPort": 0, "to": "y"}, {"from": "i", "fromPort": 1, "to": "n"}, {"from": "y", "to": "m"}, {"from": "n", "to": "m", "toPort": 1}]}
        res, errs = run(plan)
        self.assertEqual(errs, [])
        self.assertFalse(overlaps(res["nodes"]))
        pos = {x["name"]: x["position"] for x in res["nodes"]}
        self.assertLess(pos["Yes"]["y"], pos["No"]["y"])


class Validation(unittest.TestCase):
    def bad(self, plan, needle):
        res, errs = run(plan)
        self.assertIsNone(res)
        self.assertTrue(any(needle in e for e in errs), errs)

    def test_unknown_node(self):
        p = json.loads(json.dumps(QUOTE)); p["nodes"][2]["type"] = "instagram"
        self.bad(p, "unknown node type")

    def test_gmail_not_offered(self):
        p = json.loads(json.dumps(QUOTE)); p["nodes"][2]["type"] = "gmail"
        self.bad(p, "unknown node type")

    def test_broken_edge(self):
        p = json.loads(json.dumps(QUOTE)); p["edges"][1]["to"] = "zzz"
        self.bad(p, "not in nodes")

    def test_disconnected_node(self):
        p = json.loads(json.dumps(QUOTE)); p["edges"] = p["edges"][:1]
        self.bad(p, "not connected")

    def test_cycle(self):
        p = json.loads(json.dumps(QUOTE)); p["edges"].append({"from": "c", "to": "b"})
        res, errs = run(p)
        self.assertIsNone(res)

    def test_no_trigger(self):
        p = json.loads(json.dumps(QUOTE)); p["nodes"] = p["nodes"][1:]; p["edges"] = [p["edges"][1]]
        self.bad(p, "trigger")

    def test_required_field_empty(self):
        p = json.loads(json.dumps(QUOTE)); p["nodes"][1]["params"]["prompt"] = ""
        self.bad(p, "required field")

    def test_bad_cron_and_select(self):
        p = json.loads(json.dumps(QUOTE)); p["nodes"][0]["params"]["cron"] = "every morning"
        self.bad(p, "invalid schedule")
        p = json.loads(json.dumps(QUOTE)); p["nodes"][0]["params"]["mode"] = "daily"
        self.bad(p, "must be one of")

    def test_bad_expression_and_missing_node_ref(self):
        p = json.loads(json.dumps(QUOTE)); p["nodes"][2]["params"]["text"] = "{{ $json.text | shout }}"
        self.bad(p, "unknown filter")
        p = json.loads(json.dumps(QUOTE)); p["nodes"][2]["params"]["text"] = '{{ $node["Nope"].json.text }}'
        self.bad(p, "does not exist")
        p = json.loads(json.dumps(QUOTE)); p["nodes"][2]["params"]["text"] = "{{ $json.text && }}"
        self.bad(p, "bad expression")

    def test_untouched_set_default_rejected(self):
        p = json.loads(json.dumps(QUOTE)); p["nodes"].append({"id": "s", "type": "set", "params": {}}); p["edges"].append({"from": "c", "to": "s"})
        self.bad(p, "configure")

    def test_user_value_default_is_blanked_and_no_invented_secret(self):
        p = json.loads(json.dumps(NEWS)); del p["nodes"][4]["params"]["to"]          # model left the placeholder default {{ $json.email }}
        res, errs = run(p)
        self.assertEqual(errs, [])
        self.assertEqual(res["nodes"][4]["params"]["to"], "")


class Edit(unittest.TestCase):
    def setUp(self):
        res, errs = run(QUOTE)
        self.assertEqual(errs, [])
        self.cur, self.edges = res["nodes"], res["edges"]
        self.ids = [n["id"] for n in self.cur]

    def test_time_change_keeps_everything_else(self):
        plan = {"action": "edit", "reply": "8 baje kar diya", "nodes": [{"id": self.ids[0], "params": {"cron": "0 8 * * *"}}, {"id": self.ids[1]}, {"id": self.ids[2]}],
                "edges": [{"from": self.ids[0], "to": self.ids[1]}, {"from": self.ids[1], "to": self.ids[2]}]}
        res, errs = run(plan, self.cur, self.edges)
        self.assertEqual(errs, [])
        self.assertEqual([n["id"] for n in res["nodes"]], self.ids)                   # same nodes, no rebuild
        self.assertEqual(res["nodes"][0]["params"]["cron"], "0 8 * * *")
        self.assertEqual(res["nodes"][0]["params"]["timezone"], "Asia/Kolkata")       # merged, not wiped
        self.assertEqual(res["nodes"][1]["credentialId"], "c-groq")
        self.assertEqual([n["position"] for n in res["nodes"]], [n["position"] for n in self.cur])
        self.assertFalse(res["replace"])

    def test_insert_node_relayouts_without_overlap(self):
        plan = {"action": "edit", "reply": "translate added", "nodes": [{"id": i} for i in self.ids] + [{"id": "t", "type": "ai_chat", "name": "Translate", "params": {"prompt": "Translate to Hindi: {{ $json.text }}"}}],
                "edges": [{"from": self.ids[0], "to": self.ids[1]}, {"from": self.ids[1], "to": "t"}, {"from": "t", "to": self.ids[2]}]}
        res, errs = run(plan, self.cur, self.edges)
        self.assertEqual(errs, [])
        self.assertEqual(len(res["nodes"]), 4)
        self.assertFalse(overlaps(res["nodes"]))

    def test_append_node_keeps_positions(self):
        plan = {"action": "edit", "reply": "x", "nodes": [{"id": i} for i in self.ids] + [{"id": "s", "type": "slack", "name": "Slack", "params": {"text": "{{ $json.text }}"}}],
                "edges": [{"from": self.ids[0], "to": self.ids[1]}, {"from": self.ids[1], "to": self.ids[2]}, {"from": self.ids[2], "to": "s"}]}
        res, errs = run(plan, self.cur, self.edges)
        self.assertEqual(errs, [])
        self.assertEqual([n["position"] for n in res["nodes"][:3]], [n["position"] for n in self.cur])
        self.assertFalse(overlaps(res["nodes"]))

    def test_build_over_existing_canvas_is_flagged_for_confirmation(self):
        res, errs = run(NEWS, self.cur, self.edges)
        self.assertEqual(errs, [])
        self.assertTrue(res["replace"])


class Chat(unittest.TestCase):
    def test_repair_round_fixes_bad_json_once(self):
        bad = json.loads(json.dumps(QUOTE)); bad["nodes"][2]["type"] = "instagram"
        replies = ["Sure! here you go:\n```json\n" + json.dumps(bad) + "\n```", json.dumps(QUOTE)]
        calls = []

        def llm(messages):
            calls.append(messages)
            return replies[len(calls) - 1]
        res = F.chat("Roz subah 7 baje quote WhatsApp karo", [], [], [], "", CREDS, llm)
        self.assertEqual(res["action"], "build")
        self.assertTrue(res["repaired"])
        self.assertEqual(len(calls), 2)                                                # exactly one repair round
        self.assertIn("unknown node type", calls[1][-1]["content"])

    def test_still_wrong_after_repair_gives_clean_error(self):
        calls = []

        def llm(messages):
            calls.append(1)
            return "I cannot do that."
        res = F.chat("Roz subah 7 baje quote WhatsApp karo", [], [], [], "", CREDS, llm)
        self.assertEqual(res["action"], "error")
        self.assertEqual(len(calls), 2)
        self.assertNotIn("nodes", res)

    def test_ask_and_chat_return_no_graph(self):
        res = F.chat("hi", [], [], [], "", CREDS, lambda m: json.dumps({"action": "ask", "reply": "Kya banana hai?"}))
        self.assertEqual((res["action"], res["reply"]), ("ask", "Kya banana hai?"))

    def test_parser_handles_think_and_fences(self):
        self.assertEqual(F.parse_json('<think>hmm</think>```json\n{"a": 1}\n```'), {"a": 1})
        with self.assertRaises(ValueError):
            F.parse_json("no json here")

    def test_prompt_contains_canvas_for_followups(self):
        res, _ = run(QUOTE)
        msgs = F.build_messages("time 8 kar do", [{"role": "user", "content": "quote"}], res["nodes"], res["edges"], "Daily quote")
        self.assertIn("CURRENT CANVAS", msgs[1]["content"])
        self.assertIn(res["nodes"][0]["id"], msgs[1]["content"])

    def test_language_detection(self):
        self.assertEqual(F.detect_lang("Roz subah 7 baje quote WhatsApp karo"), "hinglish")
        self.assertEqual(F.detect_lang("Send me a daily email with tech news"), "en")
        self.assertEqual(F.detect_lang("रोज़ सुबह 7 बजे कोट भेजो"), "hindi")


if __name__ == "__main__":
    unittest.main()


class Guards(unittest.TestCase):
    def test_invented_model_name_is_dropped_but_user_named_model_kept(self):
        p = json.loads(json.dumps(QUOTE)); p["nodes"][1]["params"]["model"] = "gpt-4"
        res, errs = run(p)
        self.assertEqual(errs, [])
        self.assertEqual(res["nodes"][1]["params"]["model"], "")
        res, errs = F.process_plan(p, [], [], CREDS, "c-groq", "en", "build it with gpt-4 please")
        self.assertEqual(res["nodes"][1]["params"]["model"], "gpt-4")

    def test_invented_secrets_in_http_node_are_rejected(self):
        base = {"action": "build", "reply": "x", "nodes": [{"id": "t", "type": "manual", "params": {}},
                {"id": "h", "type": "http_request", "name": "Call API", "params": {"url": "https://api.example.com/data", "method": "GET"}}], "edges": [{"from": "t", "to": "h"}]}
        res, errs = run(base)
        self.assertEqual(errs, [])
        bad = json.loads(json.dumps(base)); bad["nodes"][1]["params"]["headers"] = [{"name": "Authorization", "value": "Bearer YOUR_API_KEY"}]
        res, errs = run(bad)
        self.assertIsNone(res); self.assertTrue(any("secret header" in e for e in errs), errs)
        bad = json.loads(json.dumps(base)); bad["nodes"][1]["params"]["url"] = "https://api.example.com/data?api_key=abc123"
        res, errs = run(bad)
        self.assertIsNone(res); self.assertTrue(any("API key" in e for e in errs), errs)

    def test_edit_reports_removed_nodes(self):
        res, _ = run(QUOTE)
        ids = [n["id"] for n in res["nodes"]]
        plan = {"action": "edit", "reply": "x", "nodes": [{"id": ids[0]}, {"id": ids[1]}], "edges": [{"from": ids[0], "to": ids[1]}]}
        res2, errs = run(plan, res["nodes"], res["edges"])
        self.assertEqual(errs, [])
        self.assertTrue(any("Send WhatsApp" in n for n in res2["notes"]), res2["notes"])

    def test_language_sticks_for_followups(self):
        hist = [{"role": "user", "content": "Roz subah 7 baje quote WhatsApp karo"}, {"role": "assistant", "content": "ok"}]
        res = F.chat("Startup idea generate karke bhejo", hist, [], [], "", CREDS, lambda m: json.dumps(IDEA))
        self.assertEqual(res["lang"], "hinglish")
