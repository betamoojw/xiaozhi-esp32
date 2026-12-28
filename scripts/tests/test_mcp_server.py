"""Host tests for the real MCP dispatcher (C++23, libcjson-dev, libmbedtls-dev)."""

import json
import unittest

if __package__:
    from .mcp_host_test_support import McpHostHarness
else:
    from mcp_host_test_support import McpHostHarness


class McpServerTest(McpHostHarness, unittest.TestCase):
    def test_tool_error_message_round_trips(self):
        for message in ['plain error', 'Invalid mode: "press"', r'path C:\new\file',
                        'first\nsecond\r\n\tline', '\b\f\x01\x1f', '错误：模式无效', '']:
            for custom_sender in [True, False]:
                with self.subTest(message=message, custom_sender=custom_sender):
                    request = self.call(42, "test.error", {"message": message})
                    response, = self.responses([request], custom_sender)
                    self.assert_error(response, 42, -32603, message)

    def test_real_press_to_talk_error_and_subsequent_success(self):
        mode = '"press_to_talk"'
        requests = [self.call(1, "self.set_press_to_talk", {"mode": mode}),
                    self.call(2, "self.set_press_to_talk", {"mode": "press_to_talk"}),
                    self.call(3, "self.set_press_to_talk", {"mode": "click_to_talk"})]
        error, *successes = self.responses(requests)
        self.assert_error(error, 1, -32603, "Invalid mode: " + mode)
        for request_id, response in zip([2, 3], successes):
            self.assertEqual(response, {"jsonrpc": "2.0", "id": request_id,
                "result": {"content": [{"type": "text", "text": "true"}], "isError": False}})

    def test_unknown_method_and_tool_errors(self):
        name = 'unknown"\\\n方法'
        requests = [{"jsonrpc": "2.0", "id": 0, "method": name},
                    self.call(-1, name, {})]
        method, tool = self.responses(requests)
        self.assert_error(method, 0, -32601, "Method not implemented: " + name)
        self.assert_error(tool, -1, -32602, "Unknown tool: " + name)

    def test_missing_argument_keeps_error_code(self):
        response, = self.responses([self.call(7, "self.set_press_to_talk", {})])
        self.assert_error(response, 7, -32602, "Missing required argument: mode")

    def test_tavily_registration_tracks_key(self):
        name = "self.tavily.web_search"

        def search(request_id):
            return self.call(request_id, name, {"query": "sample"})

        responses = self.responses([
            self.modern(1), search(2), ":set-key", self.modern(3),
            search(4), ":clear-key", self.modern(5), search(6),
        ], mode="tavily", expected_count=6)
        by_id = {reply["id"]: reply for reply in responses}
        self.assertNotIn(name, [tool["name"] for tool in by_id[1]["result"]["tools"]])
        self.assert_error(by_id[2], 2, -32602, "Unknown tool: " + name)
        self.assertIn(name, [tool["name"] for tool in by_id[3]["result"]["tools"]])
        self.assertNotIn("tvly-host-test", json.dumps(by_id[3]))
        self.assertEqual(by_id[4]["result"]["content"][0]["text"], "Answer: host Tavily result\n\n")
        self.assertNotIn(name, [tool["name"] for tool in by_id[5]["result"]["tools"]])
        self.assert_error(by_id[6], 6, -32602, "Unknown tool: " + name)

    def test_tavily_is_registered_at_boot_with_a_saved_key(self):
        response, = self.responses([self.modern(1)], mode="tavily-boot")
        names = [tool["name"] for tool in response["result"]["tools"]]
        self.assertIn("self.tavily.web_search", names)
        self.assertNotIn("self.firecrawl.web_search", names)
        self.assertNotIn("self.web_search", names)

    def test_firecrawl_registration_tracks_key(self):
        name = "self.firecrawl.web_search"

        def search(request_id):
            return self.call(request_id, name, {"query": "sample"})

        responses = self.responses([
            self.modern(1), search(2), ":set-firecrawl-key", self.modern(3),
            search(4), ":clear-firecrawl-key", self.modern(5), search(6),
        ], mode="firecrawl", expected_count=6)
        by_id = {reply["id"]: reply for reply in responses}
        self.assertNotIn(name, [tool["name"] for tool in by_id[1]["result"]["tools"]])
        self.assert_error(by_id[2], 2, -32602, "Unknown tool: " + name)
        names = [tool["name"] for tool in by_id[3]["result"]["tools"]]
        self.assertIn(name, names)
        self.assertNotIn("self.tavily.web_search", names)
        self.assertNotIn("fc-host-test", json.dumps(by_id[3]))
        self.assertEqual(by_id[4]["result"]["content"][0]["text"],
                         "1. Host Firecrawl result\n   URL: https://example.com/\n   host snippet\n")
        self.assertNotIn(name, [tool["name"] for tool in by_id[5]["result"]["tools"]])
        self.assert_error(by_id[6], 6, -32602, "Unknown tool: " + name)

    def test_firecrawl_is_registered_at_boot_with_a_saved_key(self):
        response, = self.responses([self.modern(1)], mode="firecrawl-boot")
        names = [tool["name"] for tool in response["result"]["tools"]]
        self.assertIn("self.firecrawl.web_search", names)
        self.assertNotIn("self.tavily.web_search", names)

    def test_discovery_before_conversation_hello(self):
        request = self.modern(10000, "server/discover")
        response, = self.responses([request])
        result = response["result"]
        self.assertEqual(response["id"], 10000)
        self.assertEqual(result["supportedVersions"], ["2026-07-28", "2024-11-05"])
        self.assertEqual(result["capabilities"],
                         {"tools": {}, "extensions": {"me.xiaozhi/vision": {}}})
        self.assertEqual(result["_meta"]["io.modelcontextprotocol/serverInfo"],
                         {"name": "host-test", "version": "test"})
        self.assertEqual(result["resultType"], "complete")
        self.assertEqual((result["ttlMs"], result["cacheScope"]), (60000, "private"))

    def test_requests_select_their_own_era(self):
        requests = [self.legacy_init(), self.modern("modern-list"),
                    {"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
                    self.modern(4, "tools/call",
                                {"name": "test.integer", "arguments": {"value": 7}})]
        initialize, modern_list, legacy_list, call = self.responses(requests)
        self.assertEqual(initialize["result"]["protocolVersion"], "2024-11-05")
        self.assertNotIn("resultType", initialize["result"])
        self.assertEqual(modern_list["result"]["tools"], legacy_list["result"]["tools"])
        self.assertEqual(modern_list["result"]["resultType"], "complete")
        self.assertNotIn("resultType", legacy_list["result"])
        self.assertNotIn("ttlMs", legacy_list["result"])
        self.assertEqual(call["result"]["content"][0]["text"], "7")

    def test_string_and_safe_integer_ids_round_trip(self):
        ids = ['quote"\\\n标识', "", -9007199254740991, 9007199254740991]
        replies = self.responses([self.modern(i, "tools/call",
                                 {"name": "test.integer", "arguments": {"value": 3}}) for i in ids])
        self.assertEqual([r["id"] for r in replies], ids)
        for reply, original in zip(replies, ids):
            self.assertIs(type(reply["id"]), type(original))

    def test_invalid_ids_do_not_execute_tools(self):
        requests = [self.call(i, "self.camera.take_photo", {"question": "look"})
                    for i in [None, True, {}, [], 1.25, 9007199254740992]]
        replies = self.responses(requests + [self.call(9, "test.captures", {})])
        for response in replies[:-1]:
            self.assertEqual(response["error"]["code"], -32600)
            self.assertNotIn("id", response)
        self.assertEqual(replies[-1]["result"]["content"][0]["text"], "0")

    def test_notifications_do_not_execute_or_reply(self):
        notification = {"jsonrpc": "2.0", "method": "tools/call", "params": {
            "name": "self.camera.take_photo", "arguments": {"question": "look"}}}
        response, = self.responses([{"jsonrpc": "2.0", "method": "notifications/initialized"},
                                   notification, self.call(8, "test.captures", {})], expected_count=1)
        self.assertEqual(response["result"]["content"][0]["text"], "0")

    def test_parse_errors_reject_trailing_data(self):
        valid = json.dumps(self.call(1, "self.camera.take_photo", {"question": "look"}))
        replies = self.responses(["{", valid + " garbage", [], {"jsonrpc": "1.0", "id": 5,
                                  "method": "tools/list"}, self.call(9, "test.captures", {})])
        self.assertEqual([r["error"]["code"] for r in replies[:-1]],
                         [-32700, -32700, -32600, -32600])
        self.assertEqual(replies[-1]["result"]["content"][0]["text"], "0")

    def test_modern_metadata_cannot_fall_back_to_legacy(self):
        key = "io.modelcontextprotocol/"
        cases = [
            {"jsonrpc": "2.0", "id": 1, "method": "server/discover"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {"_meta": []}},
        ]
        for bad_meta in [{key + "protocolVersion": "2026-07-28"},
                         {key + "clientCapabilities": {}},
                         {key + "protocolVersion": 20260728, key + "clientCapabilities": {}},
                         {key + "protocolVersion": "2026-07-28", key + "clientCapabilities": []},
                         {key + "protocolVersion": "2026-07-28",
                          key + "clientCapabilities": {"extensions": []}},
                         {key + "protocolVersion": "2026-07-28", key + "clientCapabilities": {},
                          key + "clientInfo": {"name": 1, "version": "1"}}]:
            cases.append({"jsonrpc": "2.0", "id": 3, "method": "tools/list",
                          "params": {"_meta": bad_meta}})
        for response in self.responses(cases):
            self.assertEqual(response["error"]["code"], -32602)

    def test_unsupported_version_and_modern_initialize(self):
        request = self.modern(11)
        version = 'unknown"\\\nversion'
        request["params"]["_meta"]["io.modelcontextprotocol/protocolVersion"] = version
        mismatch, initialize = self.responses([request, self.modern(12, "initialize")])
        self.assertEqual(mismatch["error"]["code"], -32022)
        self.assertEqual(mismatch["error"]["data"],
                         {"supported": ["2026-07-28", "2024-11-05"], "requested": version})
        self.assertEqual(initialize["error"]["code"], -32601)

    def test_vision_missing_capability_does_not_use_initialize(self):
        _, response, count = self.responses([
            self.legacy_init(), self.photo("no-vision"), self.call(3, "test.captures", {})])
        self.assertEqual(response["error"]["code"], -32021)
        self.assertEqual(response["error"]["data"], {
            "requiredCapabilities": {"extensions": {"me.xiaozhi/vision": {}}}})
        self.assertEqual(count["result"]["content"][0]["text"], "0")

    def test_invalid_vision_has_no_capture_side_effect(self):
        visions = [True, [], {}, {"url": 5}, {"url": ""},
                   {"url": "ftp://a"}, {"url": "wss://a"}, {"url": "https://"},
                   {"url": "http:///a"}, {"url": "http://?a"}, {"url": "http://a b"},
                   {"url": "http://a\nb"}, {"url": "https://a", "token": 7},
                   {"url": "https://a", "token": "secret\r\nHeader: bad"}]
        replies = self.responses([self.photo(i+10, v) for i, v in enumerate(visions)] +
                                 [self.call(99, "test.captures", {})])
        for response in replies[:-1]:
            self.assertEqual(response["error"]["code"], -32602)
            self.assertEqual(response["error"]["message"], "Invalid vision configuration")
        self.assertEqual(replies[-1]["result"]["content"][0]["text"], "0")

    def test_modern_and_legacy_vision_are_isolated(self):
        requests = [self.legacy_init(),
                    self.photo("a", {"url": "https://a.example/", "token": "a-secret"}),
                    self.photo("b", {"url": "https://b.example/"}),
                    self.photo("fail", {"url": "https://fail.example/", "token": "failed-secret"}),
                    self.call(6, "self.camera.take_photo", {"question": "legacy"}),
                    self.photo("after-fail", {"url": "http://local.example/", "token": ""})]
        _, a, b, failure, legacy, after = self.responses(requests)
        self.assertEqual(a["result"]["content"][0]["text"], "https://a.example/|a-secret|look")
        self.assertEqual(b["result"]["content"][0]["text"], "https://b.example/||look")
        self.assertTrue(failure["result"]["isError"])
        self.assertEqual(legacy["result"]["content"][0]["text"],
                         "https://legacy.example/|legacy-secret|legacy")
        self.assertEqual(after["result"]["content"][0]["text"], "http://local.example/||look")
        for response in (a, b, failure, legacy, after):
            self.assertNotIn("vision", response.get("result", {}).get("_meta", {}))

    def test_deferred_calls_own_metadata_and_response_ids(self):
        requests = [self.photo('first"\\id', {"url": "https://first.example/", "token": "first"}),
                    self.photo("second", {"url": "https://second.example/", "token": "second"}),
                    self.legacy_init("https://last-legacy.example/", "legacy-last"),
                    self.call("legacy", "self.camera.take_photo", {"question": "last"})]
        for sender in (True, False):
            replies = {r["id"]: r for r in self.responses(requests, sender, mode="deferred")}
            self.assertEqual(replies['first"\\id']["result"]["content"][0]["text"],
                             "https://first.example/|first|look")
            self.assertEqual(replies["second"]["result"]["content"][0]["text"],
                             "https://second.example/|second|look")
            self.assertEqual(replies["legacy"]["result"]["content"][0]["text"],
                             "https://last-legacy.example/|legacy-last|last")

    def test_tool_execution_failure_keeps_legacy_error_and_modern_result(self):
        error = 'error"\\\nmessage'
        legacy, modern = self.responses([self.call(1, "test.error", {"message": error}),
            self.modern(2, "tools/call", {"name": "test.error", "arguments": {"message": error}})])
        self.assert_error(legacy, 1, -32603, error)
        self.assertEqual(modern["result"]["resultType"], "complete")
        self.assertEqual(modern["result"]["content"], [{"type": "text", "text": error}])
        self.assertTrue(modern["result"]["isError"])

    def test_modern_integer_rejects_fractions(self):
        bad, good = self.responses([
            self.modern(1, "tools/call", {"name": "test.integer", "arguments": {"value": 1.5}}),
            self.modern(2, "tools/call", {"name": "test.integer", "arguments": {"value": 4}})])
        self.assertEqual(bad["error"]["code"], -32602)
        self.assertEqual(good["result"]["content"][0]["text"], "4")

    def test_number_accepts_fractions_within_range(self):
        legacy, integer, default, modern = self.responses([
            self.call(1, "test.number", {"value": 0.295}),
            self.call(2, "test.number", {"value": -1}),
            self.call(3, "test.number", {}),
            self.modern(4, "tools/call", {"name": "test.number", "arguments": {"value": 0.25}})])
        self.assertEqual(legacy["result"]["content"][0]["text"], "0.295")
        self.assertEqual(integer["result"]["content"][0]["text"], "-1")
        self.assertEqual(default["result"]["content"][0]["text"], "0.5")
        self.assertEqual(modern["result"]["content"][0]["text"], "0.25")

    def test_number_rejects_out_of_range_non_finite_and_strings(self):
        above, below, infinite, text = self.responses([
            self.call(1, "test.number", {"value": 1.5}),
            self.call(2, "test.number", {"value": -1.25}),
            # cJSON reads 1e999 as infinity.
            '{"jsonrpc":"2.0","id":3,"method":"tools/call",'
            '"params":{"name":"test.number","arguments":{"value":1e999}}}',
            self.call(4, "test.number", {"value": "0.5"})])
        self.assert_error(above, 1, -32602, "Property 'value': value 1.5 exceeds maximum 1")
        self.assert_error(below, 2, -32602, "Property 'value': value -1.25 is below minimum -1")
        self.assert_error(infinite, 3, -32602, "Property 'value': value must be a finite number")
        self.assert_error(text, 4, -32602, "Invalid type for argument: value")

    def test_number_schema(self):
        listing, = self.responses([self.modern(1)])
        tool, = [t for t in listing["result"]["tools"] if t["name"] == "test.number"]
        self.assertEqual(tool["inputSchema"]["properties"]["value"],
                         {"type": "number", "default": 0.5, "minimum": -1, "maximum": 1})
        self.assertNotIn("value", tool["inputSchema"].get("required", []))

    def test_number_advertised_bounds_are_accepted(self):
        listing, = self.responses([self.modern(1)], mode="numbers")
        tools = {t["name"]: t for t in listing["result"]["tools"]}
        minimum = tools["test.sum_bounds"]["inputSchema"]["properties"]["value"]["minimum"]
        self.assertEqual(minimum, 0.1 + 0.2)
        call, = self.responses([self.call(2, "test.sum_bounds", {"value": minimum})],
                               mode="numbers")
        self.assertNotIn("error", call)
        self.assertEqual(tools["test.mixed"]["inputSchema"]["properties"],
                         {"gain": {"type": "number", "default": 0.5, "minimum": 0, "maximum": 1},
                          "lower": {"type": "number", "minimum": 0, "maximum": 0.5}})

    def test_number_property_api(self):
        result, = self.responses([], mode="property-api", expected_count=1)
        self.assertEqual(result, {"property_api": "ok"})

    def test_cjson_constructed_bool_arguments(self):
        true_resp, false_resp = self.responses([":cjson-bool-true", ":cjson-bool-false"])
        self.assertEqual(true_resp["result"]["content"], [{"type": "text", "text": "true"}])
        self.assertEqual(false_resp["result"]["content"], [{"type": "text", "text": "false"}])

    def test_modern_image_uses_standard_content_shape(self):
        legacy, modern = self.responses([self.call(1, "test.image", {}),
                                         self.modern(2, "tools/call",
                                                     {"name": "test.image", "arguments": {}})])
        self.assertIsInstance(legacy["result"]["content"][0]["image"], str)
        self.assertEqual(modern["result"]["content"],
                         [{"type": "image", "mimeType": "image/jpeg", "data": "YWJj"}])

    def test_empty_and_user_only_catalogs(self):
        response, discovery = self.responses(
            [self.modern(1), self.modern(2, "server/discover")], mode="empty")
        self.assertEqual(response["result"]["tools"], [])
        self.assertEqual(discovery["result"]["capabilities"], {"tools": {}})
        regular, users = self.responses(
            [self.modern(1), self.modern(2, params={"withUserTools": True})], mode="user-only")
        self.assertEqual(regular["result"]["tools"], [])
        self.assertEqual([t["name"] for t in users["result"]["tools"]], ["test.user"])

    def test_pagination_payload_budget_and_filtering(self):
        tools = []
        cursor = None
        for page in range(20):
            params = {"withUserTools": False}
            if cursor:
                params["cursor"] = cursor
            result, = self.responses([self.modern(page, params=params)], mode="pages")
            self.assertEqual((result["result"]["ttlMs"], result["result"]["cacheScope"]),
                             (60000, "private"))
            tools.extend(result["result"]["tools"])
            cursor = result["result"].get("nextCursor")
            if not cursor:
                break
        else:
            self.fail("Pagination failed to complete")
        names = [tool["name"] for tool in tools]
        self.assertEqual(len(names), len(set(names)))
        self.assertNotIn("test.user", names)
        self.assertEqual([n for n in names if n.startswith("page.")],
                         ["page." + str(i) for i in range(40)])
        users, = self.responses([self.modern(1, params={"withUserTools": True})])
        self.assertIn("test.user", [t["name"] for t in users["result"]["tools"]])

    def test_invalid_list_params_and_oversize_tool(self):
        for params in [{"cursor": 1}, {"withUserTools": 1}, {"cursor": "unknown"}]:
            response, = self.responses([self.modern(1, params=params)])
            self.assertEqual(response["error"]["code"], -32602)
        response, = self.responses([self.modern(1, params={"cursor": "oversize"})], mode="oversize")
        self.assertEqual(response["error"]["code"], -32603)


if __name__ == "__main__":
    unittest.main()
