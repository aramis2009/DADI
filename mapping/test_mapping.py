import os
import tempfile
import unittest
from unittest.mock import patch

import deciders
import mapper


class MappingTests(unittest.TestCase):
    def test_trace_questions_validate_by_request_and_retain_only_supported_answers(self):
        trace = [{"index": 2}, {"index": 7}]
        body = deciders.openai_trace_body(trace, [(2, ["role", "verb", "critical"]), (7, ["role", "critical"])],
                                           "Inspect items", [], mapper.ROLES, mapper.VERBS)
        self.assertEqual(body["input"][1]["content"][1]["data"], {"trace": trace})
        self.assertEqual([q["name"] for q in body["questions"]],
                         ["r2_role", "r2_critical", "r2_verb", "r2_evidence", "r7_role", "r7_critical", "r7_evidence"])
        def choice(name, value, confidence=0.93):
            return dict(name=name, type="choice", choice=value, confidence=confidence)

        payload = {"answers": [
            choice("r99_role", "business_write"), choice("r7_role", "business_write", 0.2),
            choice("r2_role", "business_read"), choice("r2_verb", "not-a-verb"),
            choice("r2_evidence", "sequence"), dict(name="r2_critical", type="predicate", probability=0.8),
            dict(name="r7_critical", type="predicate", probability=0.2),
            dict(name="r7_critical", type="predicate", probability=0.9),
        ], "usage": {"input_tokens": 1000}}
        out = deciders.read_openai_trace(payload, body, [], mapper.ROLES, mapper.VERBS)
        self.assertEqual(set(out), {2, 7})
        self.assertEqual((out[2]["role"], out[2]["critical"]), ("business_read", 0.8))
        self.assertEqual(out[2]["decision_evidence"], {"kind": "sequence", "confidence": 0.93})
        self.assertEqual(out[2]["fields"]["verb"]["reason"], "invalid_choice")
        self.assertEqual(out[7]["fields"]["role"]["reason"], "low_confidence")
        self.assertEqual(out[7]["fields"]["critical"]["reason"], "missing_or_refused")
        self.assertNotIn("cost", out[7])
        with self.assertRaises(ValueError):
            deciders.read_openai_trace({}, body, [], mapper.ROLES, mapper.VERBS)

    def test_trace_preserves_followed_record_reads_and_falls_back_on_batch_error(self):
        import io
        import json

        origin = "https://example.test"
        def call(index, path, html):
            c = dict(idx=index, run=0, method="GET", url=origin + path, path=path.split("?")[0], status=200, referer=None,
                     resource_type="document", res_mime="text/html", res_text=html, res_json=None, req_body=None,
                     req_headers={}, res_hdr={}, polling=False, ui_action=None, prev=None, next=None, depends_on=[], sends_secret=False)
            c["html_evidence"] = mapper.html_evidence(c, "")
            return c

        calls = [
            call(2, "/catalog", '<title>Records</title><ul><li><a href="/item?id=1">First</a></li><li><a href="/item?id=2">Second</a></li></ul>'),
            call(4, "/item?id=1", "<h2>First</h2><form><input name='note'></form>"),
            call(7, "/item?id=2", "<h2>Second</h2><form><input name='note'></form>"),
            call(8, "/other", "<p>A captured answer.</p><table><tr><th>Name</th><th>Date</th></tr></table>"),
        ]
        mapper.mark_linked_records(calls)
        mapper.response_context(calls)
        dump = io.StringIO()
        with patch.object(deciders, "ask_openai_trace", side_effect=RuntimeError("offline")) as ask:
            out, failures = mapper.trace_decisions(calls, "", [], origin, dump=dump)
        ask.assert_called_once()
        self.assertEqual(failures, 1)
        doc = json.loads(dump.getvalue())
        self.assertEqual(doc["har_indices"], [8])
        trace = doc["body"]["input"][1]["content"][1]["data"]["trace"]
        self.assertEqual([row["index"] for row in trace], [2, 4, 7, 8])
        self.assertEqual(trace[0]["linked_records_followed"], 2)
        self.assertEqual(trace[1]["record_links_from"], [2])
        self.assertEqual(trace[3]["evidence"]["response"]["tables"], [{"columns": ["Name", "Date"], "data_rows": 0}])
        self.assertEqual(mapper.response_evidence(dict(calls[3], res_size=0), {}, True)["tables"], [["Name", "Date"]])
        self.assertEqual([d["role"] for d in out], ["business_read", "business_read", "business_read", "form_page"])
        self.assertEqual(out[3]["field_sources"]["role"]["reason"], "transport_error")

    def test_trace_cannot_demote_observed_results_and_rendered_commands(self):
        origin = "https://example.test"

        def call(index, **overrides):
            return dict(dict(idx=index, run=0, method="GET", url=origin + "/records?id=2", path="/records",
                             status=200, referer=origin + "/start", resource_type="document", res_mime="text/html",
                             res_text="", res_json=None, req_body=None, req_headers={}, res_hdr={}, polling=False,
                             ui_action=None, prev=None, next=None, depends_on=[], sends_secret=False, html_evidence={}),
                        **overrides)

        command = dict(method="POST", res_mime="text/xml", command_effect="update", req_body={
            "jakarta.faces.partial.ajax": "true", "jakarta.faces.partial.render": "result",
        }, depends_on=[{"from_call": 0, "field": "body.state", "from_response_path": "html.input.state"}])
        partial = '<partial-response><update id="result"><![CDATA[<span>42</span>]]></update></partial-response>'
        calls = [
            call(0, html_evidence={"task_result": True, "has_form": True}),
            call(1, res_text=partial, **command),
            call(2, res_mime="application/json", res_json={"value": 42}),
            call(3, res_mime="application/pdf"),
            call(4, res_mime="application/json", res_json={}),
            call(5, res_text='<partial-response><error/></partial-response>', **command),
            call(6, res_text=partial.replace('id="result"', 'id="unrelated"'), **command),
            call(7, res_mime="application/json", res_json={"value": 42}, resource_type="fetch"),
            call(8, res_mime="application/json", res_json={"value": 42}, req_headers={"sec-purpose": "prefetch;prerender"}),
            call(9, res_mime="application/json", res_json={"value": 42}, resource_type="xhr",
                 trigger={"source": "target", "kind": "click", "action_index": 1}),
        ]
        actions = ["Inspect records"]
        asked = set()

        def answer(body, actions, roles, verbs, cache_dir):
            asked.update(q["name"] for q in body["questions"])
            fake = {"answers": [{"name": f"r{i}_critical", "type": "predicate", "probability": 0}
                                for i in range(len(calls))]}
            return deciders.read_openai_trace(fake, body, actions, roles, verbs)

        mapper.response_context(calls)
        with patch.object(deciders, "ask_openai_trace", side_effect=answer):
            decisions, failures = mapper.trace_decisions(calls, "", actions, origin)
        self.assertEqual(failures, 0)
        self.assertEqual([d["critical"] for d in decisions], [0.7, 0.85, 0.7, 0.7, 0, 0, 0, 0, 0, 0.7])
        self.assertEqual([decisions[i]["field_sources"]["critical"]["reason"] for i in range(4)],
                         ["observed_result", "observed_command", "observed_result", "observed_result"])
        self.assertTrue(all(f"r{i}_business_action" in asked for i in range(len(calls))))
        self.assertEqual({q for q in asked if q.endswith("_critical")}, {f"r{i}_critical" for i in range(4, 9)})

    def test_trace_protects_json_with_inputs_shared_by_the_same_document_form(self):
        origin = "https://example.test"
        page = origin + "/entry?record=9134"
        common = dict(run=0, referer=page, status=200, req_headers={"x-requested-with": "XMLHttpRequest"}, res_hdr={},
                      req_body=None, res_text="", ui_action=None, prev=None, next=None, depends_on=[], polling=False,
                      sends_secret=False, html_evidence={})
        lookup = dict(common, method="GET", path="/quote", res_mime="application/json", res_json={"value": 42})
        submit = dict(common, method="POST", path="/entry", url=page, req_kind="form",
                      req_body={"quantity": "5200", "reference": "45-601", "record": "9134"},
                      res_mime="text/html", res_json=None, resource_type="document")
        calls = [
            dict(lookup, url=origin + "/quote?quantity=5200"),
            dict(lookup, url=origin + "/quote/45601?at=2026-01-01", path="/quote/{id}"),
            dict(lookup, url=origin + "/quote?record=9134", resource_type="fetch"),
            dict(lookup, url=origin + "/quote?p=5200", req_headers={"sec-purpose": "prefetch"}, resource_type="fetch"),
            dict(lookup, url=origin + "/quote?quantity=5200", referer=origin + "/other"),
            submit,
            dict(lookup, url=origin + "/quote?quantity=5200"),
            dict(submit, method="GET", req_kind=None, req_body=None, url=origin + "/new"),
            submit,
        ]
        calls = [dict(c, idx=i) for i, c in enumerate(calls)]
        requested = set()

        def answer(body, actions, roles, verbs, cache_dir):
            requested.update(q["name"] for q in body["questions"])
            return deciders.read_openai_trace({"answers": [
                {"name": f"r{i}_critical", "type": "predicate", "probability": 0} for i in (0, 1, 2, 3, 4, 6)
            ]}, body, actions, roles, verbs)

        mapper.response_context(calls)
        with patch.object(deciders, "ask_openai_trace", side_effect=answer):
            decisions, failures = mapper.trace_decisions(calls, "", [], origin)
        self.assertEqual(failures, 0)
        self.assertEqual([decisions[i]["critical"] for i in (0, 1, 2, 3, 4, 6)], [0.7, 0.7, 0, 0, 0, 0])
        self.assertEqual(requested & {f"r{i}_critical" for i in (0, 1, 2, 3, 4, 6)},
                         {"r2_critical", "r3_critical", "r4_critical", "r6_critical"})

    def test_openai_payload_contains_bounded_changed_content_and_capture_evidence(self):
        def table(value):
            return f"<table><tr><th>Item</th><th>Value</th></tr><tr><td>Sample</td><td>{value}</td></tr></table>"

        url = "https://example.com/results"
        common = dict(run=0, url=url, path="/results", method="GET", status=200, referer=url, req_body=None,
                      req_headers={}, res_hdr={}, res_mime="text/html", res_json=None, sends_secret=False,
                      ui_action=None, prev=None, next=None, depends_on=[], polling=False, html_evidence={})
        prep = dict(common, res_text='<main><p>Shared introduction</p><input name="scope" value="all">' + table(12) + '</main>')
        proc = dict(common, status=303, method="POST", res_hdr={"location": "/results?scope=paid"}, res_text="")
        result = dict(common, url=url + "?scope=paid", res_text='<nav>Menu</nav><main><p>Shared introduction</p>'
                      '<div><p>Current sample: paid &amp; cleared</p></div><input name="scope" value="paid">'
                      '<p>private-value ' + "word " * 300 + '</p>' + table(29) + '</main>',
                      trigger={"kind": "click", "source": "target", "action_index": 5,
                               "control": {"tag": "a", "label": "Show paid", "selector": "not-exported"}},
                      expected="gold-only", gold="gold-only")
        mapper.response_context([prep, proc, result], ("private-value",))
        state = mapper.request_state(result, "openai", "form_page")
        evidence = state["response"]
        self.assertEqual(evidence["result_diff"], {"rows_added": 1, "rows_removed": 1, "fields_changed": ["scope"]})
        self.assertEqual(evidence["redirect_lineage"], [{"method": "POST", "status": 303, "direction": "from"}])
        self.assertEqual(evidence["excerpt_basis"], "changed_blocks")
        self.assertTrue(evidence["result_excerpt"].startswith("Current sample: paid & cleared"))
        self.assertEqual(len(evidence["result_excerpt"]), 800)
        self.assertEqual(state["trigger"]["control"], {"tag": "a", "label": "Show paid"})
        self.assertEqual(state["result_assessment"], "uncertain")
        body = deciders.body_for("openai", state, "See the sample", [], mapper.ROLES, mapper.VERBS)
        self.assertEqual(body["input"][1]["content"][1]["data"], state)
        for unrelated in ("Shared introduction", "Menu", "gold-only", "private-value"):
            self.assertNotIn(unrelated, str(body))

    def test_openai_can_settle_prose_but_cannot_demote_an_observed_selection_result(self):
        call = dict(run=0, method="GET", url="https://example.com/results", path="/results", status=200, referer=None,
                    res_mime="text/html", res_text="<main><p>Only one scope qualifies.</p></main>", res_json=None,
                    req_body=None, req_headers={}, res_hdr={}, polling=False, ui_action=None, prev=None, next=None,
                    depends_on=[], resource_type="document", sends_secret=False)
        call["html_evidence"] = mapper.html_evidence(call, "Check the scope")
        mapper.response_context([call])
        with patch.object(deciders, "ask", return_value={"role": "business_read", "critical": 0.91, "fields": {"role": {}, "critical": {}}}):
            self.assertEqual(mapper.decide_with("openai", call, "", [], "example.com")["role"], "business_read")
        self.assertEqual(mapper.decide_with("rules", call, "", [], "example.com")["role"], "form_page")
        selection = dict(call, method="POST", req_body={"scope": "paid"}, selection_query=True, ui_filter=True,
                         html_evidence={})
        with patch.object(deciders, "ask", return_value={"critical": 0.1, "fields": {"critical": {}}}):
            result = mapper.decide_with("openai", selection, "", [], "example.com")
        self.assertEqual(result["critical"], 0.7)
        self.assertEqual(result["field_sources"]["critical"]["reason"], "selection_result")
        save = dict(selection, ui_filter=False, req_body={"scope": "paid", "confirm": "1"})
        self.assertEqual(mapper.decide_with("rules", save, "", [], "example.com")["role"], "business_read")
        with patch.object(deciders, "ask", return_value={"role": "business_write", "verb": "update",
                                                         "fields": {"role": {}, "verb": {}}}):
            result = mapper.decide_with("openai", save, "", [], "example.com")
        self.assertEqual((result["role"], result["verb"]), ("business_write", "update"))

    def test_evidence_names_fall_back_per_field_and_reuse_cache(self):
        evidence = {"action": "Read annual rates", "path": "/reports/rate{route_value}.html",
                    "observed": ["2025", "2026"], "used_tools": ["read_rate"]}
        answers = [{"name": "tool", "type": "choice", "choice": "get_rate", "confidence": 0.92},
                   {"name": "parameter", "type": "choice", "choice": "abstain"}]
        with tempfile.TemporaryDirectory() as cache, patch.dict(os.environ, {"OPENAI_API_KEY": "fixture"}), \
                patch.object(deciders, "post", return_value={"answers": answers}) as post:
            result = deciders.ask_names(evidence, cache_dir=cache)
            self.assertEqual(result["tool"], {"name": "get_rate", "source": "openai", "reason": None, "confidence": 0.92})
            self.assertEqual(result["parameter"], {"name": "year", "source": "fallback", "reason": "abstained"})
            self.assertTrue(deciders.ask_names(evidence, cache_dir=cache)["cache_hit"])
            post.assert_called_once()

        choices = deciders.naming_candidates(evidence)
        for answer, reason in [({"choice": "year", "confidence": 0.2}, "low_confidence"),
                               ({"choice": "year", "confidence": True}, "invalid_confidence"),
                               ({"choice": "constructor", "confidence": 1}, "invalid_choice")]:
            result = deciders.resolve_names(choices, [{"name": "parameter", "type": "choice", **answer}])
            self.assertEqual(result["parameter"]["reason"], reason)
            self.assertNotEqual(result["tool"]["name"], "read_rate")
            self.assertEqual(result["parameter"]["name"], "year")

    def test_trigger_prefers_the_submit_control_and_excludes_parser_traffic(self):
        t = 1767225600000
        page = "https://example.com/options"
        click = {"_run": 0, "_line_index": 4, "t": t, "kind": "click", "page": page,
                 "pass": "trial", "el": {"tag": "input", "type": "submit", "form": "/results",
                                          "id": "go", "text": "Find"}}
        submit = {"_run": 0, "_line_index": 5, "i": 51, "t": t, "kind": "submit", "page": page, "pass": "trial"}
        entry = {"_run": 0, "_dadiPass": "trial", "request": {"method": "POST", "url": "https://example.com/results"}}
        actions = [click, submit]
        with self.subTest(source="submit_control"):
            self.assertEqual(mapper.request_trigger(entry, submit, actions, page, t, 3000),
                             {"run": 0, "action_index": 4, "kind": "click", "source": "submit_control",
                              "control": {"tag": "input", "type": "submit", "id": "go", "label": "Find"}})
        with self.subTest(source="initiator"):
            entry["request"]["url"] = "https://example.com/data"
            entry["_initiator"] = {"type": "script", "url": page}
            self.assertEqual(mapper.request_trigger(entry, None, actions, None, t, 3000)["source"], "initiator")
        with self.subTest(source="contradictory target"):
            self.assertIsNone(mapper.request_trigger(entry, click, [click], page, t, 3000))
        with self.subTest(source="different pass"):
            self.assertIsNone(mapper.request_trigger(dict(entry, _dadiPass="other"), submit, actions, page, t, 3000))
        with self.subTest(source="out of window"):
            self.assertIsNone(mapper.request_trigger(entry, submit, actions, page, t + 3001, 3000))
        with self.subTest(source="parser"):
            self.assertIsNone(mapper.request_trigger(dict(entry, _initiator={"type": "parser", "url": page}),
                                                     submit, actions, page, t, 3000))

    def test_selection_query_uses_changed_results_and_keeps_the_default_read(self):
        form = ('<select name="year"><option value="2025">2025</option>'
                '<option value="2026" selected>2026</option></select>')
        returned = form.replace(' selected', '').replace('value="2025"', 'value="2025" selected')
        results = '<table><tr><th>Name</th><th>Score</th></tr><tr><td>A</td><td>42</td></tr></table>'
        page = {"run": 0, "capture_pass": "setup", "url": "https://example.com/rates", "method": "GET", "status": 200,
                "res_mime": "text/html", "res_text": form + results, "ui_filter": False,
                "trigger": {"source": "target", "kind": "click"}}
        for label, body, expected in (("Search", results.replace("42", "12"), True),
                                      ("Rechercher", results.replace("42", "12"), True),
                                      ("Search", results, False)):
            with self.subTest(label=label, expected=expected):
                before = dict(page)
                post = dict(page, capture_pass="trial", referer=page["url"], method="POST",
                            res_text=returned + body, req_body={"year": "2025", "go": "apply"},
                            trigger={"source": "submit_control", "control": {"name": "go", "label": label}})
                mapper.mark_selection_queries([before, post])
                self.assertEqual(bool(post.get("selection_query")), expected)
                self.assertEqual(bool(before.get("selection_default")), expected)
                if expected:
                    common = dict(polling=False, sends_secret=False, res_hdr={}, res_json=None, ui_action=None, req_body=None)
                    self.assertEqual(mapper.baseline(dict(common, **before), [])["role"], "business_read")
                    self.assertEqual(mapper.baseline(dict(common, **post), [])["role"], "business_read")
                    for trigger in ({"source": "target", "kind": "start"}, {"source": "recorded", "kind": "click"}):
                        incidental = dict(page, trigger=trigger, html_evidence={"task_result": True})
                        mapper.mark_selection_queries([incidental, post])
                        self.assertEqual(mapper.baseline(dict(common, **incidental), [])["role"], "form_page")

    def test_login_bootstrap_follows_the_landing_document_not_the_last_control(self):
        host = "example.com"
        scope = {"run": 0, "capture_pass": None, "host": host}
        landing_url = f"https://{host}/home"
        login = dict(scope, sends_secret=True, url=f"https://{host}/submit", method="POST", status=303, res_hdr={"location": "/home"},
                     depends_on=[])
        landing = dict(scope, sends_secret=False, method="GET", status=200, res_mime="text/html", t=1,
                       url=landing_url, depends_on=[])
        widget = dict(scope, sends_secret=False, method="GET", status=200, res_mime="application/json",
                      t=60000, referer=landing_url, url=f"https://{host}/data", res_json={}, res_text="{}",
                      trigger={"source": "recorded"}, ui_action="asynchronous context", resource_type="xhr",
                      req_headers={}, depends_on=[])
        task_read = dict(widget, trigger={"source": "target"})
        provider = dict(widget)
        consumer = dict(widget, method="POST", depends_on=[{"from_call": 4}])
        other_document = dict(landing, url=f"https://{host}/elsewhere")
        after_navigation = dict(widget)
        mapper.mark_login_bootstrap([login, landing, widget, task_read, provider, consumer, other_document, after_navigation])
        self.assertTrue(widget["login_bootstrap"])
        self.assertNotIn("login_bootstrap", task_read)
        self.assertNotIn("login_bootstrap", provider)
        self.assertNotIn("login_bootstrap", after_navigation)

    def map_fixture(self, requests, task="", actions=(), referrers=None):
        import json, subprocess, sys
        from pathlib import Path

        entries = []
        for i, (method, url, post, status, mime, text, headers, event) in enumerate(requests):
            request = {"method": method, "url": "https://example.com" + url, "headers": []}
            if referrers and i in referrers:
                request["headers"].append({"name": "Referer", "value": "https://example.com" + referrers[i]})
            if post:
                request["postData"] = {"mimeType": post[0], "text": post[1]}
            entry = {"startedDateTime": f"2026-01-01T00:00:0{i}.000Z", "request": request,
                     "response": {"status": status, "headers": [{"name": k, "value": v} for k, v in headers.items()],
                                  "content": {"mimeType": mime, "text": text}}}
            if event is not None:
                entry["_dadiAction"] = event
            entries.append(entry)
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            (work / "network.har").write_text(json.dumps({"log": {"entries": entries}}))
            (work / "actions.jsonl").write_text("\n".join(json.dumps(a) for a in actions))
            subprocess.run([sys.executable, mapper.__file__, directory, "--task", task, "--decider", "rules",
                            "--quiet", "--registry", str(work / "registry.json")], check=True, capture_output=True)
            replay = work / "replay.json"
            return (json.loads(replay.read_text()) if replay.is_file() else None,
                    json.loads((work / "decisions_per_request.json").read_text()))

    def test_same_write_repeated_in_a_new_ui_event_keeps_one_step_per_encoding(self):
        encodings = [("application/x-www-form-urlencoded", "name=sample"), ("application/json", '{"name":"sample"}')]
        requests = [("POST", "/records", post, 200, "application/json", '{"saved":true}', {}, i)
                    for i, post in enumerate(encodings)]
        events = [{"i": i, "t": 1767225600000 + i * 1000, "kind": "submit", "el": {"tag": "form"}}
                  for i in range(2)]
        replay, _ = self.map_fixture(requests, actions=events)
        writes = [op for op in replay["operations"].values() if op["steps"]]
        self.assertEqual([[step["content_type"] for step in op["steps"]] for op in writes],
                         [[mime] for mime, _ in encodings])

    def test_parameterized_redirect_keeps_the_input_to_a_captured_download(self):
        requests = [
            ("GET", "/download?report=annual", None, 302, "text/html", "", {"Location": "/artifact/opaque"}, 0),
            ("GET", "/data", None, 200, "application/json", "{}", {}, None),
            ("GET", "/artifact/opaque", None, 307, "text/html", "", {"Location": "/archive"}, None),
            ("GET", "/archive", None, 200, "application/zip", "", {"Content-Type": "Application/Zip; x=y"}, 1),
        ]
        events = [{"i": i, "t": 1767225600000 + i * 1000, "kind": "click", "el": {"tag": "a", "text": text}}
                  for i, text in enumerate(("Download", "Open file"))]
        replay, decisions = self.map_fixture(requests, actions=events)
        self.assertEqual((decisions[0]["role"], decisions[0]["critical"]), ("business_read", True))
        op, = (op for op in replay["operations"].values() if op["steps"] and "report" in op["inputs"])
        self.assertIn("report", op["inputs"])
        step, = op["steps"]
        self.assertEqual((step["har_index"], step["response"]["mime"]), (0, "application/zip"))
        self.assertFalse(any(s["har_index"] == 3 for op in replay["operations"].values() for s in op["steps"]))

    def test_distinct_report_redirects_keep_inputs_when_they_share_a_download(self):
        sources = [("GET", f"/report?id={i}", None, 302, "text/html", "", {"Location": "/file"}, None)
                   for i in (17, 22)]
        dest = ("GET", "/file", None, 200, "application/pdf", "", {}, None)
        replay, decisions = self.map_fixture([sources[0], dest, sources[1], dest])
        self.assertEqual([decisions[i]["critical"] for i in (0, 2)], [True, True])
        self.assertTrue(any("id" in op["inputs"] for op in replay["operations"].values()))
        _, overlapped = self.map_fixture([*sources, dest, dest])
        self.assertEqual([overlapped[i]["critical"] for i in (0, 1)], [False, False])

    def test_lookup_text_is_a_result_even_when_autocomplete_consumes_hidden_state(self):
        form = '<form><input name="search"><input type="hidden" name="csrf" value="nonce123">'
        requests = [
            ("GET", "/lookup?id=89", None, 200, "text/html", form + "<p>Account balance: <output>42</output></p></form>", {}, None),
            ("POST", "/lookup", ("application/x-www-form-urlencoded",
             "csrf=nonce123&javax.faces.source=search&javax.faces.partial.ajax=true&javax.faces.partial.render=search&search_query=sample"),
             200, "application/xml", "<partial-response/>", {}, None),
        ]
        _, decisions = self.map_fixture(requests, "Check account balance")
        self.assertEqual((decisions[1]["role"], decisions[1]["critical"]), ("ui_support", False))
        self.assertEqual((decisions[0]["role"], decisions[0]["critical"]), ("business_read", True))

    def test_read_redirect_is_setup_even_when_it_has_a_query(self):
        call = dict(method="GET", url="https://example.com/records?view=ready", status=302,
                    res_hdr={"location": "/records?view=current"}, polling=False,
                    sends_secret=False, req_body=None, ui_action=None)
        with patch.object(deciders, "ask") as ask:
            out = mapper.decide_with("openai", call, "find records", [], "example.com")
        ask.assert_not_called()
        self.assertEqual((out["role"], out["verb"]), ("form_page", "read"))
        call.update(method="POST", res_mime="text/html", res_text="")
        self.assertEqual(mapper.baseline(call, [])["role"], "business_write")

    def test_form_state_provider_without_record_is_not_a_result(self):
        call = dict(method="GET", url="https://example.com/records?id=89", status=200, res_hdr={},
                    res_mime="text/html", res_json=None, polling=False, sends_secret=False,
                    ui_action=None, req_body=None)
        form = '<form><input name="term"><input type="hidden" name="state" value="nonce"></form>'
        for response, role in ((form, "form_page"), (form + '<p>Record <data value="89">89</data></p>', "business_read")):
            call["res_text"] = response
            call["html_evidence"] = mapper.html_evidence(call, "Find records")
            self.assertFalse(mapper.form_state_only(call, {"unrelated"}))
            call["form_state_only"] = mapper.form_state_only(call, {"state"})
            with self.subTest(role=role):
                self.assertEqual(mapper.baseline(call, [])["role"], role)

    def test_form_state_provider_with_changed_prose_reaches_openai(self):
        form = '<form><input name="entry"><input type="hidden" name="state" value="nonce"></form>'
        base = dict(run=0, url="https://example.com/lookup", path="/lookup", method="GET", status=200,
                    referer=None, req_body=None, req_headers={}, res_hdr={}, res_mime="text/html", res_json=None,
                    sends_secret=False, ui_action=None, prev=None, next=None, depends_on=[], polling=False,
                    resource_type="document", res_text=form + "<p>Choose an entry.</p>")
        for changed in (False, True):
            page = dict(base)
            result = dict(base, url=base["url"] + "?id=17", referer=base["url"])
            if changed:
                result["res_text"] = form + "<p>The account has a credit of 42.</p>"
            for call in (page, result):
                call["html_evidence"] = mapper.html_evidence(call, "Check balance")
            result["form_state_only"] = mapper.form_state_only(result, {"state"})
            self.assertTrue(result["form_state_only"])
            mapper.response_context([page, result])
            self.assertEqual(mapper.decide_with("rules", result, "", [], "example.com")["role"], "form_page")
            with patch.object(deciders, "ask", return_value={"role": "business_read", "critical": 0.91,
                                                             "fields": {"role": {}, "critical": {}}}) as ask:
                decision = mapper.decide_with("openai", result, "Check balance", [], "example.com")
            self.assertEqual(ask.call_count, int(changed))
            self.assertEqual(decision["role"], "business_read" if changed else "form_page")
            if changed:
                self.assertEqual(ask.call_args.args[1]["result_assessment"], "uncertain")

    def test_query_without_response_evidence_does_not_ground_a_business_read(self):
        call = dict(method="GET", url="https://example.com/records?id=89", status=200, res_hdr={},
                    res_mime="text/html", res_json=None, polling=False, sends_secret=False,
                    ui_action=None, req_body=None, targeted_ui=True)
        for status, body, role in ((200, "<p>Temporarily unavailable.</p>", "form_page"),
                                   (200, '<a href="/">Return</a><p>Account balance for entry 89 unavailable.</p>', "form_page"),
                                   (200, "<p>The account balance is <output>42</output>.</p>", "business_read"),
                                   (200, "<span>2025</span><span>42</span>", "business_read"),
                                   (500, "<p>The account balance is <output>42</output>.</p>", "form_page"),
                                   (200, "<p>Entry 89</p>", "form_page")):
            call["status"] = status
            call["res_text"] = "<title>Records</title><h1>Records</h1>" + body
            call["html_evidence"] = mapper.html_evidence(call, "Check the account balance")
            with self.subTest(body=body):
                self.assertEqual(mapper.baseline(call, [])["role"], role)

    def test_sibling_record_links_support_a_selected_document_with_a_record_heading(self):
        requests = [
            ("GET", "/directory", None, 200, "text/html",
             '<a href="/details?id=1">Record A</a><a href="/details?id=2">Record B</a>', {}, None),
            ("GET", "/details?id=1", None, 200, "text/html", "<main><h2>Record A</h2></main>", {}, None),
            ("GET", "/details?id=2", None, 200, "text/html", '<main><h2>Unavailable</h2><a href="/">Return</a></main>', {}, None),
        ]
        _, rows = self.map_fixture(requests)
        self.assertEqual([row["role"] for row in rows], ["form_page", "business_read", "form_page"])

    def test_record_lineage_requires_a_rendered_identity_or_a_followed_artifact(self):
        post = ("application/x-www-form-urlencoded", "sample=1")
        requests = [
            ("POST", "/submit", post, 303, "text/html", "", {"Location": "/confirm?item=217"}, None),
            ("GET", "/confirm?item=217", None, 200, "text/html",
             '<p>Record 217</p><a href="/document?item=217">Copy</a>', {}, None),
            ("GET", "/document?item=217", None, 200, "application/pdf", "", {}, None),
            ("POST", "/submit", post, 303, "text/html", "", {"Location": "/confirm?item=841"}, None),
            ("GET", "/confirm?item=841", None, 200, "text/html", '<p>Unavailable: 841</p><a href="/">Return</a>', {}, None),
            ("GET", "/directory", None, 200, "text/html",
             '<table><tr><td><a href="/show?item=12">A</a></td></tr></table>', {}, None),
            ("GET", "/show?item=12", None, 200, "text/html", '<span id="result">12</span>', {}, None),
            ("GET", "/show?item=43", None, 200, "text/html", '<span id="result">43</span>', {}, None),
        ]
        _, rows = self.map_fixture(requests, referrers={2: "/confirm?item=217", 6: "/directory", 7: "/directory"})
        self.assertEqual([rows[i]["role"] for i in (1, 4, 6, 7)],
                         ["business_read", "form_page", "business_read", "form_page"])

    def test_sibling_routes_require_matching_action_schema_and_distinct_data(self):
        def call(path, body, action="list reports"):
            return dict(url="https://example.com" + path, path=path, run=0, method="GET", status=200,
                        critical=True, decision=dict(business_action=action, role="business_read", verb="read"),
                        res_mime="application/json", res_json=body, depends_on=[])
        first = call("/periods/report2025.html", {"count": 10})
        for second in (
            call("/periods/report2026.html", {"count": "11"}),
            call("/archive/report2026.html", {"count": 11}),
            call("/periods/report2026.html", {"count": 10}),
            call("/periods/report2026.html", {"count": 11}, "find archive"),
        ):
            with self.subTest(second=second["url"], body=second["res_json"]):
                mapper.infer_sibling_routes([first, second])
                self.assertNotIn("route_sibling", first)
                self.assertNotIn("route_sibling", second)
        second = call("/periods/report2026.html", {"count": 11})
        conflicting = [first, second, call("/periods/report2027.html", {"other": 12}), call("/periods/report2028.html", {"other": 13})]
        mapper.infer_sibling_routes(conflicting)
        self.assertTrue(all("route_sibling" not in c for c in conflicting))
        mapper.infer_sibling_routes([first, second])
        self.assertEqual(first["path"], "/periods/report{route_value}.html")
        self.assertEqual(first["route_sibling"]["values"], ["2025", "2026"])
        self.assertEqual(second["route_sibling"]["sample"], "2026")

    def test_grounded_filter_uses_result_rows_not_layout_or_form_controls(self):
        event = dict(kind="intent", effect="read", t=1000, form_method="POST", form_action="https://example.com/results")
        self.assertFalse(mapper.observed_filter(event, "https://example.com/other", "POST", "document", 1100, 500))
        self.assertFalse(mapper.observed_filter(event, event["form_action"], "POST", "document", 3000, 500))
        submitted = mapper.observed_filter(event, event["form_action"], "POST", "document", 1100, 500)
        self.assertTrue(submitted)
        call = dict(method="POST", url=event["form_action"], path="/results", res_mime="text/html", status=200,
                    resource_type="document", ui_filter=submitted, ui_effect="read", polling=False, sends_secret=False,
                    req_body={"period": "recent"}, req_headers={}, res_hdr={}, res_json=None, ui_action=None,
                    prev=None, next=None, depends_on=[])
        controls = '<table><tr><td><input name="period"></td><td>Period</td></tr></table>'
        rows = '<tr><th>Item</th><th>Value</th></tr><tr><td>Example</td><td>42</td></tr>'
        call["res_text"] = controls
        self.assertFalse(mapper.html_evidence(call, "find values"))
        call["res_text"] += f'<table>{rows}<tr><td>{controls}</td></tr></table>'
        call["html_evidence"] = mapper.html_evidence(call, "find values")
        self.assertTrue(call["html_evidence"]["filter_result"])
        with patch.object(deciders, "ask", return_value=dict(critical=0.09, fields={"critical": {}})):
            out = mapper.decide_with("openai", call, "find values", [], "example.com")
        self.assertTrue(out["critical"] >= 0.5)
        self.assertEqual(out["field_sources"]["critical"]["reason"], "task_result")

    def test_calendar_filter_matches_selected_date_on_same_origin(self):
        event = dict(kind="intent", effect="read", t=1000, navigation_action="https://example.com/edition?day=12-03-2025", page="https://example.com/editions")
        for url, expected in (("https://example.com/edition?day=12-03-2025", True),
                              ("https://example.com/edition?day=13-03-2025", False),
                              ("https://other.example.com/edition?day=12-03-2025", False)):
            self.assertEqual(mapper.observed_filter(event, url, "GET", "document", 1100, 500), expected)

    def test_title_alone_does_not_ground_results_but_document_index_does(self):
        call = dict(method="GET", url="https://example.com/info", res_mime="text/html", status=200,
                    resource_type="document", targeted_ui=True)
        title = "<title>Daily publications</title><h1>Daily publications</h1>"
        tables = "<table><tr><th>Contact</th><th>Building</th></tr><tr><td>Office</td><td>Main</td></tr></table>"
        for body, result in ((tables, False),
                             ('<ul><li>Go to daily publications</li><li>Choose a publication date</li></ul>'
                              '<form><input name="date"></form>', False),
                             ('<h2>Recent publications</h2><ul><li><a href="a.pdf">One</a></li>'
                              '<li><a href="b.pdf">Two</a></li></ul>', True),
                             ('<ul><li><a href="/contact">Contact</a></li><li><a href="/about">About</a></li></ul>', False)):
            with self.subTest(body=body):
                call["res_text"] = title + body
                self.assertEqual(mapper.html_evidence(call, "find daily publications")["task_result"], result)

    def test_targeted_form_does_not_become_an_independent_result(self):
        call = dict(method="GET", url="https://example.com/records/filter", path="/records/filter",
                    res_text='<form><input name="term"></form>', res_mime="text/html", status=200,
                    resource_type="document", targeted_ui=True, req_body=None, req_headers={}, res_json=None,
                    res_hdr={}, polling=False, ui_action=None, prev=None, next=None, depends_on=[], sends_secret=False)
        call["html_evidence"] = mapper.html_evidence(call, "find records")
        fields = dict(role={}, critical={})
        with patch.object(deciders, "ask", return_value=dict(role="business_read", critical=0.99, fields=fields)):
            out = mapper.decide_with("openai", call, "find records", ["find records"], "example.com")
        self.assertEqual(out["role"], "form_page")
        self.assertLess(out["critical"], 0.5)
        self.assertEqual(out["field_sources"]["critical"]["reason"], "navigation_without_result")

    def test_action_subject_matters_more_than_format_or_task_constraints(self):
        call = dict(method="GET", url="https://example.com/values/summary", res_mime="text/html", status=200,
                    resource_type="document")
        table = "<table><tr><th>Month</th><th>Value</th></tr><tr><td>June</td><td>42</td></tr></table>"
        task = "Read daily values in a table without entering personal data"
        for heading, result in (("Personal data", False), ("XY 2026", True)):
            call["res_text"] = "<h1>" + heading + "</h1>" + table
            with self.subTest(heading=heading):
                self.assertEqual(mapper.html_evidence(call, task, ["Consult an annual XY table"])["task_result"], result)

    def test_dialog_only_response_prepares_a_command(self):
        start = "<partial-response><changes>"
        end = '<update id="javax.faces.ViewState"><![CDATA[state]]></update></changes></partial-response>'
        dialog = '<update id="page:prompt"><![CDATA[<div role="alertdialog">Proceed?</div>]]></update>'
        call = dict(method="POST", url="https://example.com/records", polling=False, sends_secret=False,
                    ui_action=None, status=200, res_text=start + dialog + end, command_effect="delete",
                    req_body={"javax.faces.partial.ajax": "true"})
        call["opens_dialog"] = mapper.opens_dialog(call)
        self.assertTrue(call["opens_dialog"])
        self.assertEqual(mapper.baseline(call, [])["role"], "form_page")
        call["res_text"] = start + dialog + '<update id="page:records">Updated records</update>' + end
        call["opens_dialog"] = mapper.opens_dialog(call)
        self.assertFalse(call["opens_dialog"])
        self.assertEqual(mapper.baseline(call, [])["verb"], "delete")

    def test_postback_verb_uses_invoked_command_not_page_or_input_names(self):
        call = dict(method="POST", url="https://example.com/search", polling=False, sends_secret=False,
                    ui_action=None, status=200, res_text="",
                    req_body={"__EVENTTARGET": "root$btnDeleteRecord", "filter": "red"})
        call["command_effect"] = mapper.command_effect(call)
        decision = mapper.baseline(call, ["search records"])
        self.assertEqual((decision["role"], decision["verb"]), ("business_write", "delete"))

        call["req_body"] = {"__EVENTTARGET": "root$grid", "__EVENTARGUMENT": "Edit$2"}
        call["command_effect"] = mapper.command_effect(call)
        self.assertEqual(mapper.baseline(call, [])["role"], "form_page")

        call["req_body"] = {"jakarta.faces.source": "page:btnSearchCancellationRequests"}
        call["command_effect"] = mapper.command_effect(call)
        decision = mapper.baseline(call, [])
        self.assertEqual((decision["role"], decision["verb"]), ("business_read", "read"))

    def test_partial_ui_events_are_not_business_actions(self):
        src = "page:field"
        base = {"jakarta.faces.partial.ajax": "true", "jakarta.faces.source": src,
                "jakarta.faces.partial.render": src}
        call = dict(method="POST", url="https://example.com/search", polling=False, sends_secret=False,
                    ui_action=None, res_text="", req_body={**base, src + "_query": "pear"})
        call["partial_interaction"] = mapper.partial_interaction(call)
        self.assertEqual(call["partial_interaction"], "autocomplete")
        self.assertEqual(mapper.baseline(call, [])["role"], "ui_support")

        call.update(req_body={**base, "jakarta.faces.behavior.event": "change"},
                    res_text="<update><![CDATA[<span>Saved</span>]]></update>")
        self.assertIsNone(mapper.partial_interaction(call))
        call["res_text"] = "<update><![CDATA[<select><option>Available</option></select>]]></update>"
        self.assertEqual(mapper.partial_interaction(call), "dependent_select")

        call.update(req_body={"__ASYNCPOST": "true", "__EVENTTARGET": "page$selector", "page$selector": "1"},
                    res_text="|updatePanel|panel|<select><option>Available</option></select>|")
        self.assertEqual(mapper.partial_interaction(call), "dependent_select")
        call["req_body"]["__ASYNCPOST"] = "false"
        self.assertIsNone(mapper.partial_interaction(call))

    def test_dependencies_require_same_run_and_a_consumed_value(self):
        url = "https://portal.example.com"

        def call(path, text="", *, run=0, pass_="pass1", body=None):
            return dict(run=run, capture_pass=pass_, url=url + path, path=path.split("?")[0],
                        host="portal.example.com", status=200, referer=None, res_mime="text/html",
                        res_text=text, res_headers=[], res_hdr={}, req_headers={}, req_body=body)

        unrelated = call("/intro", '<a href="/another?scope=company">Other page</a>')
        state = '<input type="hidden" name="csrf" value="long-csrf-token">'
        provider = call("/records", state)
        unrelated_use = call("/search?scope=company")
        same_run_use = call("/records", body={"csrf": "long-csrf-token"})
        other_pass_use = call("/records", pass_="pass2", body={"csrf": "long-csrf-token"})
        other_run_use = call("/records", run=1, body={"csrf": "long-csrf-token"})
        mapper.find_dependencies([unrelated, provider, unrelated_use, same_run_use, other_pass_use, other_run_use])
        self.assertEqual(unrelated_use["depends_on"], [])
        self.assertEqual(same_run_use["depends_on"], [
            {"field": "body.csrf", "from_call": 1, "from_response_path": "html.input.csrf"},
        ])
        self.assertEqual(other_pass_use["depends_on"], [])
        self.assertEqual(other_run_use["depends_on"], [])

    def test_confidence_and_invalid_probability_fall_back_per_field(self):
        payload = {"answers": [
            {"type": "choice", "name": "role", "choice": "noise", "confidence": 0.25},
            {"type": "choice", "name": "verb", "choice": "read", "confidence": 0.9},
            {"type": "predicate", "name": "critical", "probability": True},
            {"type": "refusal", "name": "business_action"},
        ]}
        call = dict(method="GET", url="https://portal.example.com/results", path="/results", req_body=None, req_headers={},
                    res_json={}, res_text="", status=200, res_mime="application/json", res_hdr={}, polling=False,
                    html_evidence={}, resource_type=None, ui_action=None, prev=None, next=None, depends_on=[],
                    sends_secret=False)
        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"}), patch.object(deciders, "post", return_value=payload):
            out = mapper.decide_with("openai", call, "find records", ["find records"], "portal.example.com")
        self.assertEqual(out["source"], "mixed")
        self.assertEqual(out["role"], "business_read")
        self.assertEqual(out["field_sources"]["role"], {"source": "baseline", "reason": "low_confidence", "confidence": 0.25})
        self.assertEqual(out["field_sources"]["critical"]["reason"], "invalid_probability")
        self.assertEqual(out["field_sources"]["business_action"]["reason"], "missing_or_refused")
        self.assertEqual(out["field_sources"]["verb"], {"source": "openai", "reason": None, "confidence": 0.9})
        for invalid in (float("nan"), float("inf"), -0.1, 1.1, False, "0.9"):
            self.assertFalse(deciders.probability(invalid))

    def test_cache_separates_evidence_task_model_and_opt_out(self):
        payload = {"answers": [
            {"type": "choice", "name": "role", "choice": "business_read"},
            {"type": "choice", "name": "verb", "choice": "read"},
            {"type": "predicate", "name": "critical", "probability": 0.9},
        ]}

        def ask(summary, task="read results", cache=None):
            state = {"request": {"url": "/results"}, "response": {"summary": summary}}
            return deciders.ask("openai", state, task, [], mapper.ROLES, mapper.VERBS, cache_dir=cache)

        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"}), \
                patch.object(deciders, "post", return_value=payload) as post:
            self.assertFalse(ask("result A", cache=directory).get("cache_hit", False))
            self.assertTrue(ask("result A", cache=directory)["cache_hit"])
            self.assertFalse(ask("result B", cache=directory).get("cache_hit", False))
            self.assertFalse(ask("result A", task="another task", cache=directory).get("cache_hit", False))
            with patch.dict(os.environ, {"DADI_OPENAI_MODEL": "different-model"}):
                self.assertFalse(ask("result A", cache=directory).get("cache_hit", False))
            self.assertFalse(ask("result A").get("cache_hit", False))
            self.assertEqual(post.call_count, 5)

    def test_shared_label_keeps_every_critical_route(self):
        import json, subprocess, sys
        table = lambda h: f"<table><tr><th>{h}</th><th>Date</th></tr><tr><td>Example</td><td>2026-01-01</td></tr></table>"
        page = lambda t, b: f"<!doctype html><title>{t}</title><main><h1>{t}</h1>{b}</main>"
        paths = [("/regulations/search.php?type=law", page("Regulations", table("Regulation"))),
                 ("/records/view.php?id=7", page("Record", table("Field"))),
                 ("/regulations/search.php?type=decree", page("Regulations", table("Regulation"))),
                 ("/records/view.php?id=9", page("Record", table("Field"))),
                 ("/regulations/resolutions.php?year=2025", page("Resolutions", table("Resolution")))]
        entries = [{"startedDateTime": f"2026-01-01T00:00:0{i}.000Z", "_resourceType": "document", "_dadiPass": "pass1",
                    "_dadiAction": 0, "request": {"method": "GET", "url": "https://portal.example.com" + p, "headers": []},
                    "response": {"status": 200, "headers": [], "content": {"mimeType": "text/html", "text": t}}}
                   for i, (p, t) in enumerate(paths)]
        here = os.path.dirname(os.path.abspath(__file__))
        with tempfile.TemporaryDirectory() as d:
            json.dump({"log": {"entries": entries}}, open(os.path.join(d, "network.har"), "w"))
            open(os.path.join(d, "actions.jsonl"), "w").write(json.dumps(
                {"i": 0, "t": 1767225600000, "pass": "pass1", "kind": "start", "page": "https://portal.example.com/"}))
            env = {**os.environ, "OPENAI_API_KEY": "", "OPENROUTER_API_KEY": ""}
            subprocess.run([sys.executable, os.path.join(here, "mapper.py"), d, "--task", "Search regulations and view records",
                            "--actions", "search regulations,view record", "--decider", "rules", "--quiet",
                            "--registry", os.path.join(d, "registry.json")], check=True, capture_output=True, env=env)
            acts = json.load(open(os.path.join(d, "mapping.json")))["actions"]
            self.assertEqual({n: [s["path_template"] for s in a["steps"]] for n, a in acts.items()}, {
                "search regulations": ["/regulations/search.php"],
                "search regulations (resolutions.php)": ["/regulations/resolutions.php"],
                "view record": ["/records/view.php"]})
            self.assertEqual(acts["search regulations (resolutions.php)"]["variant_of"], "search regulations")
            handoff = {a["meaning"]["name"]: a for a in json.load(open(os.path.join(d, "handoff.json")))["actions"]}
            self.assertEqual(handoff["search regulations (resolutions.php)"]["status"], "partial")
            self.assertEqual(handoff["search regulations"]["status"], "complete")
            out = subprocess.run([sys.executable, os.path.join(here, "evaluate.py"), os.path.join(d, "decisions_per_request.json")],
                                 check=True, capture_output=True, text=True).stdout
            self.assertIn("catalog coverage 3/3 critical routes reach an action", out)

    def test_catalog_keeps_distinct_write_shapes_on_the_same_route(self):
        import json, subprocess, sys
        from pathlib import Path

        form, json_mime = "application/x-www-form-urlencoded", "application/json"
        requests = [("POST", "/records", form, "name=sample"), ("GET", "/counts", None, None),
                    ("POST", "/records", form, "amount=42"), ("GET", "/counts", None, None),
                    ("POST", "/records", json_mime, '{"name":"sample"}')]
        entries = []
        for index, (method, path, mime, body) in enumerate(requests):
            request = {"method": method, "url": "https://example.com" + path, "headers": []}
            if body:
                request["postData"] = {"mimeType": mime, "text": body}
            entries.append({"startedDateTime": f"2026-01-01T00:00:0{index}.000Z", "request": request,
                            "response": {"status": 200, "headers": [],
                                         "content": {"mimeType": "application/json", "text": '{"count":1}'}}})
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            (work / "network.har").write_text(json.dumps({"log": {"entries": entries}}))
            subprocess.run([sys.executable, str(Path(mapper.__file__)), directory, "--decider", "rules",
                            "--quiet", "--registry", str(work / "registry.json")], check=True, capture_output=True)
            actions = json.loads((work / "mapping.json").read_text())["actions"]
            writes = [a for a in actions.values() if a["verb"] == "create"]
            self.assertEqual([a["steps"][0]["har_index"] for a in writes], [0, 2, 4])
            self.assertEqual([a["variant_of"] for a in writes[1:]], ["create /records"] * 2)

if __name__ == "__main__":
    unittest.main()
