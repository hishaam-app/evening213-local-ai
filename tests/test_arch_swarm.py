import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

os.environ.setdefault("E213_NO_AUTOLOAD", "1")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))

import architecture  # noqa: E402
import core  # noqa: E402
import providers  # noqa: E402
import server  # noqa: E402
import subscription_server  # noqa: E402
from swarm import SwarmRuntime  # noqa: E402


MODELS_OK = {
    "ollama": {"connected": True, "models": [{"id": "qwen3:30b", "caps": ["tools"]}]},
    "anthropic": {"connected": True, "models": [{"id": "claude-opus-5-5", "caps": ["tools"]}]},
    "gemini": {"connected": True, "models": [{"id": "gemini-2.5-pro", "caps": ["tools"]}]},
    "openai": {"connected": True, "models": [{"id": "gpt-5", "caps": ["tools"]}]},
}
ACCOUNTS_OK = {
    "anthropic": {"connected": True},
    "gemini": {"connected": True},
    "openai": {"connected": True},
}


class TestArchitectureValidation(unittest.TestCase):
    def test_valid_nested_cloud_chief_sublead_local_workers(self):
        arch = {
            "id": "nested1", "name": "Chief + Sub-lead",
            "nodes": [
                {"id": "n1", "label": "Chief", "model": "anthropic:claude-opus-5-5", "x": 400, "y": 40},
                {"id": "n2", "label": "Backend", "model": "ollama:qwen3:30b", "x": 160, "y": 200},
                {"id": "n3", "label": "Sub-lead", "model": "openai:gpt-5", "x": 580, "y": 200},
                {"id": "n4", "label": "UI Worker", "model": "ollama:qwen3:30b", "x": 580, "y": 360},
            ],
            "edges": [{"from": "n1", "to": "n2"}, {"from": "n1", "to": "n3"}, {"from": "n3", "to": "n4"}],
        }
        v = architecture.validate_architecture(arch, MODELS_OK, ACCOUNTS_OK)
        self.assertTrue(v["valid"], v["errors"])
        self.assertEqual(v["root_id"], "n1")
        self.assertEqual(v["children_map"]["n3"], ["n4"])

    def test_cloud_models_can_lead_each_other_and_be_leaves(self):
        arch = {
            "id": "cc", "name": "Cloud chain",
            "nodes": [
                {"id": "n1", "label": "Chief", "model": "anthropic:claude-opus-5-5", "x": 300, "y": 50},
                {"id": "n2", "label": "Sub", "model": "openai:gpt-5", "x": 300, "y": 220},
                {"id": "n3", "label": "Researcher", "model": "gemini:gemini-2.5-pro", "x": 300, "y": 380},
            ],
            "edges": [{"from": "n1", "to": "n2"}, {"from": "n2", "to": "n3"}],
        }
        v = architecture.validate_architecture(arch, MODELS_OK, ACCOUNTS_OK)
        self.assertTrue(v["valid"], v["errors"])

    def test_hard_rule_rejects_local_model_leading_cloud(self):
        arch = {
            "id": "bad1", "name": "Local over cloud",
            "nodes": [
                {"id": "n1", "label": "Chief", "model": "anthropic:claude-opus-5-5", "x": 300, "y": 50},
                {"id": "n2", "label": "LocalLead", "model": "ollama:qwen3:30b", "x": 300, "y": 220},
                {"id": "n3", "label": "Sub", "model": "openai:gpt-5", "x": 300, "y": 380},
            ],
            "edges": [{"from": "n1", "to": "n2"}, {"from": "n2", "to": "n3"}],
        }
        v = architecture.validate_architecture(arch, MODELS_OK, ACCOUNTS_OK)
        self.assertFalse(v["valid"])
        self.assertIn("n3", v["node_errors"])
        self.assertIn("local model", v["node_errors"]["n3"].lower())
        self.assertNotIn("n2", v["node_errors"])  # local under cloud is fine

    def test_rejects_multiple_roots_cycles_and_disconnected_cloud(self):
        two_roots = {
            "id": "r2", "name": "Two Roots",
            "nodes": [
                {"id": "n1", "label": "A", "model": "ollama:qwen3:30b", "x": 100, "y": 50},
                {"id": "n2", "label": "B", "model": "ollama:qwen3:30b", "x": 400, "y": 50},
            ],
            "edges": [],
        }
        v2 = architecture.validate_architecture(two_roots, MODELS_OK, ACCOUNTS_OK)
        self.assertFalse(v2["valid"])
        self.assertTrue(any("one top node" in e.lower() for e in v2["errors"]))

        cyclic = {
            "id": "cyc", "name": "Cycle",
            "nodes": [
                {"id": "n1", "label": "A", "model": "ollama:qwen3:30b", "x": 100, "y": 50},
                {"id": "n2", "label": "B", "model": "ollama:qwen3:30b", "x": 400, "y": 50},
            ],
            "edges": [{"from": "n1", "to": "n2"}, {"from": "n2", "to": "n1"}],
        }
        vc = architecture.validate_architecture(cyclic, MODELS_OK, ACCOUNTS_OK)
        self.assertFalse(vc["valid"])

        disconn = {
            "id": "dc", "name": "No Key",
            "nodes": [
                {"id": "n1", "label": "Chief", "model": "anthropic:claude-opus-5-5", "x": 100, "y": 50},
                {"id": "n2", "label": "Worker", "model": "ollama:qwen3:30b", "x": 100, "y": 200},
            ],
            "edges": [{"from": "n1", "to": "n2"}],
        }
        vd = architecture.validate_architecture(disconn, MODELS_OK, {"anthropic": {"connected": False}, "gemini": {"connected": False}, "openai": {"connected": False}})
        self.assertFalse(vd["valid"])
        self.assertIn("n1", vd["node_errors"])

    def test_gemini_lead_valid_and_gemini_worker_under_cloud_valid(self):
        good = {
            "id": "gem_ok", "name": "Gemini Lead",
            "nodes": [
                {"id": "n1", "label": "Chief", "model": "gemini:gemini-2.5-pro", "x": 300, "y": 40},
                {"id": "n2", "label": "Worker", "model": "ollama:qwen3:30b", "x": 300, "y": 200},
            ],
            "edges": [{"from": "n1", "to": "n2"}],
        }
        vg = architecture.validate_architecture(good, MODELS_OK, ACCOUNTS_OK)
        self.assertTrue(vg["valid"], vg["errors"])

        leaf = {
            "id": "gem_leaf", "name": "Gemini Leaf",
            "nodes": [
                {"id": "n1", "label": "Chief", "model": "anthropic:claude-opus-5-5", "x": 300, "y": 40},
                {"id": "n2", "label": "Sub", "model": "gemini:gemini-2.5-pro", "x": 300, "y": 200},
            ],
            "edges": [{"from": "n1", "to": "n2"}],
        }
        vl = architecture.validate_architecture(leaf, MODELS_OK, ACCOUNTS_OK)
        self.assertTrue(vl["valid"], vl["errors"])

        local_root = {
            "id": "loc_root", "name": "Local over Gemini",
            "nodes": [
                {"id": "n1", "label": "Boss", "model": "ollama:qwen3:30b", "x": 300, "y": 40},
                {"id": "n2", "label": "Sub", "model": "gemini:gemini-2.5-pro", "x": 300, "y": 200},
            ],
            "edges": [{"from": "n1", "to": "n2"}],
        }
        vb = architecture.validate_architecture(local_root, MODELS_OK, ACCOUNTS_OK)
        self.assertFalse(vb["valid"])
        self.assertIn("n2", vb["node_errors"])
        self.assertIn("gemini", vb["node_errors"]["n2"].lower())

class MockProvider:
    def __init__(self, handler):
        self.handler = handler
        self.seen_tools = {}

    def models(self):
        return [{"id": "mock", "caps": ["tools"]}]

    def stream(self, model, system, messages, tools, opts, cancel, on_abort):
        self.seen_tools[model] = [t["name"] for t in (tools or [])]
        for ev in self.handler(model, system, messages, tools):
            yield ev


class TestRecursiveDelegationAndWatchdog(unittest.TestCase):
    def test_recursive_three_tier_delegation_and_tool_scoping(self):
        with tempfile.TemporaryDirectory() as td:
            orig_data, orig_sess, orig_arch, orig_sw = core.DATA_DIR, core.SESSIONS_DIR, core.ARCH_DIR, core.SWARM_DIR
            try:
                base = Path(td)
                core.DATA_DIR = base
                core.SESSIONS_DIR = base / "sessions"
                core.ARCH_DIR = base / "architectures"
                core.SWARM_DIR = base / "swarm"

                app = core.App()
                app.settings["permissions"] = "auto_all"
                app.settings["workspace"] = str(base / "ws")
                app.accounts = lambda: ACCOUNTS_OK
                app.models = lambda: MODELS_OK

                # Scripted 3-tier execution: Claude Chief -> ChatGPT Sub-lead -> Ollama Leaf Worker
                def run_script(model, system, messages, tools):
                    has_tool_res = any(m["role"] == "tool" for m in messages)
                    if model == "claude-opus-5-5":
                        if not has_tool_res:
                            yield "tool_call", {"id": "c1", "name": "delegate", "args": {"tasks": [{"name": "Sub-lead", "task": "Build hello.txt"}]}}
                            yield "done", {"tokens": 10, "tps": 50.0}
                        else:
                            yield "text", "Chief done: sub-lead reported success."
                            yield "done", {"tokens": 10, "tps": 50.0}
                    elif model == "gpt-5":
                        if not has_tool_res:
                            # First test invalid name rejection AND valid delegation in sequence
                            yield "tool_call", {"id": "c2", "name": "delegate", "args": {"tasks": [{"name": "UnknownGhost", "task": "Nope"}]}}
                            yield "tool_call", {"id": "c3", "name": "delegate", "args": {"tasks": [{"name": "Leaf", "task": "Create hello.txt"}]}}
                            yield "done", {"tokens": 10, "tps": 50.0}
                        else:
                            yield "text", "Sub-lead verified Leaf output."
                            yield "done", {"tokens": 10, "tps": 50.0}
                    else:
                        yield "text", "Leaf created hello.txt locally."
                        yield "done", {"tokens": 10, "tps": 50.0}

                mp = MockProvider(run_script)
                app.providers = {"ollama": mp, "anthropic": mp, "gemini": mp, "openai": mp}

                arch = {
                    "id": "tree3", "name": "3-Tier",
                    "nodes": [
                        {"id": "n_chief", "label": "Chief", "model": "anthropic:claude-opus-5-5", "x": 300, "y": 40},
                        {"id": "n_sub", "label": "Sub-lead", "model": "openai:gpt-5", "x": 300, "y": 200},
                        {"id": "n_leaf", "label": "Leaf", "model": "ollama:qwen3:30b", "x": 300, "y": 360},
                    ],
                    "edges": [{"from": "n_chief", "to": "n_sub"}, {"from": "n_sub", "to": "n_leaf"}],
                }
                app.save_architecture(arch)
                app.save_settings({"mode": "custom", "architecture": "tree3"})

                app._run_main("Build hello.txt", [])

                # Cloud nodes never receive run_command; local leaf worker DOES receive run_command!
                self.assertNotIn("run_command", mp.seen_tools["claude-opus-5-5"])
                self.assertIn("write_file", mp.seen_tools["claude-opus-5-5"])
                self.assertIn("delegate", mp.seen_tools["claude-opus-5-5"])
                self.assertNotIn("run_command", mp.seen_tools["gpt-5"])
                self.assertIn("delegate", mp.seen_tools["gpt-5"])
                self.assertIn("run_command", mp.seen_tools["qwen3:30b"])

                # Child agents stored under node_id with parent links and completed Task Leases
                self.assertIn("n_sub", app.session.agents)
                self.assertIn("n_leaf", app.session.agents)
                self.assertEqual(app.session.agents["n_leaf"].parent, "n_sub")

                snap = app.swarm_snapshot()
                self.assertEqual(len(snap["leases"]), 2)
                self.assertTrue(all(l["state"] == "done" for l in snap["leases"]))
                self.assertGreaterEqual(snap["summary"]["head"], 4)
            finally:
                core.DATA_DIR, core.SESSIONS_DIR, core.ARCH_DIR, core.SWARM_DIR = orig_data, orig_sess, orig_arch, orig_sw

    def test_swarm_watchdog_detectors_and_nudges(self):
        with tempfile.TemporaryDirectory() as td:
            sw = SwarmRuntime(td, "sess1", config={"zombie_timeout_s": 20, "thrash_repeat": 3, "mention_timeout_s": 10, "auto_nudge": True})
            sw.register_agent("main", "Chief", "orchestrator", "anthropic:claude-opus-5-5", status="working")
            sw.register_agent("w1", "Zombie", "worker", "ollama:qwen3:30b", parent="main", status="working")
            sw.register_agent("w2", "Looping", "worker", "ollama:qwen3:30b", parent="main", status="working")
            sw.register_agent("w3", "Quota", "worker", "openai:gpt-5", parent="main", status="working")
            sw.register_agent("w4", "DeadA", "worker", "ollama:qwen3:30b", parent="main", status="working")
            sw.register_agent("w5", "DeadB", "worker", "ollama:qwen3:30b", parent="main", status="working")

            now = time.time() + 100
            sw.agents["main"]["last_heartbeat"] = now
            sw.agents["w1"]["last_heartbeat"] = now - 40
            sw.agents["w1"]["last_activity"] = now - 40
            sw.agents["w2"]["last_heartbeat"] = now
            for i in range(3):
                sw.heartbeat("w2", tool="run_command", target="pytest", args={"cmd": "pytest"}, outcome="error", now=now - 5 + i)
            sw.record_failure("w3", "HTTP 429 rate limit exceeded", now=now)
            sw.set_waiting_on("w4", ["w5"])
            sw.set_waiting_on("w5", ["w4"])
            sw.agents["w4"]["last_heartbeat"] = now
            sw.agents["w5"]["last_heartbeat"] = now

            res = sw.scan(now=now)
            kinds = {i["kind"] for i in sw.incidents if i["status"] != "resolved"}
            self.assertIn("zombie", kinds)
            self.assertIn("thrashing", kinds)
            self.assertIn("quota", kinds)
            self.assertIn("deadlock", kinds)
            self.assertTrue(len(res["cycles"]) >= 1)
            # Verify auto-nudge was queued for thrashing/zombie worker
            self.assertTrue(len(sw.pop_nudges("w2")) >= 1)

            # Verify @mention on Swarm Board routes directly into active peer's inbox
            sw.post("w2", "@Zombie check config.json", agent_name="Looping")
            inbox = sw.pop_nudges("w1")
            self.assertTrue(any("check config.json" in m for m in inbox))

            # Verify purely factual telemetry (no synthetic percentage health_score)
            snap = sw.snapshot()
            self.assertTrue(all("health_score" not in m for m in snap["members"]))
            self.assertGreaterEqual(next(m["tool_calls"] for m in snap["members"] if m["id"] == "w2"), 3)

    def test_nudge_wakes_real_idle_agent(self):
        with tempfile.TemporaryDirectory() as td:
            orig_data, orig_sess, orig_arch, orig_sw = core.DATA_DIR, core.SESSIONS_DIR, core.ARCH_DIR, core.SWARM_DIR
            try:
                base = Path(td)
                core.DATA_DIR = base
                core.SESSIONS_DIR = base / "sessions"
                core.ARCH_DIR = base / "architectures"
                core.SWARM_DIR = base / "swarm"

                app = core.App()
                app.settings["permissions"] = "auto_all"
                app.settings["workspace"] = str(base / "ws")
                ran = []

                def script(model, system, messages, tools):
                    ran.append(messages[-1]["content"])
                    yield "text", "Woke up and verified files."
                    yield "done", {"tokens": 12, "tps": 42.0}

                mp = MockProvider(script)
                app.providers = {"ollama": mp, "anthropic": mp, "gemini": mp, "openai": mp}
                out = app.nudge_agent("main", "Check workspace now")
                self.assertEqual(out["mode"], "woken")
                if app.thread:
                    app.thread.join(5)
                self.assertEqual(ran, ["Check workspace now"])
                snap = app.swarm_snapshot()
                main_rec = next(m for m in snap["members"] if m["id"] == "main")
                self.assertEqual(main_rec["tokens"], 12)
                self.assertEqual(main_rec["tps"], 42.0)
            finally:
                core.DATA_DIR, core.SESSIONS_DIR, core.ARCH_DIR, core.SWARM_DIR = orig_data, orig_sess, orig_arch, orig_sw

    def test_http_api_architectures_and_swarm_routes(self):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            def req(path, body=None):
                headers = {"X-Token": server.TOKEN}
                data = None
                if body is not None:
                    headers["Content-Type"] = "application/json"
                    data = json.dumps(body).encode()
                r = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, headers=headers)
                with urllib.request.urlopen(r, timeout=5) as resp:
                    return resp.status, json.loads(resp.read().decode())

            code, st = req("/api/state")
            self.assertEqual(code, 200)
            self.assertEqual(st["app"], "evening213 local")
            self.assertIn("architectures", st)
            self.assertIn("swarm_summary", st)
            self.assertIn("model_load", st)

            code, mstat = req("/api/model/status")
            self.assertEqual(code, 200)
            self.assertIn("state", mstat)

            # Reject a local model leading a cloud model via POST /api/architectures/save
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                req("/api/architectures/save", {
                    "id": "bad_http", "name": "Bad",
                    "nodes": [{"id": "n1", "label": "LocalBoss", "model": "ollama:qwen3:30b", "x": 100, "y": 50},
                              {"id": "n2", "label": "Claude", "model": "anthropic:claude-opus-5-5", "x": 100, "y": 200}],
                    "edges": [{"from": "n1", "to": "n2"}],
                })
            self.assertEqual(ctx.exception.code, 400)

            code, sw = req("/api/swarm/post", {"text": "@all smoke check"})
            self.assertEqual(code, 200)
            self.assertTrue(sw["ok"])
            code, sc = req("/api/swarm/scan", {})
            self.assertEqual(code, 200)
            self.assertTrue(sc["ok"])
        finally:
            srv.shutdown()
            srv.server_close()


class TestLocalModelLoadingLock(unittest.TestCase):
    def _make_isolated_app(self, td):
        base = Path(td)
        core.DATA_DIR = base
        core.SESSIONS_DIR = base / "sessions"
        core.ARCH_DIR = base / "architectures"
        core.SWARM_DIR = base / "swarm"
        return core.App(autoload=False)

    def test_preload_blocks_send_cancels_stale_and_kill_unloads(self):
        with tempfile.TemporaryDirectory() as td:
            orig = (core.DATA_DIR, core.SESSIONS_DIR, core.ARCH_DIR, core.SWARM_DIR)
            try:
                app = self._make_isolated_app(td)
                gate_a = threading.Event()
                gate_b = threading.Event()
                preloads = []
                cancelled_models = []

                class FakeOllama(providers.Ollama):
                    def __init__(self):
                        super().__init__()
                        self.loaded = set()

                    def running_models(self, timeout=3):
                        return list(self.loaded)

                    def is_loaded(self, model, timeout=3):
                        return model in self.loaded

                    def preload(self, model, num_ctx=16384, cancel=None, on_abort=None):
                        preloads.append((model, num_ctx))
                        gate = gate_a if model == "model-a" else gate_b
                        while not gate.wait(0.02):
                            if cancel is not None and cancel.is_set():
                                cancelled_models.append(model)
                                raise providers.Cancelled()
                        if cancel is not None and cancel.is_set():
                            cancelled_models.append(model)
                            raise providers.Cancelled()
                        self.loaded.add(model)
                        return {"done": True}

                    def unload_all(self):
                        self.loaded.clear()

                fake = FakeOllama()
                app.ollama = fake
                app.providers["ollama"] = fake

                # Switch to model-a -> immediately enters loading and blocks send
                app.save_settings({"model": "ollama:model-a", "num_ctx": 8192})
                self.assertEqual(app.model_load_status()["state"], "loading")
                ok, reason, _ = app.send_checked("hello", [])
                self.assertFalse(ok)
                self.assertEqual(reason, "model_loading")

                # Switch to model-b while model-a is still loading -> cancels stale model-a preload
                app.save_settings({"model": "ollama:model-b"})
                deadline = time.time() + 2.0
                while "model-a" not in cancelled_models and time.time() < deadline:
                    time.sleep(0.02)
                self.assertIn("model-a", cancelled_models)
                self.assertEqual(app.model_load_status()["model"], "ollama:model-b")
                self.assertEqual(app.model_load_status()["state"], "loading")

                # Finish model-b preload -> transitions to ready with num_ctx=8192
                gate_b.set()
                deadline = time.time() + 2.0
                while app.model_load_status()["state"] != "ready" and time.time() < deadline:
                    time.sleep(0.02)
                self.assertEqual(app.model_load_status()["state"], "ready")
                self.assertIn(("model-b", 8192), preloads)

                # Verify model_load SSE events recorded on bus (and NOT persisted into session.events)
                bus_ml = [e for e in app.bus.events if e["type"] == "model_load"]
                self.assertTrue(any(e["state"] == "loading" and e["model"] == "ollama:model-b" for e in bus_ml))
                self.assertTrue(any(e["state"] == "ready" and e["model"] == "ollama:model-b" for e in bus_ml))
                self.assertFalse(any(e["type"] == "model_load" for e in app.session.events))

                # KILL (hard=True) sets local state to unloaded and blocks send again
                app.stop(hard=True)
                self.assertEqual(app.model_load_status()["state"], "unloaded")
                ok2, reason2, _ = app.send_checked("after kill", [])
                self.assertFalse(ok2)
                self.assertEqual(reason2, "model_unloaded")

                # Switching to a cloud model immediately unlocks local loading lock
                app.save_settings({"model": "anthropic:claude-opus-5-5"})
                self.assertTrue(app.model_load_status()["ready"])
                self.assertFalse(app.model_load_status()["local"])
                ok3, _, _ = app.send_check()
                self.assertTrue(ok3)
            finally:
                core.DATA_DIR, core.SESSIONS_DIR, core.ARCH_DIR, core.SWARM_DIR = orig

    def test_http_send_409_when_local_unloaded_and_model_load_endpoint(self):
        orig_app = server.APP
        with tempfile.TemporaryDirectory() as td:
            orig_dirs = (core.DATA_DIR, core.SESSIONS_DIR, core.ARCH_DIR, core.SWARM_DIR)
            srv = None
            try:
                app = self._make_isolated_app(td)
                app.ollama.is_loaded = lambda m, timeout=3: False
                app.ollama.preload = lambda m, num_ctx=16384, cancel=None, on_abort=None: {"done": True}
                app.settings["model"] = "ollama:test-local:7b"
                app.model_load.update(model="ollama:test-local:7b", state="unloaded", local=True)
                server.APP = app

                srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
                port = srv.server_address[1]
                threading.Thread(target=srv.serve_forever, daemon=True).start()

                def req(path, body=None):
                    headers = {"X-Token": server.TOKEN}
                    data = None
                    if body is not None:
                        headers["Content-Type"] = "application/json"
                        data = json.dumps(body).encode()
                    r = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, headers=headers)
                    with urllib.request.urlopen(r, timeout=5) as resp:
                        return resp.status, json.loads(resp.read().decode())

                # /api/send must reject with 409 when local model is unloaded
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    req("/api/send", {"text": "hi"})
                self.assertEqual(ctx.exception.code, 409)
                err_body = json.loads(ctx.exception.read().decode())
                self.assertEqual(err_body["reason"], "model_unloaded")

                # /api/model/load triggers preload and transitions to ready
                code, res = req("/api/model/load", {"force": True})
                self.assertEqual(code, 200)
                self.assertTrue(res["ok"])
                deadline = time.time() + 2.0
                while time.time() < deadline:
                    _, st = req("/api/model/status")
                    if st["state"] == "ready":
                        break
                    time.sleep(0.02)
                self.assertEqual(st["state"], "ready")
                self.assertTrue(st["ready"])
            finally:
                if srv is not None:
                    srv.shutdown()
                    srv.server_close()
                server.APP = orig_app
                core.DATA_DIR, core.SESSIONS_DIR, core.ARCH_DIR, core.SWARM_DIR = orig_dirs


class TestToolTagParserAndSubscriptionBridge(unittest.TestCase):
    def test_streaming_tool_tag_parser_char_by_char_and_malformed(self):
        p = providers.ToolTagParser()
        sample = (
            'Checking workspace <not_a_tag> first.\n'
            '<e213_tool_call>{"name": "list_dir", "arguments": {"path": "."}}</e213_tool_call>'
            ' And reading:\n'
            '<e213_tool_call>{"name": "read_file", "arguments": {"path": "a.txt"}}</e213_tool_call>'
            ' Done.'
        )
        events = []
        for ch in sample:
            events.extend(p.feed(ch))
        events.extend(p.flush())

        text = "".join(v for k, v in events if k == "text")
        calls = [v for k, v in events if k == "tool_call"]
        self.assertNotIn("<e213_tool_call>", text)
        self.assertIn("<not_a_tag>", text)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0]["name"], "list_dir")
        self.assertEqual(calls[0]["args"], {"path": "."})
        self.assertEqual(calls[1]["name"], "read_file")
        self.assertEqual(calls[1]["args"], {"path": "a.txt"})

        # Malformed JSON preserves tool name and marks _invalid_json
        p2 = providers.ToolTagParser()
        evs2 = p2.feed('<e213_tool_call>{"name": "edit_file", "arguments": {bad}</e213_tool_call>') + p2.flush()
        calls2 = [v for k, v in evs2 if k == "tool_call"]
        self.assertEqual(len(calls2), 1)
        self.assertEqual(calls2[0]["name"], "edit_file")
        self.assertIn("_invalid_json", calls2[0]["args"])

    def test_cli_stream_parsers_claude_gemini_codex(self):
        st_c = {}
        evs_c = []
        for ln in (
            '{"type":"stream_event","event":{"type":"content_block_delta","delta":{"type":"thinking_delta","thinking":"plan"}}}',
            '{"type":"stream_event","event":{"type":"content_block_delta","delta":{"type":"text_delta","text":"hi"}}}',
            '{"type":"result","is_error":false,"usage":{"input_tokens":5,"output_tokens":2}}',
        ):
            evs_c.extend(subscription_server.parse_claude_stream_line(ln, st_c))
        self.assertIn(("thinking", "plan"), evs_c)
        self.assertIn(("text", "hi"), evs_c)
        self.assertTrue(any(k == "usage" and v["completion_tokens"] == 2 for k, v in evs_c))

        st_g = {}
        evs_g = []
        for ln in (
            '{"type":"message","role":"user","content":"echo"}',
            '{"type":"message","role":"assistant","content":"hel","delta":true}',
            '{"type":"message","role":"assistant","content":"lo","delta":true}',
            '{"type":"result","status":"success","stats":{"input_tokens":10,"output_tokens":4}}',
        ):
            evs_g.extend(subscription_server.parse_gemini_stream_line(ln, st_g))
        self.assertEqual("".join(v for k, v in evs_g if k == "text"), "hello")

        st_o = {}
        evs_o = []
        for ln in (
            '{"type":"item.updated","item":{"id":"r1","type":"reasoning","text":"think"}}',
            '{"type":"item.updated","item":{"id":"m1","type":"agent_message","text":"Hel"}}',
            '{"type":"item.completed","item":{"id":"m1","type":"agent_message","text":"Hello!"}}',
            '{"type":"turn.completed","usage":{"input_tokens":7,"output_tokens":3}}',
        ):
            evs_o.extend(subscription_server.parse_codex_stream_line(ln, st_o))
        self.assertEqual("".join(v for k, v in evs_o if k == "thinking"), "think")
        self.assertEqual("".join(v for k, v in evs_o if k == "text"), "Hello!")

    def test_subscription_server_auth_models_and_streaming_tool_calls(self):
        with tempfile.TemporaryDirectory() as td:
            bridge = subscription_server.SubscriptionBridge(data_dir=td, token="secret-test-token")
            bridge.status = lambda prov, force=False: {"installed": True, "logged_in": True, "detail": "ok"}

            def fake_stream_cli(provider, model, system, prompt, think=True, images=None, cancel=None, on_proc=None):
                yield "thinking", "Checking files"
                yield "text", 'Let me list.<e213_tool_call>{"name": "list_dir", "arguments": {"path": "."}}</e213_tool_call>'
                yield "usage", {"prompt_tokens": 11, "completion_tokens": 9}

            bridge.stream_cli = fake_stream_cli
            base = bridge.start()
            try:
                # 1. Unauthenticated request must be rejected with 401
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(f"{base}/v1/models", timeout=5)
                self.assertEqual(ctx.exception.code, 401)

                # 2. Bearer token works on /v1/models
                req = urllib.request.Request(f"{base}/v1/models?provider=anthropic", headers={"Authorization": "Bearer secret-test-token"})
                with urllib.request.urlopen(req, timeout=5) as r:
                    mdata = json.loads(r.read().decode())
                self.assertEqual(mdata["object"], "list")
                self.assertTrue(any(d["provider"] == "anthropic" for d in mdata["data"]))

                # 3. X-Token works on non-streaming /v1/chat/completions
                req2 = urllib.request.Request(
                    f"{base}/v1/chat/completions",
                    data=json.dumps({"model": "gemini:gemini-2.5-pro", "messages": [{"role": "user", "content": "hi"}], "stream": False}).encode(),
                    headers={"X-Token": "secret-test-token", "Content-Type": "application/json"},
                )
                with urllib.request.urlopen(req2, timeout=5) as r:
                    cdata = json.loads(r.read().decode())
                self.assertIn("Let me list.", cdata["choices"][0]["message"]["content"])

                # 4. SubscriptionClient streams SSE and parses <e213_tool_call> cleanly
                client = providers.SubscriptionClient("anthropic", bridge)
                cancel = threading.Event()
                evs = list(client.stream(
                    "claude-opus-5-5",
                    "System prompt",
                    [{"role": "user", "content": "list files"}],
                    [{"name": "list_dir", "description": "List", "parameters": {"type": "object"}}],
                    {"think": True},
                    cancel,
                    lambda fn: None,
                ))
                self.assertIn(("thinking", "Checking files"), evs)
                self.assertEqual("".join(v for k, v in evs if k == "text"), "Let me list.")
                tcalls = [v for k, v in evs if k == "tool_call"]
                self.assertEqual(len(tcalls), 1)
                self.assertEqual(tcalls[0]["name"], "list_dir")
                self.assertTrue(any(k == "done" and v["tokens"] == 9 for k, v in evs))
            finally:
                bridge.shutdown()


if __name__ == "__main__":
    unittest.main()


class TestBrowserLogin(unittest.TestCase):
    def test_headless_login_captures_url_and_refreshes_on_exit(self):
        tmp = tempfile.mkdtemp()
        fake = Path(tmp) / "fake_login.py"
        fake.write_text(
            "import sys\n"
            "print('Opening browser to sign in...', flush=True)\n"
            "print('If the browser did not open, visit: https://example.test/oauth/authorize?x=1', flush=True)\n"
            "sys.exit(0)\n",
            encoding="utf-8",
        )
        changes = []
        bridge = subscription_server.SubscriptionBridge(data_dir=tmp, on_change=lambda: changes.append(1))
        bridge.discover = lambda prov: {"argv": [sys.executable, str(fake)], "display": str(fake)}
        orig_check = subscription_server.check_cli_auth
        orig_open = subscription_server.webbrowser.open
        opened = []
        subscription_server.check_cli_auth = lambda prov, **kw: {"installed": True, "logged_in": True, "detail": "ok"}
        subscription_server.webbrowser.open = lambda url: opened.append(url)
        try:
            res = bridge.launch_login("openai")
            self.assertTrue(res["ok"])
            self.assertEqual(res["auth_url"], "https://example.test/oauth/authorize?x=1")
            deadline = time.time() + 5
            while bridge.login_state("openai").get("login_active") and time.time() < deadline:
                time.sleep(0.05)
            st = bridge.login_state("openai")
            self.assertFalse(st["login_active"])
            self.assertEqual(st["login_error"], "")
            self.assertTrue(changes)
            self.assertEqual(opened, [])  # CLI opens the browser itself; no duplicate tab
        finally:
            subscription_server.check_cli_auth = orig_check
            subscription_server.webbrowser.open = orig_open
            bridge.kill_all()


class _AppFixture:
    def setUp(self):
        self.td = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.orig = (core.DATA_DIR, core.SESSIONS_DIR, core.ARCH_DIR, core.SWARM_DIR)
        base = Path(self.td.name)
        core.DATA_DIR, core.SESSIONS_DIR = base, base / "sessions"
        core.ARCH_DIR, core.SWARM_DIR = base / "architectures", base / "swarm"
        self.app = core.App(autoload=False)
        self.app.settings.update({"permissions": "auto_all", "workspace": str(base / "ws"), "mode": "solo",
                                  "model": "anthropic:mock"})
        self.app.accounts = lambda: ACCOUNTS_OK
        self.app.models = lambda: MODELS_OK

    def tearDown(self):
        (core.DATA_DIR, core.SESSIONS_DIR, core.ARCH_DIR, core.SWARM_DIR) = self.orig
        self.td.cleanup()

    def _events(self, type_):
        return [e for e in self.app.bus.events if e["type"] == type_]


    def _hanging_provider(self, hang_times):
        calls = {"n": 0}

        class Hanger:
            def models(self):
                return [{"id": "mock", "caps": ["tools"]}]

            def stream(self, model, system, messages, tools, opts, cancel, on_abort):
                calls["n"] += 1
                if calls["n"] <= hang_times:
                    aborted = threading.Event()
                    on_abort(aborted.set)
                    yield "thinking", "let me think"
                    if not aborted.wait(10):
                        raise AssertionError("hang was never aborted")
                    raise OSError("connection closed by abort")
                yield "text", "finished after restart"
                yield "done", {"tokens": 3, "tps": 10.0}
        return Hanger(), calls

    def _run_with_hang_checker(self):
        stop = threading.Event()

        def checker():
            while not stop.wait(0.05):
                for live in list(self.app._live.values()):
                    live["last"] -= 1000  # pretend the stream went silent long ago
                self.app._check_hangs()
        th = threading.Thread(target=checker, daemon=True)
        th.start()
        try:
            self.app._run_main("do it", [])
        finally:
            stop.set()
            th.join(1)


class TestHangFixNudgeAndStop(_AppFixture, unittest.TestCase):
    def test_hung_stream_is_restarted_automatically(self):
        prov, calls = self._hanging_provider(hang_times=1)
        self.app.providers["anthropic"] = prov
        self._run_with_hang_checker()
        self.assertEqual(calls["n"], 2)
        self.assertEqual(self.app.session.agents["main"].status, "done")
        self.assertEqual(self._events("nudge_fx"), [])  # the lead has no orchestrator above it: never whipped
        self.assertTrue(any("restarted automatically" in e.get("text", "") for e in self._events("note")))

    def test_repeated_hang_terminates_with_shot(self):
        prov, calls = self._hanging_provider(hang_times=99)
        self.app.providers["anthropic"] = prov
        self._run_with_hang_checker()
        self.assertEqual(calls["n"], core.MAX_HANG_RETRIES + 1)
        self.assertEqual(self.app.session.agents["main"].status, "error")
        self.assertTrue(any("terminated" in e.get("text", "") for e in self._events("error")))

    def test_stop_releases_busy_even_if_provider_ignores_cancel(self):
        release = threading.Event()

        class Stubborn:
            def models(self):
                return [{"id": "mock", "caps": ["tools"]}]

            def stream(self, model, system, messages, tools, opts, cancel, on_abort):
                release.wait(30)  # blocking read that ignores cancel and abort
                yield "text", "late"
                yield "done", {"tokens": 1, "tps": 1.0}

        self.app.providers["anthropic"] = Stubborn()
        orig = core.STOP_RELEASE_S
        core.STOP_RELEASE_S = 0.3
        try:
            ok, _, _ = self.app.send_checked("hello", [])
            self.assertTrue(ok)
            time.sleep(0.2)
            mark = len(self.app.bus.events)
            self.app.stop()
            released = lambda: any(e["type"] == "busy" and e["busy"] is False for e in list(self.app.bus.events)[mark:])
            deadline = time.time() + 3
            while not released() and time.time() < deadline:
                time.sleep(0.05)
            self.assertTrue(released())
            self.assertFalse(self.app.busy)
            # a new message can be sent right away; the zombie never resumes it
            self.app.providers["anthropic"] = MockProvider(lambda *a: iter([("text", "fresh"), ("done", {"tokens": 1, "tps": 1})]))
            ok2, reason, _ = self.app.send_checked("again", [])
            self.assertTrue(ok2, reason)
            self.app.thread.join(5)
        finally:
            release.set()
            core.STOP_RELEASE_S = orig

    def test_delegate_report_includes_chain_of_thought_when_enabled(self):
        def script(model, system, messages, tools):
            if any(m["role"] == "tool" for m in messages):
                yield "text", "lead done"
            elif tools and any(t["name"] == "delegate" for t in tools):
                yield "tool_call", {"id": "d1", "name": "delegate", "args": {"tasks": [{"name": "Coder", "task": "write x"}]}}
            else:
                yield "thinking", "I assume the file lives in C:/tmp, verify later."
                yield "text", "wrote x"
            yield "done", {"tokens": 2, "tps": 5.0}
        self.app.providers = {p: MockProvider(script) for p in ("ollama", "anthropic", "gemini", "openai")}
        self.app.settings.update({"mode": "orchestrate", "worker_model": "ollama:qwen3:30b"})
        self.app._run_main("build", [])
        tool_msgs = [m for m in self.app.session.agents["main"].messages if m["role"] == "tool"]
        self.assertIn("Chain of thought of 'Coder'", tool_msgs[0]["content"])
        self.assertIn("C:/tmp", tool_msgs[0]["content"])

        self.app.settings["share_thinking"] = False
        self.app.new_session()
        self.app._run_main("build", [])
        tool_msgs = [m for m in self.app.session.agents["main"].messages if m["role"] == "tool"]
        self.assertNotIn("Chain of thought", tool_msgs[0]["content"])


class TestParallelChats(_AppFixture, unittest.TestCase):
    def test_new_chat_while_another_keeps_running(self):
        gate = threading.Event()

        class Slow:
            def models(self):
                return [{"id": "mock", "caps": ["tools"]}]

            def stream(self, model, system, messages, tools, opts, cancel, on_abort):
                gate.wait(10)
                yield "text", "first chat finished"
                yield "done", {"tokens": 1, "tps": 1.0}

        self.app.providers["anthropic"] = Slow()
        ok, _, _ = self.app.send_checked("long task", [])
        self.assertTrue(ok)
        first = self.app.session.id
        time.sleep(0.2)
        self.app.new_session()                       # no stop: the first chat moves to the background
        self.assertNotEqual(self.app.session.id, first)
        self.assertFalse(self.app.busy)
        self.assertIn(first, self.app.running_sessions())
        mark = len(self.app.bus.events)
        self.app.providers["anthropic"] = MockProvider(lambda *a: iter([("text", "second"), ("done", {"tokens": 1, "tps": 1})]))
        ok2, reason, _ = self.app.send_checked("quick question", [])
        self.assertTrue(ok2, reason)
        self.app.thread.join(5)
        gate.set()
        deadline = time.time() + 5
        while first in self.app.running_sessions() and time.time() < deadline:
            time.sleep(0.05)
        self.assertNotIn(first, self.app.running_sessions())
        # the background chat never wrote into the chat on screen
        live = list(self.app.bus.events)[mark:]
        self.assertFalse(any("first chat" in str(e.get("text", "")) for e in live))
        # and its answer is there when the user opens it again
        self.app.open_session(first)
        self.assertEqual(self.app.session.id, first)
        replay = self.app.bus.events[self.app.bus.reset_index:]
        self.assertTrue(any("first chat finished" in str(e.get("text", "")) for e in replay))

    def test_question_waits_in_background_chat_and_can_be_answered(self):
        class Asker:
            def __init__(self):
                self.n = 0

            def models(self):
                return [{"id": "mock", "caps": ["tools"]}]

            def stream(self, model, system, messages, tools, opts, cancel, on_abort):
                self.n += 1
                if self.n == 1:
                    yield "tool_call", {"id": "c1", "name": "ask_user", "args": {"question": "Which one?", "options": ["A", "B"]}}
                    yield "done", {"tokens": 1, "tps": 1.0}
                else:
                    yield "text", "you picked it"
                    yield "done", {"tokens": 1, "tps": 1.0}

        self.app.providers["anthropic"] = Asker()
        self.app.send_checked("ask me", [])
        first = self.app.session.id
        deadline = time.time() + 5
        while not self.app.pending and time.time() < deadline:
            time.sleep(0.05)
        tid = next(iter(self.app.pending))
        self.app.new_session()
        self.assertTrue(self.app.approve(tid, "answer", "B"))   # answers reach the background chat
        deadline = time.time() + 5
        while first in self.app.running_sessions() and time.time() < deadline:
            time.sleep(0.05)
        self.assertNotIn(first, self.app.running_sessions())


class TestGeminiBlock(unittest.TestCase):
    def test_block_marks_subscription_unusable_and_clears(self):
        with tempfile.TemporaryDirectory() as td:
            bridge = subscription_server.SubscriptionBridge(data_dir=td)
            bridge.antigravity.installed = lambda: False  # test the Gemini CLI route itself
            orig = subscription_server.check_cli_auth
            subscription_server.check_cli_auth = lambda prov, **kw: {"installed": True, "logged_in": True, "detail": "Google"}
            try:
                bridge.set_blocked("gemini", subscription_server.GEMINI_BLOCKED_MSG)
                st = bridge.status("gemini", force=True)
                self.assertFalse(st["logged_in"])
                self.assertTrue(st["signed_in"])
                self.assertIn("API key", st["detail"])
                again = subscription_server.SubscriptionBridge(data_dir=td)  # persisted across restarts
                again.antigravity.installed = lambda: False
                self.assertFalse(again.status("gemini", force=True)["logged_in"])
                bridge.set_blocked("gemini", "")
                self.assertTrue(bridge.status("gemini", force=True)["logged_in"])
            finally:
                subscription_server.check_cli_auth = orig


class TestCloudWorkersAndWhipRules(_AppFixture, unittest.TestCase):
    def test_cloud_lead_runs_cloud_worker_without_shell(self):
        def script(model, system, messages, tools):
            if model == "claude-opus-5-5":
                if any(m["role"] == "tool" for m in messages):
                    yield "text", "chief done"
                else:
                    yield "tool_call", {"id": "d1", "name": "delegate", "args": {"tasks": [{"name": "Writer", "task": "draft"}]}}
            else:
                yield "text", "draft written"
            yield "done", {"tokens": 1, "tps": 1.0}
        mp = MockProvider(script)
        self.app.providers = {p: mp for p in ("ollama", "anthropic", "gemini", "openai")}
        self.app.save_architecture({
            "id": "cloud2", "name": "Cloud pair",
            "nodes": [{"id": "c1", "label": "Chief", "model": "anthropic:claude-opus-5-5", "x": 0, "y": 0},
                      {"id": "c2", "label": "Writer", "model": "openai:gpt-5", "x": 0, "y": 160}],
            "edges": [{"from": "c1", "to": "c2"}],
        })
        self.app.save_settings({"mode": "custom", "architecture": "cloud2"})
        self.app._run_main("go", [])
        self.assertEqual(self.app.session.agents["c2"].status, "done")
        self.assertNotIn("run_command", mp.seen_tools["gpt-5"])
        self.assertIn("write_file", mp.seen_tools["gpt-5"])

    def test_team_mode_local_lead_cannot_take_cloud_workers(self):
        self.app.settings.update({"mode": "orchestrate", "model": "ollama:qwen3:30b", "worker_model": "openai:gpt-5"})
        self.app.providers = {p: MockProvider(lambda *a: iter([("text", "x"), ("done", {})])) for p in ("ollama", "anthropic", "gemini", "openai")}
        self.app._run_main("go", [])
        errs = [e["text"] for e in self._events("error")]
        self.assertTrue(any("cannot orchestrate" in t for t in errs), errs)

    def test_orchestrators_are_never_whipped(self):
        agents = self.app.session.agents
        lead = agents["main"]
        sub = core.Agent("s1", "Sub", "orchestrator", "openai:gpt-5", parent="main")
        leaf = core.Agent("w1", "Leaf", "worker", "ollama:qwen3:30b", parent="s1")
        agents.update({"s1": sub, "w1": leaf})
        for a in (lead, sub, leaf):
            self.app._emit_fx("whip", a, "test")
            self.app._emit_fx("shoot", a, "test")
        targets = {e["target"] for e in self._events("nudge_fx")}
        self.assertEqual(targets, {"w1"})
        fx = self._events("nudge_fx")[0]
        self.assertEqual([c["id"] for c in fx["cowboys"]], ["s1", "main"])

    def test_hung_worker_is_whipped_by_its_orchestrators(self):
        lead = self.app.session.agents["main"]
        lead.model = "anthropic:claude-opus-5-5"
        sub = core.Agent("s1", "Sub", "orchestrator", "openai:gpt-5", parent="main")
        leaf = core.Agent("w1", "Leaf", "worker", "ollama:qwen3:30b", parent="s1")
        self.app.session.agents.update({"s1": sub, "w1": leaf})
        prov, calls = self._hanging_provider(hang_times=1)
        self.app.providers["ollama"] = prov
        stop = threading.Event()

        def checker():
            while not stop.wait(0.05):
                for live in list(self.app._live.values()):
                    live["last"] -= 1000
                self.app._check_hangs()
        th = threading.Thread(target=checker, daemon=True)
        th.start()
        try:
            out = self.app._agent_loop(leaf, core.TOOLS)
        finally:
            stop.set()
            th.join(1)
        self.assertIn("finished after restart", out)
        fx = self._events("nudge_fx")
        self.assertTrue(fx and fx[0]["kind"] == "whip" and fx[0]["target"] == "w1")
        self.assertEqual([c["provider"] for c in fx[0]["cowboys"]], ["openai", "anthropic"])


class TestModelOpsTools(_AppFixture, unittest.TestCase):
    def test_ask_user_waits_for_answer(self):
        agent = self.app.session.agents["main"]
        out = {}
        th = threading.Thread(target=lambda: out.setdefault("r", core.tool_ask_user(self.app, agent, {"question": "Speed or quality?", "options": ["Speed", "Quality"]}, "q1")))
        th.start()
        deadline = time.time() + 3
        while "q1" not in self.app.pending and time.time() < deadline:
            time.sleep(0.02)
        self.assertTrue(self.app.approve("q1", "answer", "Speed, split into 2 workers"))
        th.join(3)
        self.assertIn("Speed, split into 2 workers", out["r"])

    def test_main_agent_gets_model_tools_workers_do_not(self):
        seen = {}

        def script(model, system, messages, tools):
            seen.setdefault(model, [t["name"] for t in tools])
            if model == "claude-opus-5-5" and not any(m["role"] == "tool" for m in messages):
                yield "tool_call", {"id": "d", "name": "delegate", "args": {"tasks": [{"name": "w", "task": "t"}]}}
            else:
                yield "text", "ok"
            yield "done", {}
        self.app.providers = {p: MockProvider(script) for p in ("ollama", "anthropic", "gemini", "openai")}
        self.app.settings.update({"mode": "orchestrate", "model": "anthropic:claude-opus-5-5", "worker_model": "ollama:qwen3:30b"})
        self.app._run_main("go", [])
        for name in ("ask_user", "system_info", "model_pull", "model_optimize", "configure_app"):
            self.assertIn(name, seen["claude-opus-5-5"])
            self.assertNotIn(name, seen["qwen3:30b"])

    def test_configure_app_sets_team_and_architecture(self):
        agent = self.app.session.agents["main"]
        res = core.tool_configure_app(self.app, agent, {"model": "anthropic:claude-opus-5-5", "worker_model": "qwen3:30b",
                                                        "mode": "orchestrate", "max_workers": 4}, "t1")
        self.assertIn("Applied", res)
        self.assertEqual(self.app.settings["worker_model"], "ollama:qwen3:30b")
        self.assertEqual(self.app.settings["max_workers"], 4)
        bad = core.tool_configure_app(self.app, agent, {"model": "ollama:qwen3:30b", "worker_model": "openai:gpt-5"}, "t2")
        self.assertIn("cannot orchestrate", bad)
        res2 = core.tool_configure_app(self.app, agent, {"architecture": {"name": "Split", "nodes": [
            {"id": "a", "label": "Lead", "model": "anthropic:claude-opus-5-5"},
            {"id": "b", "label": "Coder", "model": "qwen3:30b"}, {"id": "c", "label": "Tester", "model": "qwen3:30b"}],
            "edges": [{"from": "a", "to": "b"}, {"from": "a", "to": "c"}]}}, "t3")
        self.assertIn("architecture", res2)
        self.assertEqual(self.app.settings["mode"], "custom")
        arch = self.app.arch_store.get(self.app.settings["architecture"])
        self.assertEqual(len(arch["nodes"]), 3)
        self.assertEqual(len({(n["x"], n["y"]) for n in arch["nodes"]}), 3)

    def test_optimize_validates_and_sends_parameters(self):
        import model_tools
        sent = {}
        orig = model_tools._ollama_json
        model_tools._ollama_json = lambda path, body=None, timeout=30: sent.update(path=path, body=body) or {"status": "success"}
        try:
            res = model_tools.create_variant("qwen3:8b", "qwen3-8b-fast", {"num_ctx": "32768", "num_gpu": 28, "bogus": 1})
            self.assertEqual(sent["path"], "/api/create")
            self.assertEqual(sent["body"]["from"], "qwen3:8b")
            self.assertEqual(sent["body"]["parameters"], {"num_ctx": 32768, "num_gpu": 28})
            self.assertEqual(res["model"], "qwen3-8b-fast")
            with self.assertRaises(ValueError):
                model_tools.create_variant("qwen3:8b", "bad name; rm -rf", {})
            with self.assertRaises(ValueError):
                model_tools.create_variant("qwen3:8b", "x", {"num_gpu": 5000})
        finally:
            model_tools._ollama_json = orig

    def test_system_info_shape(self):
        import model_tools
        info = model_tools.system_info()
        for k in ("cpu_threads", "ram_total_gb", "gpus", "disk_free_gb", "installed"):
            self.assertIn(k, info)
        self.assertGreater(info["cpu_threads"], 0)


import antigravity  # noqa: E402
import updater  # noqa: E402
import version  # noqa: E402


class TestAntigravityBridge(unittest.TestCase):
    def test_parsers(self):
        self.assertEqual(antigravity.find_conversation_id('{"conversationId": "abc-123"}'), "abc-123")
        self.assertEqual(antigravity.find_conversation_id('ok\n{"result": {"cascade_id": "c9"}}'), "c9")
        self.assertEqual(antigravity.find_conversation_id("Started 1b4e28ba-2fa1-11d2-883f-0016d3cca427"),
                         "1b4e28ba-2fa1-11d2-883f-0016d3cca427")
        self.assertEqual(antigravity.tier_for("antigravity-pro"), "pro")
        self.assertEqual(antigravity.tier_for("antigravity-flash-lite"), "flash_lite")
        self.assertEqual(antigravity.tier_for("gemini-4-carbon-high"), "gemini-4-carbon-high")
        self.assertEqual(architecture.migrate_model_ref("gemini:antigravity-pro"), "gemini:gemini-4-neon-high")
        self.assertTrue(all(m["id"].startswith("gemini-4-") for m in antigravity.MODELS))
        self.assertEqual(antigravity.tier_for("gemini-3.8-flash-high"), "gemini-3.8-flash-high")
        self.assertFalse(antigravity.env_ok({"ANTIGRAVITY_LS_ADDRESS": "x"}))
        self.assertTrue(antigravity.env_ok({"ANTIGRAVITY_LS_ADDRESS": "x", "ANTIGRAVITY_CSRF_TOKEN": "y"}))

    def test_relay_roundtrip_and_ask_reads_report(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            agy = antigravity.Antigravity(td)
            self.assertFalse(agy.connected())
            self.assertIsNone(agy.relay_poll(False, wait=0))   # relay outside Antigravity: not connected
            self.assertFalse(agy.connected())
            self.assertIn("outside Antigravity", agy.status()["detail"])
            agy.relay_poll(True, wait=0)
            self.assertEqual(agy.mode(), "relay")
            seen = []

            def fake_relay():
                while True:
                    job = agy.relay_poll(True, wait=2)
                    if not job:
                        continue
                    seen.append(job["argv"])
                    if job["argv"][0] == "new-conversation":
                        self.assertNotIn("\n", job["argv"][-1])  # one line: the .bat wrapper cuts at newlines
                        task = job["argv"][-1].split("read the file ", 1)[1].split(" and do exactly", 1)[0]
                        self.assertIn("say hi", Path(task).read_text(encoding="utf-8"))
                        report = job["argv"][-1].split("into the file ", 1)[1].split(". Do not ask", 1)[0]
                        Path(report).write_text("final answer from antigravity", encoding="utf-8")
                        agy.relay_result(job["id"], {"code": 0, "stdout": '{"conversationId": "c1"}', "stderr": ""})
                        return
            th = threading.Thread(target=fake_relay, daemon=True)
            th.start()
            text = agy.ask("be brief", "say hi", "antigravity-flash", timeout=20)
            self.assertEqual(text, "final answer from antigravity")
            self.assertEqual(seen[0][0], "new-conversation")
            self.assertIn("--model=flash", seen[0])
            self.assertEqual(list(agy.reports_dir.iterdir()), [])  # report cleaned up
            with self.assertRaises(ValueError):
                agy.run(["send-message", "x", "y"])  # only whitelisted agentapi commands

    def test_server_relay_endpoints_need_relay_token(self):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        url = f"http://127.0.0.1:{srv.server_address[1]}"
        try:
            def post(tok):
                req = urllib.request.Request(url + "/agy/poll", data=b'{"env": false}',
                                             headers={"Content-Type": "application/json", "X-Relay-Token": tok})
                with urllib.request.urlopen(req, timeout=5) as r:
                    return json.loads(r.read())
            with self.assertRaises(urllib.error.HTTPError):
                post("wrong")
            with self.assertRaises(urllib.error.HTTPError):
                post(server.TOKEN)  # the UI token is not the relay token
            self.assertEqual(post(server.APP.subscriptions.antigravity.relay_token), {"job": None})
        finally:
            srv.shutdown()
            srv.server_close()

    def test_bridge_routes_gemini_through_antigravity(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            bridge = subscription_server.SubscriptionBridge(data_dir=td)
            bridge.antigravity.installed = lambda: True
            bridge.antigravity.ask = lambda system, prompt, model, cancel=None, on_status=None: (
                on_status("Antigravity agent is working…"), "pong")[1]
            st = bridge.status("gemini")
            self.assertEqual(st["via"], "antigravity")
            self.assertEqual(bridge.list_models("gemini", force=True)[0]["id"], "gemini-4-neon-medium")
            out = list(bridge.stream_cli("gemini", "antigravity-pro", "sys", "ping"))
            self.assertIn(("text", "pong"), out)
            self.assertTrue(any(k == "thinking" for k, _ in out))

    def test_install_sidecar_enables_it_and_keeps_other_config(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            orig = antigravity.SIDECARS_DIR
            antigravity.SIDECARS_DIR = Path(td) / "config" / "sidecars"
            try:
                cfg = Path(td) / "config" / "config.json"
                cfg.parent.mkdir(parents=True)
                cfg.write_text(json.dumps({"plugins": {"a": 1}, "sidecars": {"other": {"projectId": "p"}}}), encoding="utf-8")
                agy = antigravity.Antigravity(td)
                self.assertTrue(agy.install_sidecar())
                data = json.loads(cfg.read_text(encoding="utf-8"))
                self.assertEqual(data["plugins"], {"a": 1})
                self.assertEqual(data["sidecars"]["other"], {"projectId": "p"})
                self.assertTrue(data["sidecars"][antigravity.SIDECAR_ID]["enabled"])
                spec = json.loads((antigravity.SIDECARS_DIR / antigravity.SIDECAR_ID / "sidecar.json").read_text(encoding="utf-8"))
                self.assertEqual(spec["restart_policy"], "always")
                self.assertNotIn(agy.relay_token, json.dumps(spec))
                self.assertTrue((cfg.parent / "config.e213-backup.json").is_file())
                self.assertFalse(agy.install_sidecar())  # idempotent
            finally:
                antigravity.SIDECARS_DIR = orig


class TestUpdater(unittest.TestCase):
    def test_version_compare(self):
        self.assertTrue(updater.is_newer("v1.0.12", "1.0.9"))
        self.assertFalse(updater.is_newer("v1.0.9", "1.0.9"))
        self.assertFalse(updater.is_newer("", "0.9.0"))

    def test_source_checkout_only_reports_available(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            events = []
            up = updater.Updater(td, on_change=events.append)
            up.latest_release = lambda: {"tag_name": "v99.0.1", "html_url": "https://example.invalid/r",
                                         "assets": [{"name": version.ASSET_NAME, "browser_download_url": "x"}]}
            self.assertTrue(up.check_and_download())
            self.assertEqual(up.snapshot()["state"], "available")
            self.assertFalse(up.apply())  # never touches a source checkout
            up.latest_release = lambda: {"tag_name": "v0.0.1", "assets": []}
            self.assertFalse(up.check_and_download())
            self.assertEqual(up.snapshot()["state"], "current")

    def test_repo_validation(self):
        old = os.environ.get("E213_UPDATE_REPO")
        try:
            os.environ["E213_UPDATE_REPO"] = "owner/evening213-local"
            self.assertEqual(updater.repo(), "owner/evening213-local")
            os.environ["E213_UPDATE_REPO"] = "https://evil/../x"
            self.assertEqual(updater.repo(), "")
        finally:
            if old is None:
                os.environ.pop("E213_UPDATE_REPO", None)
            else:
                os.environ["E213_UPDATE_REPO"] = old


class TestE213Cloud(_AppFixture, unittest.TestCase):
    def test_hidden_until_cloud_url_and_counts_as_cloud(self):
        app = core.App(autoload=False)
        self.assertNotIn("e213", app.accounts())
        os.environ["E213_CLOUD_URL"] = "https://cloud.example.invalid/v1"
        try:
            self.assertIn("e213", app.accounts())
            self.assertFalse(app.accounts()["e213"]["connected"])
        finally:
            os.environ.pop("E213_CLOUD_URL", None)
        self.assertTrue(architecture.is_cloud_model("e213:chief-1"))
        self.assertEqual(providers.split_model("e213:chief-1"), ("e213", "chief-1"))
