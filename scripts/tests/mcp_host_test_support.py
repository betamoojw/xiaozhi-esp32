"""Shared host harness compiling the real MCP dispatcher and JSON implementation."""

import json
import os
import shlex
import shutil
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


class McpHostHarness:
    """Platform-only fakes; subclasses can link production tool implementations."""

    extra_sources = ()
    extra_include_dirs = ()
    extra_compile_flags = ()
    extra_stubs = {}
    driver_source = None

    @classmethod
    def setUpClass(cls):
        compiler = shlex.split(os.environ.get("CXX", "c++"))
        cls.use_spiram = os.environ.get("MCP_TEST_SPIRAM") == "1"
        if not compiler or shutil.which(compiler[0]) is None:
            raise unittest.SkipTest("requires a host C++23 compiler")
        cls.directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.directory.cleanup)
        build = Path(cls.directory.name)
        # Compile the firmware's dispatcher and tools with host platform stubs
        # and the real cJSON parser/serializer.
        stubs = {
            "platform.h": r'''
                #pragma once
                #define _APPLICATION_H_
                #define SETTINGS_H
                #define BOARD_NAME "host-test"
                #include <cstdlib>
                #include <cstring>
                #include <functional>
                #include <iostream>
                #include <string>
                #include <utility>
                #include <vector>
                class Application {
                public:
                    std::vector<std::function<void()>> pending;
                    static Application& GetInstance() {
                        static Application app;
                        return app;
                    }
                    void Schedule(std::function<void()> fn) {
                        pending.push_back(std::move(fn));
                    }
                    void Drain() {
                        while (!pending.empty()) {
                            auto tasks = std::move(pending);
                            pending.clear();
                            for (auto& task : tasks) task();
                        }
                    }
                    void SendMcpMessage(const std::string& payload) {
                        std::cout << "default\t" << payload << '\n';
                    }
                    void Reboot() { std::abort(); }
                    bool UpgradeFirmware(const std::string&) { std::abort(); }
                };
                class Settings {
                public:
                    Settings(const std::string&, bool = false) {}
                    int GetInt(const std::string&, int fallback) { return fallback; }
                    bool GetBool(const std::string&, bool fallback) { return fallback; }
                    std::string GetString(const std::string&, const std::string& fallback) {
                        return fallback;
                    }
                    void SetInt(const std::string&, int) {}
                    void SetString(const std::string&, const std::string&) {}
                };
                inline void vTaskDelay(int) { std::abort(); }
                #define pdMS_TO_TICKS(value) (value)
            ''',
            "esp_system.h": r'''
                #pragma once
                #include <cstdlib>
                [[noreturn]] inline void esp_system_abort(const char*) { std::abort(); }
            ''',
            "esp_err.h": r'''
                #pragma once
                using esp_err_t = int;
                constexpr esp_err_t ESP_OK = 0, ESP_ERR_INVALID_ARG = 1, ESP_ERR_NVS_NOT_FOUND = 2;
            ''',
            "esp_log.h": "\n".join(
                f"#define ESP_LOG{level}(...) ((void)0)" for level in "EWID"
            ),
            "esp_heap_caps.h": "",
            "nvs.h": r'''
                #pragma once
                #include "esp_err.h"
                using nvs_handle_t = unsigned;
                constexpr int NVS_READONLY = 0, NVS_READWRITE = 1;
                inline std::string saved_tavily_key, saved_firecrawl_key;
                inline std::string& SavedKey(std::string_view key) {
                    if (key.size() > 15) std::abort();  // NVS_KEY_NAME_MAX_SIZE - 1
                    if (key == "tavily_api_key") return saved_tavily_key;
                    if (key == "firecrawl_key") return saved_firecrawl_key;
                    std::abort();
                }
                inline int nvs_open(const char*, int, nvs_handle_t* nvs) {
                    *nvs = 1;
                    return ESP_OK;
                }
                inline int nvs_get_str(nvs_handle_t, const char* key, char* buffer, size_t* size) {
                    const auto& saved = SavedKey(key);
                    if (saved.empty() || saved.size() >= *size) return 1;
                    std::memcpy(buffer, saved.c_str(), saved.size() + 1);
                    *size = saved.size() + 1;
                    return ESP_OK;
                }
                inline void nvs_close(nvs_handle_t) {}
                inline int nvs_set_str(nvs_handle_t, const char* key, const char* value) {
                    SavedKey(key) = value;
                    return ESP_OK;
                }
                inline int nvs_erase_key(nvs_handle_t, const char* key) {
                    SavedKey(key).clear();
                    return ESP_OK;
                }
                inline int nvs_commit(nvs_handle_t) { return ESP_OK; }
            ''',
            "esp_app_desc.h": r'''
                struct esp_app_desc_t { const char* version; };
                inline const esp_app_desc_t* esp_app_get_description() {
                    static esp_app_desc_t desc{"test"};
                    return &desc;
                }
            ''',
            "board.h": r'''
                #pragma once
                #include <cstdint>
                #include <cstdlib>
                #include <memory>
                #include <string>
                struct AudioCodec { void SetOutputVolume(int) { std::abort(); } };
                struct Backlight { void SetBrightness(uint8_t, bool) { std::abort(); } };
                #include "camera.h"
                struct NetworkError {
                    std::string ToString() const { return "host-test network error"; }
                };
                template <typename T> using NetworkResult = std::expected<T, NetworkError>;
                class Http {
                public:
                    void SetTimeout(int value) { if (value != 8000) std::abort(); }
                    void SetHeader(const std::string& name, const std::string& value) {
                        if (name == "Authorization") authorization = value;
                    }
                    void SetContent(std::string value) { body = std::move(value); }
                    NetworkResult<void> Open(const std::string& method, const std::string& url) {
                        const bool tavily = url == "https://api.tavily.com/search" &&
                                            authorization == "Bearer tvly-host-test";
                        const bool firecrawl =
                            url == "https://api.firecrawl.dev/v2/search" &&
                            authorization == "Bearer fc-host-test" &&
                            body.find("\"origin\":\"xiaozhi-esp32\"") != std::string::npos;
                        if (method != "POST" || !(tavily || firecrawl) ||
                            body.find("tvly-host-test") != std::string::npos ||
                            body.find("fc-host-test") != std::string::npos ||
                            body.find("\"query\":\"sample\"") == std::string::npos) std::abort();
                        sample = firecrawl ? kFirecrawlSample : kTavilySample;
                        return {};
                    }
                    NetworkResult<int> Read(char* buffer, size_t size) {
                        if (read) return 0;
                        read = true;
                        if (sample.size() > size) std::abort();
                        std::memcpy(buffer, sample.data(), sample.size());
                        return sample.size();
                    }
                    NetworkResult<int> GetStatusCode() { return 200; }
                    void Close() {}
                private:
                    static constexpr std::string_view kTavilySample =
                        R"({"answer":"host Tavily result","results":[]})";
                    static constexpr std::string_view kFirecrawlSample =
                        R"({"success":true,"data":{"web":[{"title":"Host Firecrawl result",)"
                        R"("url":"https://example.com/","description":"host snippet"}]}})";
                    std::string_view sample;
                    bool read = false;
                    std::string authorization, body;
                };
                class NetworkInterface {
                public:
                    std::unique_ptr<Http> CreateHttp(int) { return std::make_unique<Http>(); }
                };
                struct HostCamera : Camera {
                    std::string legacy_url, legacy_token;
                    int captures = 0;
                    void SetExplainUrl(const std::string& url, const std::string& token) override {
                        legacy_url = url; legacy_token = token;
                    }
                    bool Capture() override { ++captures; return true; }
                    bool SetHMirror(bool) override { return true; }
                    bool SetVFlip(bool) override { return true; }
                    std::expected<std::string, std::string> Explain(const std::string& question) override {
                        return Explain(question, legacy_url, legacy_token);
                    }
                    std::expected<std::string, std::string> Explain(
                        const std::string& question, const std::string& url,
                        const std::string& token) override {
                        if (url == "https://fail.example/") {
                            return std::unexpected("Upload failed");
                        }
                        return url + "|" + token + "|" + question;
                    }
                };
                class Board {
                public:
                    static Board& GetInstance() { static Board board; return board; }
                    std::string GetDeviceStatusJson() { std::abort(); }
                    std::string GetSystemInfoJson() { std::abort(); }
                    AudioCodec* GetAudioCodec() { std::abort(); }
                    Backlight* GetBacklight() { return nullptr; }
                    NetworkInterface* GetNetwork() {
                        static NetworkInterface network;
                        return &network;
                    }
                    HostCamera* GetCamera() {
                        static HostCamera camera;
                        return &camera;
                    }
                };
            ''',
            "display.h": "",
            "lvgl_image.h": "",
            "lvgl_theme.h": "",
        }
        stubs.update(cls.extra_stubs)
        for name, contents in stubs.items():
            (build / name).parent.mkdir(parents=True, exist_ok=True)
            (build / name).write_text(textwrap.dedent(contents), encoding="utf-8")
        driver = build / "driver.cc"
        driver.write_text(textwrap.dedent(r'''
            #include "mcp_server.h"
            #include "mcp_tools.h"
            #include "press_to_talk_mcp_tool.h"
            #include "board.h"
            #include "nvs.h"
            int main(int argc, char** argv) {
                auto& server = McpServer::GetInstance();
                const std::string mode = argc > 2 ? argv[2] : "";
                PressToTalkMcpTool press_to_talk;
                if (mode != "empty" && mode != "user-only") {
                    press_to_talk.Initialize();
                    server.AddTool("test.error", "Return a tool error",
                        PropertyList({Property("message", kPropertyTypeString)}),
                        [](const PropertyList& args) -> ToolResult {
                            return std::unexpected(args["message"].value<std::string>());
                        });
                    server.AddTool("test.integer", "Return integer",
                        PropertyList({Property("value", kPropertyTypeInteger)}),
                        [](const PropertyList& args) -> ToolResult {
                            return args["value"].value<int>();
                        });
                    server.AddTool("test.bool", "Echo boolean",
                        PropertyList({Property("enabled", kPropertyTypeBoolean)}),
                        [](const PropertyList& args) -> ToolResult {
                            return args["enabled"].value<bool>() ? "true" : "false";
                        });
                    server.AddTool("test.number", "Return number",
                        PropertyList({Property("value", kPropertyTypeNumber, 0.5, -1.0, 1.0)}),
                        [](const PropertyList& args) -> ToolResult {
                            char text[32];
                            snprintf(text, sizeof(text), "%g", args["value"].value<double>());
                            return std::string(text);
                        });
                    server.AddTool("test.image", "Return image", PropertyList(),
                        [](const PropertyList&) -> ToolResult {
                            return new ImageContent("image/jpeg", "abc");
                        });
                    server.AddTool("test.captures", "Capture count", PropertyList(),
                        [](const PropertyList&) -> ToolResult {
                            return Board::GetInstance().GetCamera()->captures;
                        });
                    server.AddTool("self.camera.take_photo", "Take photo",
                        PropertyList({Property("question", kPropertyTypeString)}),
                        [](const PropertyList& args, const McpRequestContext& context) -> ToolResult {
                            auto camera = Board::GetInstance().GetCamera();
                            camera->Capture();
                            auto question = args["question"].value<std::string>();
                            auto value = context.vision
                                ? camera->Explain(question, context.vision->url, context.vision->token)
                                : camera->Explain(question);
                            if (!value) return std::unexpected(value.error());
                            return *value;
                        });
                }
                if (mode != "empty") {
                    server.AddUserOnlyTool("test.user", "User-only", PropertyList(),
                        [](const PropertyList&) -> ToolResult { return true; });
                }
                if (mode == "pages") {
                    for (int i = 0; i < 40; ++i) {
                        server.AddTool("page." + std::to_string(i), std::string(700, 'x'), PropertyList(),
                            [](const PropertyList&) -> ToolResult { return true; });
                    }
                }
                if (mode == "numbers") {
                    server.AddTool("test.sum_bounds", "Number bounded below by 0.1 + 0.2",
                        PropertyList({Property("value", kPropertyTypeNumber, 0.1 + 0.2, 1.0)}),
                        [](const PropertyList&) -> ToolResult { return true; });
                    // Mixed integer and floating-point literals.
                    server.AddTool("test.mixed", "Mixed literals",
                        PropertyList({Property("gain", kPropertyTypeNumber, 0.5, 0, 1),
                                      Property("lower", kPropertyTypeNumber, 0, 0.5)}),
                        [](const PropertyList&) -> ToolResult { return true; });
                }
                if (mode == "property-api") {
                    Property gain("gain", kPropertyTypeNumber, 0.0, 1.0);
                    if (!gain.has_range() || gain.number_min_value() != 0.0 ||
                        gain.number_max_value() != 1.0) return 1;
                    Property half("half", kPropertyTypeNumber, 0, 0.5);
                    if (!half.has_range() || half.number_max_value() != 0.5) return 2;
                    if (!gain.set_value(1) || gain.value<double>() != 1.0) return 3;
                    if (gain.set_value(2) || gain.value<double>() != 1.0) return 4;
                    if (!gain.set_value(0.25) || gain.value<double>() != 0.25) return 5;
                    Property integer("count", kPropertyTypeInteger, 0, 10);
                    if (!integer.has_range() || integer.max_value() != 10) return 6;
                    std::cout << "custom\t{\"property_api\":\"ok\"}\n";
                    return 0;
                }
                if (mode == "oversize") {
                    server.AddTool("oversize", std::string(9000, 'x'), PropertyList(),
                        [](const PropertyList&) -> ToolResult { return true; });
                }
                if (mode == "tavily" || mode == "tavily-boot" || mode == "firecrawl" ||
                    mode == "firecrawl-boot") {
                    if (mode == "tavily-boot") saved_tavily_key = "tvly-host-test";
                    if (mode == "firecrawl-boot") saved_firecrawl_key = "fc-host-test";
                    server.AddCommonTools();
                }
                McpServer::ResponseSender sender;
                if (argc > 1 && std::string(argv[1]) == "custom-sender") {
                    sender = [](const std::string& payload) {
                        std::cout << "custom\t" << payload << '\n';
                    };
                }
                std::string request;
                while (std::getline(std::cin, request)) {
                    if (request == ":set-key" || request == ":clear-key") {
                        if (McpTools::SaveTavilyApiKey(request == ":set-key" ? "tvly-host-test" : "") !=
                            ESP_OK) std::abort();
                    } else if (request == ":set-firecrawl-key" || request == ":clear-firecrawl-key") {
                        if (McpTools::SaveFirecrawlApiKey(
                                request == ":set-firecrawl-key" ? "fc-host-test" : "") != ESP_OK)
                            std::abort();
                    } else if (request == ":cjson-bool-true" || request == ":cjson-bool-false") {
                        cJSON* root = cJSON_CreateObject();
                        cJSON_AddStringToObject(root, "jsonrpc", "2.0");
                        cJSON_AddNumberToObject(root, "id",
                                                request == ":cjson-bool-true" ? 101 : 102);
                        cJSON_AddStringToObject(root, "method", "tools/call");
                        cJSON* params = cJSON_AddObjectToObject(root, "params");
                        cJSON_AddStringToObject(params, "name", "test.bool");
                        cJSON* arguments = cJSON_AddObjectToObject(params, "arguments");
                        cJSON_AddBoolToObject(arguments, "enabled",
                                              request == ":cjson-bool-true");
                        server.ParseMessage(root, sender);
                        cJSON_Delete(root);
                    } else {
                        server.ParseMessage(request, sender);
                    }
                    if (mode != "deferred") Application::GetInstance().Drain();
                }
                Application::GetInstance().Drain();
            }
        '''), encoding="utf-8")
        if cls.driver_source is not None:
            driver.write_text(cls.driver_source.read_text(encoding="utf-8"), encoding="utf-8")
        # Allow non-system installations without fetching dependencies in tests.
        cjson_flags = shlex.split(os.environ.get("MCP_CJSON_CFLAGS", "-I/usr/include/cjson"))
        libs = shlex.split(os.environ.get("MCP_CJSON_LIBS", "-lcjson -lmbedcrypto"))
        probe = subprocess.run(
            compiler + ["-std=c++23", *cjson_flags, "-x", "c++", "-", *libs,
                        "-o", str(build / "probe")],
            input="#include <expected>\n#include <cJSON.h>\n#include <mbedtls/base64.h>\n"
                  "int main() { std::expected<int, int> v; cJSON_Delete(cJSON_CreateObject()); "
                  "size_t n; return mbedtls_base64_encode(nullptr, 0, &n, nullptr, 0); }",
            text=True, capture_output=True,
        )
        if probe.returncode:
            raise unittest.SkipTest("requires C++23, cJSON and mbedTLS development headers: "
                                    + probe.stderr)
        cls.executable = build / "mcp_test"
        config_flags = ["-DCONFIG_SPIRAM=1"] if cls.use_spiram else []
        compiled = subprocess.run(
            compiler + ["-std=c++23", "-fno-exceptions", *cjson_flags, *config_flags,
                        *cls.extra_compile_flags,
                        *(f"-I{path}" for path in cls.extra_include_dirs),
                        f"-I{build}", f"-I{ROOT / 'main'}",
                        f"-I{ROOT / 'main/boards/common'}",
                        "-include", str(build / "platform.h"), str(driver),
                        str(ROOT / "main/mcp_server.cc"),
                        str(ROOT / "main/mcp_tools.cc"),
                        str(ROOT / "main/boards/common/press_to_talk_mcp_tool.cc"),
                        *(str(path) for path in cls.extra_sources),
                        *libs, "-o", str(cls.executable)],
            capture_output=True, text=True,
        )
        if compiled.returncode:
            raise RuntimeError("MCP host compile failed:\\n" + compiled.stderr)

    def responses(self, requests, custom_sender=True, mode="", expected_count=None):
        process = subprocess.run(
            [str(self.executable), "custom-sender" if custom_sender else "default", mode],
            input="".join((request if isinstance(request, str) else json.dumps(request)) + "\n"
                          for request in requests),
            text=True, encoding="utf-8", capture_output=True, check=True,
        )
        responses = []
        try:
            for line in process.stdout.splitlines():
                route, _, payload = line.partition("\t")
                self.assertEqual(route, "custom" if custom_sender else "default")
                response = json.loads(payload)
                result = response.get("result")
                if isinstance(result, dict) and "tools" in result:
                    # Measure the original UTF-8 page, including the JSON-RPC envelope.
                    self.assertLessEqual(len(payload.encode("utf-8")), 8000 if self.use_spiram else 4000)
                responses.append(response)
        except json.JSONDecodeError as error:
            self.fail(f"MCP response is not valid JSON: {process.stdout!r}: {error}")
        self.assertEqual(len(responses), len(requests) if expected_count is None else expected_count)
        return responses

    @staticmethod
    def call(request_id, name, arguments):
        return {"jsonrpc": "2.0", "id": request_id, "method": "tools/call",
                "params": {"name": name, "arguments": arguments}}

    def assert_error(self, response, request_id, code, message):
        self.assertEqual(response, {"jsonrpc": "2.0", "id": request_id,
                                    "error": {"code": code, "message": message}})

    @staticmethod
    def modern(request_id, method="tools/list", params=None, capabilities=None):
        return {"jsonrpc": "2.0", "id": request_id, "method": method, "params": {
            **(params or {}),
            "_meta": {
                "io.modelcontextprotocol/protocolVersion": "2026-07-28",
                "io.modelcontextprotocol/clientInfo": {"name": "host", "version": "1"},
                "io.modelcontextprotocol/clientCapabilities": capabilities or {},
            },
        }}

    @classmethod
    def photo(cls, request_id, vision=None):
        caps = {} if vision is None else {"extensions": {"me.xiaozhi/vision": vision}}
        return cls.modern(request_id, "tools/call",
                          {"name": "self.camera.take_photo", "arguments": {"question": "look"}},
                          caps)

    @staticmethod
    def legacy_init(url="https://legacy.example/", token="legacy-secret"):
        return {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "capabilities": {"vision": {"url": url, "token": token}}}}
