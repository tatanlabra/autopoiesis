#!/usr/bin/env python3
"""Parity and security tests for Rust layer3-fastscan vs Python reference backend."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import session_recall_layer3 as l3  # noqa: E402

RUST_BIN = ROOT / "tools" / "layer3-fastscan" / "target" / "release" / "layer3-fastscan"


@unittest.skipUnless(RUST_BIN.is_file(), "layer3-fastscan release binary not built")
class Layer3RustParityTests(unittest.TestCase):
    def test_rust_and_python_parity_and_redaction(self) -> None:
        with tempfile.TemporaryDirectory() as t:
            tmp = Path(t)
            c = tmp / "claude" / "p"
            x = tmp / "codex" / "2026"
            g = tmp / "gemini" / "conv-r1" / ".system_generated" / "logs"
            for d in (c, x, g):
                d.mkdir(parents=True)

            (c / "s-c1.jsonl").write_text(
                json.dumps({
                    "type": "assistant",
                    "timestamp": "2026-12-20T10:00:00Z",
                    "message": {"content": [{"type": "text", "text": "Decidimos usar Parquet sobre 100.64.0.10 con token=" + "ghp_" + "1234567890abcdefghij123456 y data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAY="}]},
                }) + "\n",
                encoding="utf-8",
            )
            (x / "s-x1.jsonl").write_text(
                json.dumps({
                    "type": "response_item",
                    "timestamp": "2026-12-21T10:00:00Z",
                    "payload": {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "Parquet confirmado en Codex."}]},
                }) + "\n",
                encoding="utf-8",
            )
            (g / "transcript.jsonl").write_text(
                json.dumps({
                    "type": "PLANNER_RESPONSE",
                    "timestamp": "2026-12-22T10:00:00Z",
                    "response": "Parquet verificado en Gemini.",
                }) + "\n",
                encoding="utf-8",
            )

            orig = os.environ.get("PENTA_LAYER3_RUST_BIN")
            try:
                os.environ["PENTA_LAYER3_RUST_BIN"] = "off"
                r_py = l3.scan_sessions("Parquet", limit=10, oneline=True, claude_root=tmp / "claude", codex_root=tmp / "codex", gemini_root=tmp / "gemini")
                os.environ["PENTA_LAYER3_RUST_BIN"] = str(RUST_BIN)
                r_rs = l3.scan_sessions("Parquet", limit=10, oneline=True, claude_root=tmp / "claude", codex_root=tmp / "codex", gemini_root=tmp / "gemini")
            finally:
                if orig is None:
                    os.environ.pop("PENTA_LAYER3_RUST_BIN", None)
                else:
                    os.environ["PENTA_LAYER3_RUST_BIN"] = orig

            self.assertEqual(r_py["backend"], "python")
            self.assertEqual(r_rs["backend"], "rust")
            self.assertEqual(
                {(h["provider"], h["session_id"]) for h in r_py["hits"]},
                {(h["provider"], h["session_id"]) for h in r_rs["hits"]},
            )
            blob = json.dumps(r_rs, ensure_ascii=False)
            self.assertNotIn("100.64.0.10", blob)
            self.assertNotIn("ghp_", blob)
            self.assertIn("[elided]", blob)

            # Verify glued/spaced/quoted/multi-flag CLI flags, JSON-quoted passwords, macOS /Users, and needle redaction
            redacted = l3.safe_text('sshpass -pSecretPass99 mysql -u demo -p FictionalPass123 sshpass -p "quotedPass456" {"password": "JsonPass789"} /Users/alice/private')
            self.assertNotIn("SecretPass99", redacted)
            self.assertNotIn("FictionalPass123", redacted)
            self.assertNotIn("quotedPass456", redacted)
            self.assertNotIn("JsonPass789", redacted)
            self.assertNotIn("/Users/alice", redacted)
            # Benign -p flags (mkdir -p, ssh -p 2222) must NOT be over-redacted
            benign = l3.safe_text("mkdir -p src/app && ssh -p 2222 host.example.org")
            self.assertIn("mkdir -p src/app", benign)
            self.assertIn("ssh -p 2222", benign)
            secret_scan = l3.scan_sessions("sshpass -p dummyPass123", limit=5, claude_root=tmp / "claude", codex_root=tmp / "codex", gemini_root=tmp / "gemini")
            self.assertNotIn("dummyPass123", secret_scan["needle"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
