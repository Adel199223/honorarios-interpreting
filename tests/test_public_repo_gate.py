import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.build_public_candidate import build_public_candidate
from scripts.create_intake import load_profiles
from scripts.generate_pdf import load_json, resolve_json_path
from scripts.public_release_gate import analyze_public_readiness
from scripts.public_repo_gate import CandidateFile, analyze_candidates, analyze_hook_config


ROOT = Path(__file__).resolve().parents[1]


class PublicRepoGateTests(unittest.TestCase):
    def write_public_metadata(self, root: Path) -> None:
        (root / ".github" / "workflows").mkdir(parents=True)
        (root / "README.md").write_text("Synthetic public candidate.", encoding="utf-8")
        (root / "LICENSE").write_text("MIT License\n", encoding="utf-8")
        (root / "SECURITY.md").write_text("Report security issues privately.", encoding="utf-8")
        (root / "CONTRIBUTING.md").write_text("Use synthetic fixtures only.", encoding="utf-8")
        (root / ".github" / "workflows" / "python-package.yml").write_text("name: test\n", encoding="utf-8")

    def test_blocks_local_runtime_paths(self):
        report = analyze_candidates([
            CandidateFile("config/gmail.local.json", b"{}"),
            CandidateFile("output/email-drafts/example.draft.json", b"{}"),
            CandidateFile("data/service-profiles.json", b"{}"),
        ])

        self.assertEqual(report["status"], "blocked")
        self.assertEqual(len(report["path_blockers"]), 3)

    def test_blocks_sensitive_content(self):
        access_token = ("ya29." + "privateAccessTokenValue").encode("utf-8")
        court_email = ("beja.ministeriopublico@" + "tribunais.org.pt").encode("utf-8")

        report = analyze_candidates([
            CandidateFile("README.md", b"token=" + access_token + b"\n"),
            CandidateFile("docs/example.md", b"recipient=" + court_email + b"\n"),
        ])

        self.assertEqual(report["status"], "blocked")
        kinds = {finding["kind"] for finding in report["content_findings"]}
        self.assertIn("google_access_token", kinds)
        self.assertIn("real_court_email", kinds)

    def test_oauth_token_locks_are_private_while_dependency_lock_remains_public(self):
        locks = ['config/gmail-token.local.oauth.lock', 'config/custom-session.oauth.lock']
        report = analyze_candidates([CandidateFile(name, b'') for name in locks] + [CandidateFile('uv.lock', b'version = 1')])
        self.assertEqual(report['status'], 'blocked')
        self.assertEqual({row['path'] for row in report['path_blockers']}, set(locks))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.write_public_metadata(root)
            (root / 'config').mkdir()
            for name in locks:
                (root / name).write_text('', encoding='utf-8')
            (root / 'uv.lock').write_text('version = 1', encoding='utf-8')
            readiness = analyze_public_readiness(root, require_git=False)
        self.assertFalse(readiness['public_ready'])
        self.assertEqual(set(readiness['blocked_paths']), set(locks))

    def test_allows_synthetic_public_fixtures(self):
        report = analyze_candidates([
            CandidateFile("config/gmail.example.json", b'{"client_secret": "example-client-secret"}'),
            CandidateFile("data/court-emails.example.json", b'{"email": "court@example.test"}'),
        ])

        self.assertEqual(report["status"], "ready")
        self.assertFalse(report["path_blockers"])
        self.assertFalse(report["content_findings"])

    def test_hook_config_gate_passes_when_precommit_runs_staged_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git", "init"], cwd=root, capture_output=True, text=True, check=True)
            hook_dir = root / ".githooks"
            hook_dir.mkdir()
            (hook_dir / "pre-commit").write_text("#!/bin/sh\npython scripts/public_repo_gate.py --staged\n", encoding="utf-8")
            subprocess.run(["git", "config", "core.hooksPath", ".githooks"], cwd=root, capture_output=True, text=True, check=True)

            report = analyze_hook_config(root)

        self.assertEqual(report["status"], "ready", report)
        self.assertTrue(report["hook_configured"], report)
        self.assertEqual(report["hooks_path"], ".githooks")
        self.assertTrue(report["pre_commit_hook_present"])
        self.assertTrue(report["staged_gate_wired"])
        self.assertFalse(report["send_allowed"])

    def test_hook_config_gate_blocks_missing_or_custom_hooks_without_leaking_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git", "init"], cwd=root, capture_output=True, text=True, check=True)
            private_hook_path = root / "private-hooks"
            subprocess.run(["git", "config", "core.hooksPath", str(private_hook_path)], cwd=root, capture_output=True, text=True, check=True)

            report = analyze_hook_config(root)

        dumped = json.dumps(report, sort_keys=True)
        self.assertEqual(report["status"], "blocked", report)
        self.assertFalse(report["hook_configured"], report)
        self.assertEqual(report["hooks_path"], "[custom]")
        self.assertFalse(report["pre_commit_hook_present"])
        self.assertNotIn(str(private_hook_path), dumped)
        self.assertNotIn("C:\\Users", dumped)
        self.assertFalse(report["send_allowed"])

    def test_public_release_gate_blocks_real_reference_overlay_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.write_public_metadata(root)
            data_dir = root / "data"
            data_dir.mkdir()
            for relative in [
                "data/court-emails.json",
                "data/known-destinations.json",
                "data/service-profiles.json",
            ]:
                (root / relative).write_text("{}", encoding="utf-8")

            report = analyze_public_readiness(root, require_git=False)

        self.assertFalse(report["public_ready"])
        for relative in [
            "data/court-emails.json",
            "data/known-destinations.json",
            "data/service-profiles.json",
        ]:
            with self.subTest(relative=relative):
                self.assertIn(relative, report["blocked_paths"])

    def test_public_release_gate_skips_runtime_dirs_before_file_stat(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.write_public_metadata(root)
            runtime_dir = root / "tmp" / "report-build" / "node_modules"
            runtime_dir.mkdir(parents=True)
            inaccessible = runtime_dir / "opencollective-postinstall"
            inaccessible.write_text("synthetic runtime artifact", encoding="utf-8")
            original_is_file = Path.is_file

            def guarded_is_file(path: Path) -> bool:
                if path == inaccessible:
                    raise PermissionError("synthetic inaccessible runtime artifact")
                return original_is_file(path)

            with patch.object(Path, "is_file", guarded_is_file):
                report = analyze_public_readiness(root, require_git=False)

        self.assertNotIn("tmp/report-build/node_modules/opencollective-postinstall", report["blocked_paths"])
        self.assertFalse(report["content_findings"], report)

    def test_public_candidate_writes_reference_examples_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "candidate"

            result = build_public_candidate(ROOT, target)

            self.assertTrue(result["gate"]["public_ready"], result["gate"])
            for name in [
                "court-emails",
                "known-destinations",
                "service-profiles",
            ]:
                with self.subTest(name=name):
                    self.assertTrue((target / "data" / f"{name}.example.json").exists())
                    self.assertFalse((target / "data" / f"{name}.json").exists())

    def test_default_json_reads_fall_back_to_example_fixtures(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            profile_path = root / "config" / "profile.json"
            profile_example_path = root / "config" / "profile.example.json"
            profiles_path = root / "data" / "service-profiles.json"
            profiles_example_path = root / "data" / "service-profiles.example.json"
            profile_example_path.parent.mkdir(parents=True)
            profiles_example_path.parent.mkdir(parents=True)
            profile_example_path.write_text(json.dumps({"applicant_name": "Example Applicant"}), encoding="utf-8")
            profiles_example_path.write_text(json.dumps({"example": {"payment_entity": "Example Court"}}), encoding="utf-8")

            self.assertEqual(resolve_json_path(profile_path), profile_example_path)
            self.assertEqual(load_json(profile_path)["applicant_name"], "Example Applicant")
            self.assertEqual(load_profiles(profiles_path)["example"]["payment_entity"], "Example Court")

    def test_blocks_antigravity_private_overlays_and_allows_public_skills_and_hooks(self):
        blocked = analyze_candidates([
            CandidateFile("GEMINI.md", b"# local"),
            CandidateFile("data/.paper-submissions.lock", b""),
            CandidateFile("data/.gmail-create-attempts.lock", b""),
            CandidateFile(".codex/state.json", b"{}"),
            CandidateFile(".playwright-cli/log.txt", b"log"),
        ])
        self.assertEqual(blocked["status"], "blocked")
        self.assertEqual(len(blocked["path_blockers"]), 5)

        allowed = analyze_candidates([
            CandidateFile(".agents/skills/honorarios-request-workflow/SKILL.md", b"# Workflow Skill\nUse synthetic paths.\n"),
            CandidateFile(".agents/hooks/guard_command.py", b"print('{\"decision\": \"allow\"}')\n"),
        ])
        self.assertTrue(allowed["public_repo_ready"], allowed)
        self.assertEqual(allowed["blocker_count"], 0)

        for gemini_key in ("AIza" + ("0" * 35), "AQ." + ("A" * 50)):
            blocked_key = analyze_candidates([
                CandidateFile("docs/snippet.md", f"key={gemini_key}\n".encode("utf-8")),
            ])
            self.assertEqual(blocked_key["status"], "blocked")
            self.assertEqual(blocked_key["content_findings"][0]["kind"], "gemini_api_key")

    def test_blocks_real_nuipc_comarca_in_outgoing_diff_and_forbids_backup_refs(self):
        import subprocess
        from scripts.public_repo_gate import analyze_outgoing, is_forbidden_push_ref

        self.assertTrue(is_forbidden_push_ref("backup/pre-privacy-scrub-20261204"))
        self.assertTrue(is_forbidden_push_ref("refs/heads/pre-privacy-scrub"))
        self.assertFalse(is_forbidden_push_ref("feat/decisions-intake-privacy-hardening"))

        blocked_nuipc = analyze_candidates([
            CandidateFile("tests/new_leak.py", b"CASE = '144/26.0ABCDE'\n"),
        ])
        self.assertEqual(blocked_nuipc["status"], "blocked")
        self.assertEqual(blocked_nuipc["content_findings"][0]["kind"], "real_nuipc_case_number")

        allowed_synth = analyze_candidates([
            CandidateFile("tests/new_ok.py", b"CASE = '144/26.0TSTXX'\n"),
        ])
        self.assertEqual(allowed_synth["status"], "ready")

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.email", "test@example.invalid"], cwd=repo, check=True)
            subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo, check=True)
            (repo / "tests").mkdir()
            (repo / "tests" / "ok.py").write_text("C = '1/26.0TSTXX'\n", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-m", "base"], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "update-ref", "refs/remotes/origin/main", "HEAD"], cwd=repo, check=True)

            (repo / "tests" / "ok.py").write_text("C = '1/26.0T8BJA'\n", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-m", "leak"], cwd=repo, check=True, capture_output=True)

            out = analyze_outgoing(repo)
            self.assertEqual(out["status"], "blocked")
            self.assertEqual(out["content_findings"][0]["kind"], "real_nuipc_case_number")


if __name__ == "__main__":
    unittest.main()
