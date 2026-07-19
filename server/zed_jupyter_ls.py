#!/usr/bin/env python3
"""Language server for Jupyter notebooks (.ipynb) in Zed.

Implements a minimal LSP over stdio using only the Python standard library.

Features:
  * Diagnostics: JSON validity and nbformat structural checks.
  * Code actions (commands):
      - jupyter.init            Initialize an empty notebook in the buffer.
      - jupyter.pairToScript    Write a paired percent-format .py script.
      - jupyter.syncFromScript  Merge the paired script back, preserving outputs.
      - jupyter.clearOutputs    Clear all cell outputs / execution counts.
      - jupyter.execute         Run all cells via `jupyter nbconvert --execute`.

Interactive cell-by-cell execution is provided by Zed's built-in REPL on the
paired percent-format script (`# %%` cells).
"""

import json
import os
import shutil
import subprocess
import sys
import threading
import urllib.parse
import urllib.request

JSONRPC_VERSION = "2.0"

COMMANDS = [
    "jupyter.init",
    "jupyter.pairToScript",
    "jupyter.syncFromScript",
    "jupyter.clearOutputs",
    "jupyter.execute",
]

EMPTY_NOTEBOOK = {
    "cells": [
        {
            "cell_type": "code",
            "execution_count": None,
            "metadata": {},
            "outputs": [],
            "source": [],
        }
    ],
    "metadata": {
        "kernelspec": {
            "display_name": "Python 3",
            "language": "python",
            "name": "python3",
        },
        "language_info": {"name": "python"},
    },
    "nbformat": 4,
    "nbformat_minor": 5,
}


def uri_to_path(uri):
    parsed = urllib.parse.urlparse(uri)
    return urllib.request.url2pathname(parsed.path)


def path_to_uri(path):
    return "file://" + urllib.request.pathname2url(os.path.abspath(path))


def source_text(cell):
    source = cell.get("source", "")
    if isinstance(source, list):
        return "".join(source)
    return source or ""


def text_to_source(text):
    return text.splitlines(keepends=True)


def notebook_to_script(notebook, notebook_name):
    chunks = [
        "# Paired script for {}.\n"
        "# Edit cells here, run them with Zed's REPL (ctrl-shift-enter),\n"
        "# then apply \"Jupyter: Sync notebook from paired script\" in the notebook.".format(
            notebook_name
        )
    ]
    for cell in notebook.get("cells", []):
        cell_type = cell.get("cell_type", "code")
        text = source_text(cell).rstrip("\n")
        if cell_type == "code":
            chunk = "# %%"
            if text:
                chunk += "\n" + text
        else:
            tag = " [markdown]" if cell_type == "markdown" else " [raw]"
            commented = "\n".join(
                "# " + line if line else "#" for line in text.split("\n")
            )
            chunk = "# %%" + tag
            if text:
                chunk += "\n" + commented
        chunks.append(chunk)
    return "\n\n".join(chunks) + "\n"


def script_to_cells(script_text):
    """Parse a percent-format script into a list of (cell_type, source_text)."""
    lines = script_text.split("\n")
    cells = []
    current = None  # (cell_type, [lines])

    def flush():
        if current is None:
            return
        cell_type, body = current
        text = "\n".join(body).strip("\n")
        if cell_type in ("markdown", "raw"):
            stripped = []
            for line in text.split("\n"):
                if line.startswith("# "):
                    stripped.append(line[2:])
                elif line == "#" or line.strip() == "#":
                    stripped.append("")
                else:
                    stripped.append(line)
            text = "\n".join(stripped).strip("\n")
        cells.append((cell_type, text))

    preamble = []
    seen_marker = False
    for line in lines:
        if line.startswith("# %%") or line.startswith("#%%"):
            if not seen_marker:
                seen_marker = True
                # A preamble of only comments/blank lines is the pairing
                # header; anything else is real code that belongs in a cell.
                if any(p.strip() and not p.lstrip().startswith("#") for p in preamble):
                    cells.append(("code", "\n".join(preamble).strip("\n")))
            else:
                flush()
            marker = line.lower()
            if "[markdown]" in marker or "[md]" in marker:
                current = ("markdown", [])
            elif "[raw]" in marker:
                current = ("raw", [])
            else:
                current = ("code", [])
        elif current is not None:
            current[1].append(line)
        else:
            preamble.append(line)
    if seen_marker:
        flush()
    elif any(p.strip() for p in preamble):
        cells.append(("code", "\n".join(preamble).strip("\n")))
    return cells


def merge_script_into_notebook(notebook, parsed_cells):
    """Build a new cell list, preserving outputs of unchanged code cells."""
    old_cells = list(notebook.get("cells", []))
    remaining = list(old_cells)

    def take_matching(cell_type, text):
        for index, old in enumerate(remaining):
            if old.get("cell_type") == cell_type and source_text(old).strip(
                "\n"
            ) == text.strip("\n"):
                return remaining.pop(index)
        return None

    wants_ids = notebook.get("nbformat", 4) >= 4 and notebook.get("nbformat_minor", 0) >= 5
    new_cells = []
    for position, (cell_type, text) in enumerate(parsed_cells):
        old = take_matching(cell_type, text)
        source = text_to_source(text)
        if cell_type == "code":
            cell = {
                "cell_type": "code",
                "execution_count": old.get("execution_count") if old else None,
                "metadata": old.get("metadata", {}) if old else {},
                "outputs": old.get("outputs", []) if old else [],
                "source": source,
            }
        else:
            cell = {
                "cell_type": cell_type,
                "metadata": old.get("metadata", {}) if old else {},
                "source": source,
            }
        if wants_ids:
            if old and old.get("id"):
                cell["id"] = old["id"]
            else:
                cell["id"] = "cell-{}-{}".format(position, abs(hash(text)) % 10**8)
        new_cells.append(cell)
    notebook["cells"] = new_cells
    return notebook


def serialize_notebook(notebook):
    return json.dumps(notebook, indent=1, ensure_ascii=False) + "\n"


def validate_notebook(text):
    """Return (notebook_or_None, diagnostics)."""
    diagnostics = []
    if not text.strip():
        return None, []
    try:
        notebook = json.loads(text)
    except json.JSONDecodeError as error:
        position = {"line": error.lineno - 1, "character": error.colno - 1}
        diagnostics.append(
            {
                "range": {"start": position, "end": position},
                "severity": 1,
                "source": "jupyter",
                "message": "Invalid JSON: {}".format(error.msg),
            }
        )
        return None, diagnostics

    def warn(message):
        zero = {"line": 0, "character": 0}
        diagnostics.append(
            {
                "range": {"start": zero, "end": zero},
                "severity": 2,
                "source": "jupyter",
                "message": message,
            }
        )

    if not isinstance(notebook, dict):
        warn("Notebook root must be a JSON object.")
        return None, diagnostics
    if "nbformat" not in notebook:
        warn("Missing 'nbformat' field; this may not be a Jupyter notebook.")
    cells = notebook.get("cells")
    if not isinstance(cells, list):
        warn("Missing or invalid 'cells' array.")
        return notebook, diagnostics
    for index, cell in enumerate(cells):
        if not isinstance(cell, dict):
            warn("Cell {} is not an object.".format(index))
            continue
        if cell.get("cell_type") not in ("code", "markdown", "raw"):
            warn(
                "Cell {} has invalid cell_type {!r}.".format(
                    index, cell.get("cell_type")
                )
            )
        source = cell.get("source")
        if not isinstance(source, (str, list)):
            warn("Cell {} has invalid 'source'.".format(index))
    return notebook, diagnostics


class Server:
    def __init__(self):
        self.documents = {}  # uri -> {"text": str, "version": int}
        self.write_lock = threading.Lock()
        self.next_server_request_id = 1000
        self.shutdown_requested = False

    # ------------------------------------------------------------------ I/O

    def send(self, payload):
        body = json.dumps(payload).encode("utf-8")
        header = "Content-Length: {}\r\n\r\n".format(len(body)).encode("ascii")
        with self.write_lock:
            sys.stdout.buffer.write(header + body)
            sys.stdout.buffer.flush()

    def respond(self, request_id, result=None, error=None):
        message = {"jsonrpc": JSONRPC_VERSION, "id": request_id}
        if error is not None:
            message["error"] = error
        else:
            message["result"] = result
        self.send(message)

    def notify(self, method, params):
        self.send({"jsonrpc": JSONRPC_VERSION, "method": method, "params": params})

    def request(self, method, params):
        self.next_server_request_id += 1
        self.send(
            {
                "jsonrpc": JSONRPC_VERSION,
                "id": self.next_server_request_id,
                "method": method,
                "params": params,
            }
        )

    def show_message(self, message, severity=3):
        self.notify("window/showMessage", {"type": severity, "message": message})

    def read_message(self):
        headers = {}
        while True:
            line = sys.stdin.buffer.readline()
            if not line:
                return None
            line = line.decode("ascii", errors="replace").strip()
            if not line:
                break
            if ":" in line:
                key, value = line.split(":", 1)
                headers[key.strip().lower()] = value.strip()
        length = int(headers.get("content-length", 0))
        if length <= 0:
            return None
        body = sys.stdin.buffer.read(length)
        if not body:
            return None
        return json.loads(body.decode("utf-8"))

    # ------------------------------------------------------------- documents

    def document_text(self, uri):
        document = self.documents.get(uri)
        if document is not None:
            return document["text"]
        try:
            with open(uri_to_path(uri), "r", encoding="utf-8") as file:
                return file.read()
        except OSError:
            return ""

    def full_document_edit(self, uri, new_text):
        old_text = self.document_text(uri)
        lines = old_text.split("\n")
        end = {"line": len(lines) - 1, "character": len(lines[-1])}
        return {
            "changes": {
                uri: [
                    {
                        "range": {
                            "start": {"line": 0, "character": 0},
                            "end": end,
                        },
                        "newText": new_text,
                    }
                ]
            }
        }

    def apply_full_edit(self, uri, new_text, label):
        self.request(
            "workspace/applyEdit",
            {"label": label, "edit": self.full_document_edit(uri, new_text)},
        )

    def publish_diagnostics(self, uri):
        _, diagnostics = validate_notebook(self.document_text(uri))
        self.notify(
            "textDocument/publishDiagnostics",
            {"uri": uri, "diagnostics": diagnostics},
        )

    # -------------------------------------------------------------- handlers

    def handle(self, message):
        method = message.get("method")
        request_id = message.get("id")
        params = message.get("params") or {}

        if method == "initialize":
            self.respond(
                request_id,
                {
                    "capabilities": {
                        "textDocumentSync": {"openClose": True, "change": 1, "save": True},
                        "codeActionProvider": True,
                        "executeCommandProvider": {"commands": COMMANDS},
                    },
                    "serverInfo": {"name": "zed-jupyter-ls", "version": "0.1.0"},
                },
            )
        elif method == "initialized":
            pass
        elif method == "shutdown":
            self.shutdown_requested = True
            self.respond(request_id, None)
        elif method == "exit":
            sys.exit(0)
        elif method == "textDocument/didOpen":
            document = params["textDocument"]
            self.documents[document["uri"]] = {
                "text": document["text"],
                "version": document.get("version", 0),
            }
            self.publish_diagnostics(document["uri"])
        elif method == "textDocument/didChange":
            uri = params["textDocument"]["uri"]
            changes = params.get("contentChanges", [])
            if changes:
                # Full sync: the last change carries the complete text.
                self.documents[uri] = {
                    "text": changes[-1]["text"],
                    "version": params["textDocument"].get("version", 0),
                }
            self.publish_diagnostics(uri)
        elif method == "textDocument/didSave":
            self.publish_diagnostics(params["textDocument"]["uri"])
        elif method == "textDocument/didClose":
            self.documents.pop(params["textDocument"]["uri"], None)
        elif method == "textDocument/codeAction":
            self.respond(request_id, self.code_actions(params))
        elif method == "workspace/executeCommand":
            self.execute_command(request_id, params)
        elif request_id is not None and method is not None:
            self.respond(
                request_id,
                error={"code": -32601, "message": "Method not found: " + method},
            )

    def code_actions(self, params):
        uri = params["textDocument"]["uri"]
        notebook, _ = validate_notebook(self.document_text(uri))
        if notebook is None:
            return [
                {
                    "title": "Jupyter: Initialize empty notebook",
                    "kind": "source",
                    "command": {
                        "title": "Initialize",
                        "command": "jupyter.init",
                        "arguments": [uri],
                    },
                }
            ]
        actions = [
            ("Jupyter: Edit as paired Python script (# %% cells)", "jupyter.pairToScript"),
            ("Jupyter: Sync notebook from paired script", "jupyter.syncFromScript"),
            ("Jupyter: Run all cells (jupyter nbconvert --execute)", "jupyter.execute"),
            ("Jupyter: Clear all outputs", "jupyter.clearOutputs"),
        ]
        return [
            {
                "title": title,
                "kind": "source",
                "command": {"title": title, "command": command, "arguments": [uri]},
            }
            for title, command in actions
        ]

    # -------------------------------------------------------------- commands

    def execute_command(self, request_id, params):
        command = params.get("command")
        arguments = params.get("arguments") or []
        uri = arguments[0] if arguments else None
        if uri is None:
            self.respond(
                request_id, error={"code": -32602, "message": "Missing document URI."}
            )
            return
        try:
            if command == "jupyter.init":
                self.apply_full_edit(
                    uri, serialize_notebook(EMPTY_NOTEBOOK), "Initialize notebook"
                )
                self.respond(request_id, None)
            elif command == "jupyter.pairToScript":
                self.command_pair_to_script(request_id, uri)
            elif command == "jupyter.syncFromScript":
                self.command_sync_from_script(request_id, uri)
            elif command == "jupyter.clearOutputs":
                self.command_clear_outputs(request_id, uri)
            elif command == "jupyter.execute":
                threading.Thread(
                    target=self.command_execute, args=(request_id, uri), daemon=True
                ).start()
            else:
                self.respond(
                    request_id,
                    error={"code": -32601, "message": "Unknown command: " + str(command)},
                )
        except Exception as error:  # surface failures to the editor
            self.show_message("Jupyter: {}".format(error), severity=1)
            self.respond(request_id, error={"code": -32000, "message": str(error)})

    def notebook_or_error(self, request_id, uri):
        notebook, diagnostics = validate_notebook(self.document_text(uri))
        if notebook is None:
            message = diagnostics[0]["message"] if diagnostics else "Empty notebook file."
            self.show_message("Jupyter: cannot parse notebook: " + message, severity=1)
            self.respond(request_id, error={"code": -32000, "message": message})
            return None
        return notebook

    def paired_script_path(self, uri):
        notebook_path = uri_to_path(uri)
        base, _ = os.path.splitext(notebook_path)
        return base + ".py"

    def command_pair_to_script(self, request_id, uri):
        notebook = self.notebook_or_error(request_id, uri)
        if notebook is None:
            return
        script_path = self.paired_script_path(uri)
        script = notebook_to_script(notebook, os.path.basename(uri_to_path(uri)))
        with open(script_path, "w", encoding="utf-8") as file:
            file.write(script)
        self.respond(request_id, None)
        self.request(
            "window/showDocument", {"uri": path_to_uri(script_path), "takeFocus": True}
        )
        self.show_message(
            "Jupyter: wrote {}. Run cells there with the REPL, then sync back.".format(
                os.path.basename(script_path)
            )
        )

    def command_sync_from_script(self, request_id, uri):
        notebook = self.notebook_or_error(request_id, uri)
        if notebook is None:
            return
        script_path = self.paired_script_path(uri)
        if not os.path.exists(script_path):
            message = "No paired script found at {}. Use 'Edit as paired Python script' first.".format(
                script_path
            )
            self.show_message("Jupyter: " + message, severity=1)
            self.respond(request_id, error={"code": -32000, "message": message})
            return
        with open(script_path, "r", encoding="utf-8") as file:
            script_text = file.read()
        merged = merge_script_into_notebook(notebook, script_to_cells(script_text))
        self.apply_full_edit(uri, serialize_notebook(merged), "Sync notebook from script")
        self.respond(request_id, None)
        self.show_message("Jupyter: notebook synced from paired script.")

    def command_clear_outputs(self, request_id, uri):
        notebook = self.notebook_or_error(request_id, uri)
        if notebook is None:
            return
        for cell in notebook.get("cells", []):
            if isinstance(cell, dict) and cell.get("cell_type") == "code":
                cell["outputs"] = []
                cell["execution_count"] = None
        self.apply_full_edit(uri, serialize_notebook(notebook), "Clear notebook outputs")
        self.respond(request_id, None)

    def command_execute(self, request_id, uri):
        notebook_path = uri_to_path(uri)
        document = self.documents.get(uri)
        if document is not None:
            try:
                with open(notebook_path, "r", encoding="utf-8") as file:
                    on_disk = file.read()
            except OSError:
                on_disk = None
            if on_disk is not None and on_disk != document["text"]:
                message = "Save the notebook before running all cells."
                self.show_message("Jupyter: " + message, severity=2)
                self.respond(request_id, error={"code": -32000, "message": message})
                return

        jupyter = shutil.which("jupyter")
        if jupyter:
            argv = [jupyter, "nbconvert"]
        else:
            argv = [sys.executable, "-m", "nbconvert"]
        argv += ["--to", "notebook", "--execute", "--inplace", notebook_path]

        self.show_message("Jupyter: running all cells in {}...".format(
            os.path.basename(notebook_path)
        ))
        try:
            completed = subprocess.run(
                argv,
                capture_output=True,
                text=True,
                cwd=os.path.dirname(notebook_path) or None,
            )
        except OSError as error:
            self.show_message(
                "Jupyter: could not run nbconvert ({}). Install it with: "
                "pip install nbconvert nbclient ipykernel".format(error),
                severity=1,
            )
            self.respond(request_id, error={"code": -32000, "message": str(error)})
            return
        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout or "").strip()
            self.show_message(
                "Jupyter: execution failed:\n{}".format(detail[-2000:]), severity=1
            )
            self.respond(request_id, error={"code": -32000, "message": detail[-500:]})
            return
        self.respond(request_id, None)
        self.show_message(
            "Jupyter: all cells executed; outputs written to {}.".format(
                os.path.basename(notebook_path)
            )
        )

    # ------------------------------------------------------------------ run

    def run(self):
        while True:
            try:
                message = self.read_message()
            except (ValueError, EOFError):
                break
            if message is None:
                break
            if "method" in message:
                try:
                    self.handle(message)
                except SystemExit:
                    raise
                except Exception as error:
                    if message.get("id") is not None:
                        self.respond(
                            message["id"],
                            error={"code": -32603, "message": str(error)},
                        )
            # Responses to server-initiated requests (applyEdit etc.) are ignored.


if __name__ == "__main__":
    Server().run()
