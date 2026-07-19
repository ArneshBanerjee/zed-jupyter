#!/usr/bin/env python3
"""Tests for zed_jupyter_ls: conversion unit tests plus a scripted LSP session."""

import json
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import zed_jupyter_ls as ls

SAMPLE_NOTEBOOK = {
    "cells": [
        {
            "cell_type": "markdown",
            "metadata": {},
            "source": ["# Title\n", "\n", "Some *text*."],
        },
        {
            "cell_type": "code",
            "execution_count": 2,
            "metadata": {},
            "outputs": [
                {
                    "output_type": "execute_result",
                    "execution_count": 2,
                    "data": {"text/plain": ["4"]},
                    "metadata": {},
                }
            ],
            "source": ["x = 2 + 2\n", "x"],
        },
    ],
    "metadata": {},
    "nbformat": 4,
    "nbformat_minor": 5,
}


class ConversionTests(unittest.TestCase):
    def test_round_trip_preserves_sources(self):
        script = ls.notebook_to_script(SAMPLE_NOTEBOOK, "sample.ipynb")
        cells = ls.script_to_cells(script)
        self.assertEqual(len(cells), 2)
        self.assertEqual(cells[0][0], "markdown")
        self.assertEqual(cells[0][1], "# Title\n\nSome *text*.")
        self.assertEqual(cells[1][0], "code")
        self.assertEqual(cells[1][1], "x = 2 + 2\nx")

    def test_merge_preserves_outputs_for_unchanged_cells(self):
        notebook = json.loads(json.dumps(SAMPLE_NOTEBOOK))
        script = ls.notebook_to_script(notebook, "sample.ipynb")
        merged = ls.merge_script_into_notebook(notebook, ls.script_to_cells(script))
        code_cell = merged["cells"][1]
        self.assertEqual(code_cell["execution_count"], 2)
        self.assertEqual(len(code_cell["outputs"]), 1)

    def test_merge_resets_outputs_for_changed_cells(self):
        notebook = json.loads(json.dumps(SAMPLE_NOTEBOOK))
        cells = ls.script_to_cells(
            ls.notebook_to_script(notebook, "sample.ipynb").replace("2 + 2", "3 + 3")
        )
        merged = ls.merge_script_into_notebook(notebook, cells)
        code_cell = merged["cells"][1]
        self.assertIsNone(code_cell["execution_count"])
        self.assertEqual(code_cell["outputs"], [])
        self.assertEqual("".join(code_cell["source"]), "x = 3 + 3\nx")

    def test_new_cells_added_from_script(self):
        notebook = json.loads(json.dumps(SAMPLE_NOTEBOOK))
        script = ls.notebook_to_script(notebook, "sample.ipynb") + "\n# %%\nprint('hi')\n"
        merged = ls.merge_script_into_notebook(notebook, ls.script_to_cells(script))
        self.assertEqual(len(merged["cells"]), 3)
        self.assertEqual("".join(merged["cells"][2]["source"]), "print('hi')")
        self.assertIn("id", merged["cells"][2])

    def test_validate_bad_json(self):
        notebook, diagnostics = ls.validate_notebook("{ not json")
        self.assertIsNone(notebook)
        self.assertEqual(diagnostics[0]["severity"], 1)

    def test_validate_structure_warnings(self):
        _, diagnostics = ls.validate_notebook(json.dumps({"cells": [{"cell_type": "bogus"}]}))
        messages = " ".join(d["message"] for d in diagnostics)
        self.assertIn("nbformat", messages)
        self.assertIn("cell_type", messages)


class LspSessionTest(unittest.TestCase):
    """Drive the server as a subprocess over real stdio framing."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.notebook_path = os.path.join(self.tmp.name, "demo.ipynb")
        with open(self.notebook_path, "w") as file:
            json.dump(SAMPLE_NOTEBOOK, file)
        server_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "zed_jupyter_ls.py")
        self.proc = subprocess.Popen(
            [sys.executable, server_path],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        self.next_id = 0
        self.inbox = []

    def tearDown(self):
        self.proc.kill()
        self.tmp.cleanup()

    def send(self, method, params, is_request=True):
        message = {"jsonrpc": "2.0", "method": method, "params": params}
        if is_request:
            self.next_id += 1
            message["id"] = self.next_id
        body = json.dumps(message).encode()
        self.proc.stdin.write(b"Content-Length: %d\r\n\r\n%b" % (len(body), body))
        self.proc.stdin.flush()
        return message.get("id")

    def read_message(self):
        headers = {}
        while True:
            line = self.proc.stdout.readline()
            self.assertTrue(line, "server closed stdout unexpectedly")
            line = line.decode().strip()
            if not line:
                break
            key, value = line.split(":", 1)
            headers[key.lower()] = value.strip()
        return json.loads(self.proc.stdout.read(int(headers["content-length"])))

    def wait_for_response(self, request_id):
        while True:
            message = self.read_message()
            if message.get("id") == request_id and "method" not in message:
                return message
            self.inbox.append(message)

    def wait_for_method(self, method):
        for message in self.inbox:
            if message.get("method") == method:
                self.inbox.remove(message)
                return message
        while True:
            message = self.read_message()
            if message.get("method") == method:
                return message
            self.inbox.append(message)

    def uri(self):
        return "file://" + self.notebook_path

    def open_notebook(self):
        request_id = self.send("initialize", {"capabilities": {}})
        response = self.wait_for_response(request_id)
        capabilities = response["result"]["capabilities"]
        self.assertTrue(capabilities["codeActionProvider"])
        self.send("initialized", {}, is_request=False)
        with open(self.notebook_path) as file:
            text = file.read()
        self.send(
            "textDocument/didOpen",
            {
                "textDocument": {
                    "uri": self.uri(),
                    "languageId": "jupyter-notebook",
                    "version": 1,
                    "text": text,
                }
            },
            is_request=False,
        )
        diagnostics = self.wait_for_method("textDocument/publishDiagnostics")
        self.assertEqual(diagnostics["params"]["diagnostics"], [])

    def test_full_session(self):
        self.open_notebook()

        request_id = self.send(
            "textDocument/codeAction",
            {
                "textDocument": {"uri": self.uri()},
                "range": {
                    "start": {"line": 0, "character": 0},
                    "end": {"line": 0, "character": 0},
                },
                "context": {"diagnostics": []},
            },
        )
        actions = self.wait_for_response(request_id)["result"]
        commands = [action["command"]["command"] for action in actions]
        self.assertIn("jupyter.pairToScript", commands)
        self.assertIn("jupyter.execute", commands)

        # Pair to script.
        request_id = self.send(
            "workspace/executeCommand",
            {"command": "jupyter.pairToScript", "arguments": [self.uri()]},
        )
        self.assertNotIn("error", self.wait_for_response(request_id))
        script_path = os.path.join(self.tmp.name, "demo.py")
        self.assertTrue(os.path.exists(script_path))
        with open(script_path) as file:
            script = file.read()
        self.assertIn("# %% [markdown]", script)
        self.assertIn("x = 2 + 2", script)
        self.wait_for_method("window/showDocument")

        # Edit the script and sync back.
        with open(script_path, "w") as file:
            file.write(script.replace("2 + 2", "5 + 5") + "\n# %%\nprint('new')\n")
        request_id = self.send(
            "workspace/executeCommand",
            {"command": "jupyter.syncFromScript", "arguments": [self.uri()]},
        )
        self.assertNotIn("error", self.wait_for_response(request_id))
        apply_edit = self.wait_for_method("workspace/applyEdit")
        new_text = apply_edit["params"]["edit"]["changes"][self.uri()][0]["newText"]
        merged = json.loads(new_text)
        self.assertEqual(len(merged["cells"]), 3)
        self.assertIn("5 + 5", "".join(merged["cells"][1]["source"]))
        self.assertEqual(merged["cells"][1]["outputs"], [])

        # Clear outputs (on the original in-memory doc, which still has them).
        request_id = self.send(
            "workspace/executeCommand",
            {"command": "jupyter.clearOutputs", "arguments": [self.uri()]},
        )
        self.assertNotIn("error", self.wait_for_response(request_id))
        apply_edit = self.wait_for_method("workspace/applyEdit")
        cleared = json.loads(
            apply_edit["params"]["edit"]["changes"][self.uri()][0]["newText"]
        )
        self.assertTrue(all(c.get("outputs", []) == [] for c in cleared["cells"]))

        # Shutdown handshake.
        request_id = self.send("shutdown", None)
        self.wait_for_response(request_id)
        self.send("exit", None, is_request=False)
        self.proc.wait(timeout=5)

    def test_init_action_on_empty_file(self):
        with open(self.notebook_path, "w") as file:
            file.write("")
        self.open_notebook()
        request_id = self.send(
            "textDocument/codeAction",
            {
                "textDocument": {"uri": self.uri()},
                "range": {
                    "start": {"line": 0, "character": 0},
                    "end": {"line": 0, "character": 0},
                },
                "context": {"diagnostics": []},
            },
        )
        actions = self.wait_for_response(request_id)["result"]
        self.assertEqual(actions[0]["command"]["command"], "jupyter.init")

        request_id = self.send(
            "workspace/executeCommand",
            {"command": "jupyter.init", "arguments": [self.uri()]},
        )
        self.wait_for_response(request_id)
        apply_edit = self.wait_for_method("workspace/applyEdit")
        notebook = json.loads(
            apply_edit["params"]["edit"]["changes"][self.uri()][0]["newText"]
        )
        self.assertEqual(notebook["nbformat"], 4)


if __name__ == "__main__":
    unittest.main(verbosity=2)
