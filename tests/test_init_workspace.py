#!/usr/bin/env python3
"""End-to-end tests for scripts/init_workspace.py (external project bootstrap)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
INIT_SCRIPT = REPO_ROOT / "scripts" / "init_workspace.py"


def _run_init(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-B", str(INIT_SCRIPT), *args],
        capture_output=True,
        text=True,
        check=False,
    )


class TestInitWorkspace(unittest.TestCase):
    def test_dry_run_is_default_exposes_preview_and_writes_zero_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "user-app"
            target.mkdir()
            (target / "README.md").write_text("# My App\n", encoding="utf-8")

            res = _run_init("--target", str(target), "--level", "2", "--write-agent-rules", "AGENTS.md", "--json")
            self.assertEqual(res.returncode, 0, res.stderr)
            payload = json.loads(res.stdout)
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["mode"], "dry-run")
            self.assertEqual(payload["level"], 2)
            self.assertEqual(payload["collisions"], [])
            self.assertIn("<!-- AUTOPOIESIS:START level=2 -->", payload["rules_block_preview"])
            self.assertNotIn("<closeout.json>", payload["rules_block_preview"])
            self.assertFalse((target / ".autopoiesis").exists())
            self.assertFalse((target / "AGENTS.md").exists())

    def test_rejects_conflicting_flags_traversals_subpath_of_source_and_symlinks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "user-app"
            target.mkdir()
            outside = Path(tmp) / "outside.md"
            outside.write_text("do not touch\n", encoding="utf-8")

            # Conflicting --apply and --dry-run
            r1 = _run_init("--target", str(target), "--apply", "--dry-run", "--json")
            self.assertNotEqual(r1.returncode, 0)
            self.assertEqual(json.loads(r1.stdout)["error_code"], "conflicting_flags")

            # Path traversal in --write-agent-rules
            r2 = _run_init("--target", str(target), "--apply", "--write-agent-rules", "../escape.md", "--json")
            self.assertNotEqual(r2.returncode, 0)
            self.assertEqual(json.loads(r2.stdout)["error_code"], "invalid_path_or_args")
            self.assertFalse((Path(tmp) / "escape.md").exists())

            # Refuses to install into autopoiesis repo OR any descendant subdirectory (e.g. scripts/)
            r_root = _run_init("--target", str(REPO_ROOT), "--apply", "--json")
            self.assertNotEqual(r_root.returncode, 0)
            self.assertEqual(json.loads(r_root.stdout)["error_code"], "invalid_path_or_args")
            r_sub = _run_init("--target", str(REPO_ROOT / "scripts"), "--apply", "--json")
            self.assertNotEqual(r_sub.returncode, 0)
            self.assertEqual(json.loads(r_sub.stdout)["error_code"], "invalid_path_or_args")

            # Symlink escapes inside rules file AND nested inside .autopoiesis/scripts/
            try:
                (target / "linked_rules.md").symlink_to(outside)
                auto_dir = target / ".autopoiesis"
                auto_dir.mkdir()
                outside_dir = Path(tmp) / "outside_dir"
                outside_dir.mkdir()
                (auto_dir / "scripts").symlink_to(outside_dir)
                symlinks_supported = True
            except OSError:
                symlinks_supported = False

            if symlinks_supported:
                r3 = _run_init("--target", str(target), "--apply", "--write-agent-rules", "linked_rules.md", "--json")
                self.assertNotEqual(r3.returncode, 0)
                self.assertEqual(json.loads(r3.stdout)["error_code"], "invalid_path_or_args")
                self.assertEqual(outside.read_text(encoding="utf-8"), "do not touch\n")

                r4 = _run_init("--target", str(target), "--apply", "--json")
                self.assertNotEqual(r4.returncode, 0)
                self.assertEqual(json.loads(r4.stdout)["error_code"], "unsafe_install_path")
                self.assertEqual(list(outside_dir.iterdir()), [])

    def test_rejects_unmanaged_dir_local_collisions_and_malformed_markers_before_writing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # 1. Pre-existing unmanaged .autopoiesis/ directory must be rejected without --force
            t_unmanaged = Path(tmp) / "unmanaged"
            (t_unmanaged / ".autopoiesis").mkdir(parents=True)
            (t_unmanaged / ".autopoiesis" / "custom.txt").write_text("keep me\n", encoding="utf-8")
            r_unm = _run_init("--target", str(t_unmanaged), "--level", "1", "--apply", "--json")
            self.assertNotEqual(r_unm.returncode, 0)
            self.assertEqual(json.loads(r_unm.stdout)["error_code"], "unmanaged_install_dir")
            self.assertFalse((t_unmanaged / ".autopoiesis" / "install-manifest.json").exists())

            # 2. Malformed/nested/orphaned markers must fail BEFORE creating .autopoiesis/
            for bad_name, bad_text in [
                ("nested", "<!-- AUTOPOIESIS:START -->\na\n<!-- AUTOPOIESIS:START -->\nb\n<!-- AUTOPOIESIS:END -->\n"),
                ("orphan_end", "# Rules\n<!-- AUTOPOIESIS:END -->\n"),
                ("reversed", "<!-- AUTOPOIESIS:END -->\n<!-- AUTOPOIESIS:START -->\n"),
            ]:
                t_bad = Path(tmp) / f"bad-{bad_name}"
                t_bad.mkdir()
                (t_bad / "AGENTS.md").write_text(bad_text, encoding="utf-8")
                r_bad = _run_init("--target", str(t_bad), "--level", "1", "--apply", "--write-agent-rules", "AGENTS.md", "--json")
                self.assertNotEqual(r_bad.returncode, 0, bad_name)
                self.assertEqual(json.loads(r_bad.stdout)["error_code"], "malformed_rules_markers")
                self.assertFalse((t_bad / ".autopoiesis").exists(), f"partial write left behind for {bad_name}")

            # 3. Locally modified managed file must be flagged in collisions and rejected on --apply without --force
            t_col = Path(tmp) / "collision"
            t_col.mkdir()
            self.assertEqual(_run_init("--target", str(t_col), "--level", "1", "--apply", "--json").returncode, 0)
            guard = t_col / ".autopoiesis" / "scripts" / "closeout_tree_guard.py"
            guard.write_text(guard.read_text(encoding="utf-8") + "\n# local edit\n", encoding="utf-8")
            r_col = _run_init("--target", str(t_col), "--level", "1", "--apply", "--json")
            self.assertNotEqual(r_col.returncode, 0)
            self.assertEqual(json.loads(r_col.stdout)["error_code"], "local_collisions")
            # Standalone --verify must also reject tampered files before executing them
            r_tamper = _run_init("--target", str(t_col), "--level", "1", "--verify", "--json")
            self.assertNotEqual(r_tamper.returncode, 0)
            self.assertFalse(json.loads(r_tamper.stdout)["ok"])

    def test_apply_levels_1_to_3_and_verify_without_pycache(self) -> None:
        for level, expected_file in [
            (1, "scripts/closeout_tree_guard.py"),
            (2, "scripts/anti_funes_shadow.py"),
            (3, "scripts/model_self_diagnosis.py"),
        ]:
            with tempfile.TemporaryDirectory() as tmp:
                target = Path(tmp) / f"proj-l{level}"
                target.mkdir()

                res = _run_init("--target", str(target), "--level", str(level), "--apply", "--verify", "--json")
                self.assertEqual(res.returncode, 0, f"level={level} stderr={res.stderr}\nstdout={res.stdout}")
                payload = json.loads(res.stdout)
                self.assertTrue(payload["ok"])
                self.assertEqual(payload["mode"], "apply")
                self.assertEqual(payload["level"], level)
                self.assertTrue(payload["verification"]["ok"], payload["verification"])

                install_dir = target / ".autopoiesis"
                self.assertTrue((install_dir / expected_file).is_file())
                # Verify must not pollute .autopoiesis/scripts with __pycache__
                self.assertFalse((install_dir / "scripts" / "__pycache__").exists())
                manifest = json.loads((install_dir / "install-manifest.json").read_text(encoding="utf-8"))
                self.assertEqual(manifest["level"], level)
                self.assertGreaterEqual(len(manifest["files"]), 3)

                # Standalone --verify also passes cleanly
                r_v = _run_init("--target", str(target), "--level", str(level), "--verify", "--json")
                self.assertEqual(r_v.returncode, 0, r_v.stdout)
                self.assertEqual(json.loads(r_v.stdout)["mode"], "verify")
                self.assertFalse((install_dir / "scripts" / "__pycache__").exists())

    def test_write_agent_rules_preserves_existing_text_and_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "existing-repo"
            target.mkdir()
            agents_md = target / "AGENTS.md"
            original = "# Custom Team Rules\n\nNever deploy on Friday.\n"
            agents_md.write_text(original, encoding="utf-8")

            r1 = _run_init("--target", str(target), "--level", "1", "--apply", "--write-agent-rules", "AGENTS.md", "--json")
            self.assertEqual(r1.returncode, 0, r1.stderr)
            content1 = agents_md.read_text(encoding="utf-8")
            self.assertIn("Never deploy on Friday.", content1)
            self.assertEqual(content1.count("<!-- AUTOPOIESIS:START"), 1)
            self.assertEqual(content1.count("<!-- AUTOPOIESIS:END -->"), 1)
            self.assertIn("level=1", content1)

            # Upgrade to level 2 must replace the block in place without duplicating markers or losing user text
            r2 = _run_init("--target", str(target), "--level", "2", "--apply", "--write-agent-rules", "AGENTS.md", "--json")
            self.assertEqual(r2.returncode, 0, r2.stderr)
            content2 = agents_md.read_text(encoding="utf-8")
            self.assertIn("Never deploy on Friday.", content2)
            self.assertEqual(content2.count("<!-- AUTOPOIESIS:START"), 1)
            self.assertEqual(content2.count("<!-- AUTOPOIESIS:END -->"), 1)
            self.assertIn("level=2", content2)
            self.assertIn("anti_funes_shadow.py", content2)

    def test_g7_gitignore_example_closeout_layer3_and_install_skills(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "ext-repo"
            target.mkdir()
            res = _run_init(
                "--target", str(target),
                "--level", "3",
                "--install-skills", ".agents/skills",
                "--apply", "--verify", "--json",
            )
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            payload = json.loads(res.stdout)
            self.assertTrue(payload["ok"])
            self.assertTrue((target / ".autopoiesis" / ".gitignore").is_file())
            self.assertIn("memory/", (target / ".autopoiesis" / ".gitignore").read_text(encoding="utf-8"))
            self.assertTrue((target / ".autopoiesis" / "examples" / "closeout.example.json").is_file())
            self.assertTrue((target / ".autopoiesis" / "scripts" / "session_recall_layer3.py").is_file())
            self.assertFalse((target / ".autopoiesis" / "scripts" / "memory_blocks_compiler.py").exists())
            hooks_txt = (target / ".autopoiesis" / "examples" / "hooks-telemetry-template.json").read_text(encoding="utf-8")
            self.assertNotIn("<REPO_ROOT>", hooks_txt)
            self.assertIn("PENTA_SAFE_REPO_BUCKETS=ext-repo", hooks_txt)
            for sk in ("autopoiesis-guards", "autopoiesis-memory", "autopoiesis-watch"):
                self.assertTrue((target / ".agents" / "skills" / sk / "SKILL.md").is_file())
            # P11: verify real CLI commands documented in all 3 skills execute cleanly from installed workspace
            empty_l3 = Path(tmp) / "empty_l3"
            empty_l3.mkdir()
            for cmd in (
                [sys.executable, "-B", str(target / ".autopoiesis/scripts/scan_secret_literals.py"), str(target / ".autopoiesis/scripts")],
                [sys.executable, "-B", str(target / ".autopoiesis/scripts/closeout_tree_guard.py"), "--tree", str(target / ".autopoiesis/examples/closeout.example.json"), "--json"],
                [sys.executable, "-B", str(target / ".autopoiesis/scripts/anti_funes_shadow.py"), "retentive-block", "--db", str(target / ".autopoiesis/memory/shadow.sqlite3"), "--max-bytes", "2048"],
                [sys.executable, "-B", str(target / ".autopoiesis/scripts/session_recall_layer3.py"), "sessions", "--limit", "5", "--claude-root", str(empty_l3), "--codex-root", str(empty_l3), "--gemini-root", str(empty_l3)],
                [sys.executable, "-B", str(target / ".autopoiesis/scripts/session_recall_layer3.py"), "scan", "rollback", "--limit", "5", "--claude-root", str(empty_l3), "--codex-root", str(empty_l3), "--gemini-root", str(empty_l3)],
                [sys.executable, "-B", str(target / ".autopoiesis/scripts/model_self_diagnosis.py"), "record", "--performance-log", str(target / ".autopoiesis/memory/model-performance.jsonl"), "--arm", "claude:sonnet:medium:review", "--outcome", "success", "--cluster", "c1", "--evidence-ref", "test:pytest#5/5", "--json"],
            ):
                p_cmd = subprocess.run(cmd, capture_output=True, text=True, check=False)
                self.assertEqual(p_cmd.returncode, 0, f"Skill command failed: {cmd}\n{p_cmd.stdout}\n{p_cmd.stderr}")
            # Codex regression: locally modified skill must trigger collision without --force
            sk_path = target / ".agents" / "skills" / "autopoiesis-guards" / "SKILL.md"
            sk_path.write_text(sk_path.read_text(encoding="utf-8") + "\n# local edit\n", encoding="utf-8")
            r_col = _run_init("--target", str(target), "--level", "3", "--install-skills", ".agents/skills", "--apply", "--json")
            self.assertNotEqual(r_col.returncode, 0)
            self.assertEqual(json.loads(r_col.stdout)["error_code"], "local_collisions")
            # Standalone verify must also reject tampered skills
            r_tamper = _run_init("--target", str(target), "--level", "3", "--verify", "--json")
            self.assertNotEqual(r_tamper.returncode, 0)


if __name__ == "__main__":
    unittest.main()
