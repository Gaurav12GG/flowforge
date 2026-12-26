"""Ready-made workflows shown on the Templates page."""


def _wf(name, desc, nodes, links, needs=()):
    ns, names = [], {}
    for i, (key, type_, label, x, y, params) in enumerate(nodes):
        names[key] = f"n{i + 1}"
        ns.append({"id": f"n{i + 1}", "type": type_, "name": label, "position": {"x": x, "y": y}, "params": params, "settings": {}})
    es = [{"id": f"e{i + 1}", "source": names[a], "sourcePort": sp, "target": names[b], "targetPort": 0}
          for i, (a, sp, b) in enumerate(links)]
    return {"name": name, "description": desc, "needs": list(needs), "nodes": ns, "edges": es}


TEMPLATES = [
    _wf("Hello World", "No credentials needed. Builds a greeting and routes it with an IF.",
        [("t", "manual", "Start", 60, 160, {"sample": '{"name": "Shekhar", "age": 21}'}),
         ("s", "set", "Make greeting", 320, 160, {"values": [
             {"name": "greeting", "value": "Hello {{ $json.name }}!", "type": "string"},
             {"name": "adult", "value": "{{ $json.age >= 18 }}", "type": "boolean"}], "keepOthers": True}),
         ("i", "if", "Is adult?", 580, 160, {"conditions": [{"left": "{{ $json.adult }}", "op": "is_true", "right": ""}], "combine": "and"}),
         ("a", "set", "Adult path", 840, 80, {"values": [{"name": "route", "value": "adult", "type": "string"}], "keepOthers": True}),
         ("b", "set", "Minor path", 840, 250, {"values": [{"name": "route", "value": "minor", "type": "string"}], "keepOthers": True})],
        [("t", 0, "s"), ("s", 0, "i"), ("i", 0, "a"), ("i", 1, "b")]),
    _wf("Webhook → API → JSON response", "Call it from anywhere: fetches data and returns JSON to the caller.",
        [("w", "webhook", "Incoming request", 60, 160, {"path": "hello-api", "method": "ANY", "respond": "respond_node", "sample": '{"body": {"city": "Mumbai"}}'}),
         ("h", "http_request", "Get joke", 330, 160, {"method": "GET", "url": "https://official-joke-api.appspot.com/random_joke"}),
         ("r", "respond_webhook", "Reply", 600, 160, {"statusCode": 200, "bodyType": "json", "body": '{"joke": "{{ $json.setup }} {{ $json.punchline }}"}'})],
        [("w", 0, "h"), ("h", 0, "r")]),
    _wf("Website uptime monitor → Slack", "Every 5 minutes checks a URL and alerts Slack if it is down.",
        [("t", "schedule", "Every 5 min", 60, 160, {"mode": "interval", "every": 5, "unit": "minutes"}),
         ("h", "http_request", "Check site", 320, 160, {"method": "GET", "url": "https://example.com", "fullResponse": True, "failOnError": False}),
         ("i", "if", "Down?", 580, 160, {"conditions": [{"left": "{{ $json.statusCode }}", "op": "gte", "right": "400"}], "combine": "and"}),
         ("s", "slack", "Alert Slack", 840, 100, {"text": "🚨 Site is down (HTTP {{ $json.statusCode }})"})],
        [("t", 0, "h"), ("h", 0, "i"), ("i", 0, "s")], needs=["Slack webhook"]),
    _wf("RSS digest → Telegram", "Weekday mornings: top 5 headlines sent to your Telegram.",
        [("t", "schedule", "Weekdays 9am", 60, 160, {"mode": "cron", "cron": "0 9 * * 1-5", "timezone": "Asia/Kolkata"}),
         ("r", "rss", "Read feed", 320, 160, {"url": "https://hnrss.org/frontpage", "limit": 5}),
         ("a", "aggregate", "Collect titles", 580, 160, {"field": "title", "destination": "titles"}),
         ("m", "set", "Build message", 840, 160, {"values": [{"name": "text", "value": "📰 Top stories:\n{{ $json.titles | join('\n• ') }}", "type": "string"}], "keepOthers": False}),
         ("g", "telegram", "Send", 1100, 160, {"chatId": "", "text": "{{ $json.text }}"})],
        [("t", 0, "r"), ("r", 0, "a"), ("a", 0, "m"), ("m", 0, "g")], needs=["Telegram bot"]),
    _wf("AI summariser API", "POST text to the webhook and get an AI summary back.",
        [("w", "webhook", "Receive text", 60, 160, {"path": "summarise", "method": "POST", "respond": "respond_node", "sample": '{"body": {"text": "FlowForge is a self-hosted workflow tool."}}'}),
         ("a", "ai_chat", "Summarise", 330, 160, {"system": "Summarise the text in one sentence.", "prompt": "{{ $json.body.text }}", "temperature": 0.3, "maxTokens": 200}),
         ("r", "respond_webhook", "Reply", 600, 160, {"statusCode": 200, "bodyType": "json", "body": '{"summary": "{{ $json.text }}"}'})],
        [("w", 0, "a"), ("a", 0, "r")], needs=["AI provider (Groq has a free tier)"]),
    _wf("Form → email notification", "Webhook receives a form and emails you the details.",
        [("w", "webhook", "Form submitted", 60, 160, {"path": "contact-form", "method": "POST", "respond": "immediately", "sample": '{"body": {"name": "Asha", "email": "asha@example.com", "message": "Hi!"}}'}),
         ("e", "email_send", "Email me", 340, 160, {"to": "you@example.com", "subject": "New message from {{ $json.body.name }}", "body": "{{ $json.body.name }} ({{ $json.body.email }}):\n\n{{ $json.body.message }}"})],
        [("w", 0, "e")], needs=["SMTP email account"]),
]
