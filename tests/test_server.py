"""Tests that do not need SolidWorks running: python -m pytest -q tests/test_server.py"""
import os
import re
import sys
import time

import anyio
import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from swmcp import api_docs, server, swkit  # noqa: E402
from swmcp.session import Session, SolidWorksError, exe_path  # noqa: E402

TOOLS = {"get_status", "start_solidworks", "get_document_summary", "get_feature_detail", "execute_solidworks_code",
         "set_variables", "capture_views", "save_or_export", "search_api_docs"}


class FakeSW:
    ActiveDoc = None

    def __init__(self, pid=1):
        self.pid = pid

    def GetProcessID(self):
        return self.pid


def test_real_client_survives_noisy_code(tmp_path):
    """Over real stdio: all tools are listed, and prints and child processes do not corrupt the protocol."""
    runner = tmp_path / "noisy.py"
    runner.write_text(f"""
import sys; sys.path.insert(0, {ROOT!r}); sys.path.insert(0, {os.path.join(ROOT, 'tests')!r})
import swmcp.session as s
class FakeSW:
    ActiveDoc = None
    def GetProcessID(self): return 1
s.Session.__init__.__defaults__ = (lambda: FakeSW(),)
import swmcp; swmcp.main()
""")
    code = "import os, threading\nprint('hello')\nos.system('echo child noise')\n" \
           "threading.Timer(0.1, lambda: __import__('builtins').print('late noise')).start()\nresult = {'n': 1 + 1}"

    async def go():
        params = StdioServerParameters(command=sys.executable, args=[str(runner)])
        async with stdio_client(params) as streams, ClientSession(*streams) as client:
            init = await client.initialize()
            assert "cad.sketch" in init.instructions
            assert {t.name for t in (await client.list_tools()).tools} == TOOLS
            for _ in range(2):
                reply = await client.call_tool("execute_solidworks_code", {"code": code})
                assert not reply.isError and '"n": 2' in reply.content[0].text and "hello" in reply.content[0].text
                await anyio.sleep(0.3)
    anyio.run(go)


def test_not_running_is_a_clear_message(monkeypatch):
    monkeypatch.setattr(server, "session", Session(lambda: None))
    status = anyio.run(server.get_status)
    assert status["running"] is False and "start_solidworks" in status["message"]
    with pytest.raises(SolidWorksError, match="not running"):
        anyio.run(server.get_document_summary)


def test_timeout_then_still_running_then_recovers():
    s = Session(lambda: None)
    with pytest.raises(SolidWorksError, match="did not finish"):
        s.call("slow", lambda: time.sleep(0.6), timeout=0.1)
    with pytest.raises(SolidWorksError, match="still running 'slow'"):
        s.call("next", lambda: 1, wait=0.1)
    assert s.call("next", lambda: 1) == 1  # waits for its turn


def test_simultaneous_calls_all_run():
    s, out = Session(lambda: None), []

    async def go():
        async with anyio.create_task_group() as tg:
            for i in range(5):
                tg.start_soon(anyio.to_thread.run_sync, lambda i=i: s.call(str(i), lambda: (time.sleep(0.05), out.append(i))))
    anyio.run(go)
    assert sorted(out) == [0, 1, 2, 3, 4]


def test_scope_persists_errors_have_lines_and_restart_resets():
    sw = [FakeSW(1)]
    s = Session(lambda: sw[0])

    def run(code):
        s.attach()
        return s.execute(code)
    assert s.call("a", lambda: run("x = 5"))[2] is None
    assert s.call("b", lambda: run("result = x + 1"))[1] == 6
    assert s.call("c", lambda: run("y = 1\n1 / 0"))[2].startswith("ZeroDivisionError on line 2")
    assert "SystemExit" in s.call("d", lambda: run("raise SystemExit"))[2]
    sw[0] = FakeSW(2)  # SolidWorks was restarted
    assert "NameError" in s.call("e", lambda: run("x"))[2]


def test_instructions_match_the_helpers():
    for name in set(re.findall(r"\bcad\.(\w+)\(", server.INSTRUCTIONS)):
        assert hasattr(swkit.Kit, name), name
    for name in set(re.findall(r"\bs\.(\w+)\(", server.INSTRUCTIONS)):
        assert hasattr(swkit.Sketch, name), name


@pytest.mark.skipif(not exe_path(), reason="SolidWorks not installed")
def test_api_search():
    hit = api_docs.search("FeatureExtrusion3")[0]
    assert hit["name"] == "FeatureExtrusion3" and len(hit["parameters"]) == 23
    assert "= 0" in api_docs.search("swEndCondBlind")[0]["signature"]
    assert all("modeldoc2" in h["interface"].lower() for h in api_docs.search("IModelDoc2.Save3"))
    assert api_docs.search("zzqqxx") == [] and api_docs.search("  ") == []
