"""Check versioned response shapes and the opt-in workflow surfaces."""

import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

import protocol
from navigate import Reader


class Workflows(unittest.TestCase):
    def setUp(self):
        self.home = Path(__file__).resolve().parents[1]
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.temp = Path(folder.name)
        self.db = self.temp / "source.db"
        (self.temp / "d.sv").write_text("module m(input a, output b); assign b=a; endmodule\n")
        subprocess.run(
            [
                sys.executable,
                "-I",
                "-B",
                str(self.home / "lens.py"),
                "index",
                "--db",
                str(self.db),
                "--root",
                str(self.temp),
            ],
            stdout=subprocess.PIPE,
            check=True,
        )
        self.reader = Reader(self.db)
        self.addCleanup(self.reader.db.close)

    def rpc(self, method, **params):
        return protocol._reply(
            {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}, self.reader
        )

    def test_protocol_dialects_and_schemas(self):
        for version in protocol.VERSIONS:

            def frame(method, **params):
                return json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params})

            data = "\n".join(
                [
                    frame("initialize", protocolVersion=version),
                    frame("tools/list"),
                    frame("tools/call", name="overview"),
                    frame("tools/call", name="signal", arguments={"module": "m", "signal": "b"}),
                    frame("tools/call", name="signal", arguments={}),
                    frame("tools/call", name="search_file", arguments={"text": "a"}),
                ]
            )
            raw = subprocess.check_output(
                [
                    sys.executable,
                    "-I",
                    "-B",
                    str(self.home / "lens.py"),
                    "serve",
                    "--db",
                    str(self.db),
                ],
                input=(data + "\n").encode(),
            )
            init, listing, overview, signal, invalid, forbidden = map(json.loads, raw.splitlines())
            modern = version in ("2025-06-18", "2025-11-25")
            self.assertTrue(
                {"tools", "resources", "prompts"}.issubset(init["result"]["capabilities"])
            )
            tools = {s["name"]: s for s in listing["result"]["tools"]}
            self.assertEqual(len(tools), 11)
            self.assertEqual("outputSchema" in tools["fault_trace"], modern)
            self.assertEqual("outputSchema" in tools["cycle_trace"], modern)
            self.assertEqual("outputSchema" in tools["signal"], modern)
            for spec in tools.values():
                self.assertEqual("title" in spec, modern)
                self.assertTrue(spec["annotations"]["idempotentHint"])
            for entry in (overview, signal):
                result = entry["result"]
                text = json.loads(result["content"][0]["text"])
                self.assertEqual("structuredContent" in result, modern)
                if modern:
                    self.assertEqual(text, result["structuredContent"])
            self.assertTrue(invalid["result"]["isError"])
            self.assertNotIn("structuredContent", invalid["result"])
            self.assertEqual(forbidden["error"]["code"], -32602)

    def test_prompts_are_opt_in(self):
        prompts = self.rpc("prompts/list")["result"]["prompts"]
        self.assertEqual(len(prompts), 3)
        for spec in prompts:
            key = spec["arguments"][0]["name"]
            r = self.rpc("prompts/get", name=spec["name"], arguments={key: "症状一"})
            self.assertIn("症状一", r["result"]["messages"][0]["content"]["text"])
            self.assertEqual(
                self.rpc("prompts/get", name=spec["name"], arguments={})["error"]["code"], -32602
            )
        self.assertEqual(self.rpc("prompts/get", name="foo")["error"]["code"], -32602)

    def test_bounded_resources(self):
        info = self.rpc("resources/list")["result"]["resources"][0]
        self.assertEqual(info["uri"], "rtl-lens://overview")
        template = self.rpc("resources/templates/list")["result"]["resourceTemplates"][0]
        uri = template["uriTemplate"].replace("{name}", "m")
        for link, arguments in [(uri, {"module": "m"}), (info["uri"], {})]:
            data = self.rpc("resources/read", uri=link)["result"]["contents"][0]
            self.assertEqual(
                json.loads(data["text"]), protocol.invoke(self.reader, "overview", arguments)
            )
        for bad in [
            "rtl-lens://module/m?x",
            "rtl-lens://module/a%2Fb",
            "file:///foo",
            "rtl-lens://overview/extra",
        ]:
            self.assertEqual(self.rpc("resources/read", uri=bad)["error"]["code"], -32002)

    def test_offline_freshness(self):
        find = lambda name: protocol.invoke(self.reader, "find", {"name": name})
        self.assertEqual(find("m")["freshness"]["status"], "verified")
        self.assertEqual(find("missing")["freshness"]["status"], "unchecked")
        (self.temp / "d.sv").write_text("module other; endmodule\n")
        self.assertEqual(find("m")["freshness"]["status"], "stale")
        self.assertEqual(find("m")["stale_files"], ["d.sv"])
        self.assertEqual(
            protocol.invoke(self.reader, "overview", {})["freshness"]["status"], "stale"
        )
