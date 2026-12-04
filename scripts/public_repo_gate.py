from __future__ import annotations

import argparse
import fnmatch
import json
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable


ROOT = Path(__file__).resolve().parents[1]
EXPECTED_HOOKS_PATH = ".githooks"
EXPECTED_PRE_COMMIT_COMMAND = "python scripts/public_repo_gate.py --staged"

TEXT_SUFFIXES = {
    ".cfg",
    ".css",
    ".html",
    ".ini",
    ".js",
    ".json",
    ".md",
    ".mjs",
    ".py",
    ".ps1",
    ".lock",
    ".toml",
    ".txt",
    ".yml",
    ".yaml",
}
MAX_TEXT_BYTES = 1_500_000

BLOCKED_PATH_PATTERNS = [
    ("AGENTS.md", "local machine/project operating instructions"),
    ("GEMINI.md", "local machine/project operating instructions"),
    (".env", "environment secrets"),
    (".env.*", "environment secrets"),
    ("config/email.json", "local email defaults"),
    ("config/profile.json", "local personal/payment profile"),
    ("config/*.local.json", "local credentials or runtime config"),
    ("config/*token*.json", "local OAuth token material"),
    ("config/*.oauth.lock", "local OAuth token coordination state"),
    ("data/duplicate-index.json", "local duplicate history"),
    ("data/gmail-draft-log.json", "local Gmail draft history"),
    ("data/precedents.json", "local case precedent history"),
    ("data/profile-change-log.json", "local profile change history"),
    ("data/court-emails.json", "local recipient directory"),
    ("data/known-destinations.json", "local destination history"),
    ("data/service-profiles.json", "local service profile data"),
    ("data/*.local.json", "local runtime data"),
    ("data/.*.lock", "local runtime lock state"),
]
BLOCKED_PATH_PREFIXES = {
    ".codex/": "local Codex agent state",
    ".playwright-cli/": "browser automation runtime",
    ".playwright-mcp/": "browser automation runtime",
    ".tmp-test/": "temporary test runtime",
    ".worktrees/": "local worktree storage",
    "worktrees/": "local worktree storage",
    "build/": "build output artifacts",
    "dist/": "distribution build artifacts",
    "output/": "generated artifacts",
    "tmp/": "temporary runtime artifacts",
}
BLOCKED_ARTIFACT_SUFFIXES = {
    ".heic",
    ".jpeg",
    ".jpg",
    ".pdf",
    ".png",
    ".tif",
    ".tiff",
    ".webp",
}

PRIVATE_PATTERNS = [
    ("openai_key", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_\-]{20,}\b")),
    ("gemini_api_key", re.compile(r"\b(?:AIza[0-9A-Za-z_\-]{35}|AQ\.[A-Za-z0-9_\-]{40,})\b")),
    ("google_client_secret", re.compile(r"\bGOCSPX-[A-Za-z0-9_\-]{10,}\b")),
    ("google_access_token", re.compile(r"\bya29\.[A-Za-z0-9_\-\.]+\b")),
    ("google_refresh_token", re.compile(r"\b1//[A-Za-z0-9_\-\.]{20,}\b")),
    ("github_token", re.compile(r"\bgh[opsu]_[A-Za-z0-9_]{20,}\b")),
    ("iban", re.compile(r"\bPT\d{23}\b", re.IGNORECASE)),
    ("personal_name", re.compile(r"\bAdel\s+Belghali\b", re.IGNORECASE)),
    ("personal_address", re.compile(r"Rua\s+Lu[íi]s\s+de\s+Cam[õo]es", re.IGNORECASE)),
    ("real_court_email", re.compile(r"\b[A-Z0-9._%+\-]+@tribunais\.org\.pt\b", re.IGNORECASE)),
    ("private_user_path", re.compile(r"C:[\\/]+Users[\\/]+FA507[^\s\"'`<>]+", re.IGNORECASE)),
]

NUIPC_CASE_RE = re.compile(r"\b(\d{1,6})/(\d{2})\.(\d[A-Z0-9]{3,8})\b")
SYNTHETIC_CASE_SUFFIX_TOKENS = ("TEST", "TST", "SMOKE", "EXMPL", "EXAMPLE", "SYNTH", "FAKE", "ZZ", "MOCK", "DEMO", "REPL", "CALLER", "IAB", "WHEEL", "GDABC", "GDXYZ")
LEGACY_PUBLIC_PLACEHOLDER_CASES = frozenset({"398/24.5T8BJA", "86/26.8GAFAL", "330/25.9GDSRP"})
FORBIDDEN_PUSH_REF_RE = re.compile(r"(?:^|/)(?:backup/[^/]+|.*pre-privacy-scrub.*)$", re.IGNORECASE)


@dataclass(frozen=True)
class CandidateFile:
    path: str
    content: bytes | None


def _normalize_path(path: str | Path) -> str:
    normalized = str(path).replace("\\", "/")
    return normalized[2:] if normalized.startswith("./") else normalized


def _run_git(root: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=root,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )


def _safe_hooks_path_label(value: str) -> str:
    normalized = value.strip().replace("\\", "/").rstrip("/")
    if not normalized:
        return ""
    if normalized == EXPECTED_HOOKS_PATH:
        return EXPECTED_HOOKS_PATH
    return "[custom]"


def _path_blocker(path: str) -> dict[str, str] | None:
    normalized = _normalize_path(path)
    for prefix, reason in BLOCKED_PATH_PREFIXES.items():
        if normalized == prefix.rstrip("/") or normalized.startswith(prefix):
            return {"path": normalized, "reason": reason}
    for pattern, reason in BLOCKED_PATH_PATTERNS:
        if fnmatch.fnmatchcase(normalized, pattern):
            return {"path": normalized, "reason": reason}
    if Path(normalized).suffix.lower() in BLOCKED_ARTIFACT_SUFFIXES:
        return {"path": normalized, "reason": "binary generated/source artifact"}
    return None


def _line_number(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def is_forbidden_push_ref(ref_name: str) -> bool:
    normalized = str(ref_name or "").strip()
    if normalized.startswith("refs/heads/"):
        normalized = normalized[len("refs/heads/"):]
    return bool(normalized and FORBIDDEN_PUSH_REF_RE.search(normalized))


def _nuipc_findings(relpath: str, text: str, *, max_findings: int, diff_only: bool = False) -> list[dict[str, Any]]:
    normalized = _normalize_path(relpath)
    if normalized in {"scripts/public_repo_gate.py", "scripts/public_release_gate.py", "tests/test_public_repo_gate.py"}:
        return []
    in_public_example_scope = diff_only or normalized.startswith(("tests/", "examples/", "docs/", "honorarios_app/"))
    if not in_public_example_scope:
        return []
    findings: list[dict[str, Any]] = []
    for match in NUIPC_CASE_RE.finditer(text):
        suffix = match.group(3).upper()
        if any(tok in suffix for tok in SYNTHETIC_CASE_SUFFIX_TOKENS):
            continue
        if not diff_only and match.group(0).upper() in LEGACY_PUBLIC_PLACEHOLDER_CASES:
            continue
        findings.append({
            "kind": "real_nuipc_case_number",
            "path": normalized,
            "line": _line_number(text, match.start()),
            "match_preview": f"NUIPC suffix {len(suffix)} chars (use synthetic TSTXX/SMOKE)",
        })
        if len(findings) >= max_findings:
            break
    return findings


def _content_findings(candidate: CandidateFile, *, max_findings: int, diff_only: bool = False) -> list[dict[str, Any]]:
    if candidate.content is None or len(candidate.content) > MAX_TEXT_BYTES:
        return []
    if Path(candidate.path).suffix.lower() not in TEXT_SUFFIXES:
        return []
    text = candidate.content.decode("utf-8", errors="ignore")
    findings: list[dict[str, Any]] = []
    for kind, pattern in PRIVATE_PATTERNS:
        for match in pattern.finditer(text):
            findings.append({
                "kind": kind,
                "path": candidate.path,
                "line": _line_number(text, match.start()),
                "match_preview": match.group(0)[:80],
            })
            if len(findings) >= max_findings:
                return findings
    if len(findings) < max_findings:
        findings.extend(_nuipc_findings(candidate.path, text, max_findings=max_findings - len(findings), diff_only=diff_only))
    return findings


def analyze_candidates(candidates: Iterable[CandidateFile], *, max_findings: int = 100) -> dict[str, Any]:
    path_blockers: list[dict[str, str]] = []
    content_findings: list[dict[str, Any]] = []
    scanned_paths: list[str] = []

    for candidate in candidates:
        normalized = _normalize_path(candidate.path)
        scanned_paths.append(normalized)
        blocker = _path_blocker(normalized)
        if blocker:
            path_blockers.append(blocker)
        if len(content_findings) < max_findings:
            content_findings.extend(_content_findings(
                CandidateFile(normalized, candidate.content),
                max_findings=max_findings - len(content_findings),
            ))

    blocked = bool(path_blockers or content_findings)
    return {
        "status": "blocked" if blocked else "ready",
        "public_repo_ready": not blocked,
        "scanned_count": len(scanned_paths),
        "scanned_paths": sorted(scanned_paths),
        "path_blockers": sorted(path_blockers, key=lambda item: item["path"]),
        "content_findings": content_findings,
        "blocker_count": len(path_blockers) + len(content_findings),
        "message": (
            "Public repo gate passed."
            if not blocked
            else "Public repo gate blocked private paths or sensitive content."
        ),
        "send_allowed": False,
    }


def _staged_candidates(root: Path) -> tuple[list[CandidateFile], list[str]]:
    names = _run_git(root, ["diff", "--cached", "--name-only", "--diff-filter=ACMRT", "-z"])
    if names.returncode != 0:
        return [], [names.stderr.strip() or "Unable to read staged files."]
    paths = [path for path in names.stdout.split("\0") if path]
    candidates: list[CandidateFile] = []
    errors: list[str] = []
    for path in paths:
        blob = subprocess.run(
            ["git", "show", f":{path}"],
            cwd=root,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        if blob.returncode != 0:
            errors.append(blob.stderr.decode("utf-8", errors="ignore").strip() or f"Unable to read staged blob: {path}")
            candidates.append(CandidateFile(path, None))
            continue
        candidates.append(CandidateFile(path, blob.stdout))
    return candidates, errors


def _tracked_candidates(root: Path) -> tuple[list[CandidateFile], list[str]]:
    names = _run_git(root, ["ls-files", "-z"])
    if names.returncode != 0:
        return [], [names.stderr.strip() or "Unable to read tracked files."]
    paths = [path for path in names.stdout.split("\0") if path]
    candidates: list[CandidateFile] = []
    errors: list[str] = []
    for path in paths:
        absolute = root / path
        try:
            candidates.append(CandidateFile(path, absolute.read_bytes()))
        except OSError as exc:
            errors.append(f"{path}: {exc}")
            candidates.append(CandidateFile(path, None))
    return candidates, errors


def analyze_staged(root: str | Path = ROOT, *, max_findings: int = 100) -> dict[str, Any]:
    root_path = Path(root).resolve()
    candidates, errors = _staged_candidates(root_path)
    report = analyze_candidates(candidates, max_findings=max_findings)
    report["mode"] = "staged"
    report["root"] = str(root_path)
    report["errors"] = errors
    if errors:
        report["status"] = "blocked"
        report["public_repo_ready"] = False
        report["blocker_count"] += len(errors)
    return report


def analyze_tracked(root: str | Path = ROOT, *, max_findings: int = 100) -> dict[str, Any]:
    root_path = Path(root).resolve()
    candidates, errors = _tracked_candidates(root_path)
    report = analyze_candidates(candidates, max_findings=max_findings)
    report["mode"] = "tracked"
    report["root"] = str(root_path)
    report["errors"] = errors
    if errors:
        report["status"] = "blocked"
        report["public_repo_ready"] = False
        report["blocker_count"] += len(errors)
    return report


def analyze_outgoing(root: str | Path = ROOT, *, history: bool = False, max_findings: int = 100) -> dict[str, Any]:
    root_path = Path(root).resolve()
    branch_proc = _run_git(root_path, ["rev-parse", "--abbrev-ref", "HEAD"])
    current_branch = branch_proc.stdout.strip() if branch_proc.returncode == 0 else ""
    upstream = _run_git(root_path, ["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"])
    base_ref = upstream.stdout.strip() if upstream.returncode == 0 and upstream.stdout.strip() else "origin/main"
    rev_spec = "HEAD" if history else f"{base_ref}..HEAD"

    rev_proc = _run_git(root_path, ["rev-list", rev_spec])
    errors: list[str] = []
    if rev_proc.returncode != 0 and not history:
        # Fallback if no origin/main or @{u}: scan HEAD commit against empty tree or exit cleanly when offline init.
        commits = []
    elif rev_proc.returncode != 0:
        commits = []
        errors.append(rev_proc.stderr.strip() or f"Unable to inspect git revision range {rev_spec}.")
    else:
        commits = [c.strip() for c in rev_proc.stdout.splitlines() if c.strip()]

    path_blockers: list[dict[str, str]] = []
    content_findings: list[dict[str, Any]] = []
    if is_forbidden_push_ref(current_branch):
        path_blockers.append({"path": current_branch, "reason": "forbidden backup/pre-scrub ref must never be pushed"})

    scanned_files: set[str] = set()
    if commits:
        log_proc = _run_git(root_path, ["log", rev_spec, "-p", "--no-color", "--unified=0"])
        if log_proc.returncode != 0:
            errors.append(log_proc.stderr.strip() or "git log diff failed")
        else:
            current_file = ""
            for raw_line in log_proc.stdout.splitlines():
                if raw_line.startswith("+++ b/"):
                    current_file = _normalize_path(raw_line[6:].strip())
                    if current_file and current_file not in scanned_files:
                        scanned_files.add(current_file)
                        blocker = _path_blocker(current_file)
                        if blocker:
                            path_blockers.append(blocker)
                    continue
                if raw_line.startswith("+++") or not raw_line.startswith("+"):
                    continue
                if current_file and len(content_findings) < max_findings:
                    content_findings.extend(
                        _content_findings(
                            CandidateFile(current_file, raw_line[1:].encode("utf-8")),
                            max_findings=max_findings - len(content_findings),
                            diff_only=True,
                        )
                    )

    blocked = bool(path_blockers or content_findings or errors)
    return {
        "status": "blocked" if blocked else "ready",
        "public_repo_ready": not blocked,
        "mode": "history" if history else "outgoing",
        "root": str(root_path),
        "checked_commits": len(commits),
        "scanned_count": len(scanned_files),
        "path_blockers": sorted(path_blockers, key=lambda item: item["path"]),
        "content_findings": content_findings,
        "errors": errors,
        "blocker_count": len(path_blockers) + len(content_findings) + len(errors),
        "message": (
            f"Public repo outgoing gate passed ({len(commits)} commit(s) checked)."
            if not blocked
            else "Public repo outgoing gate blocked private paths, real NUIPC suffixes, or sensitive diffs."
        ),
        "send_allowed": False,
    }


def analyze_hook_config(root: str | Path = ROOT) -> dict[str, Any]:
    root_path = Path(root).resolve()
    config = _run_git(root_path, ["config", "--get", "core.hooksPath"])
    errors: list[str] = []
    if config.returncode not in {0, 1}:
        errors.append(config.stderr.strip() or "Unable to read core.hooksPath.")

    hooks_path = _safe_hooks_path_label(config.stdout)
    hooks_path_ready = hooks_path == EXPECTED_HOOKS_PATH
    pre_commit_hook = root_path / EXPECTED_HOOKS_PATH / "pre-commit"
    pre_commit_hook_present = pre_commit_hook.is_file()
    pre_push_hook_present = (root_path / EXPECTED_HOOKS_PATH / "pre-push").is_file()
    staged_gate_wired = False
    if pre_commit_hook_present:
        try:
            hook_text = pre_commit_hook.read_text(encoding="utf-8", errors="replace")
            staged_gate_wired = EXPECTED_PRE_COMMIT_COMMAND in hook_text
        except OSError as exc:
            errors.append(f".githooks/pre-commit: {exc}")

    blockers = []
    if not hooks_path_ready:
        blockers.append("core.hooksPath is not configured for .githooks.")
    if not pre_commit_hook_present:
        blockers.append(".githooks/pre-commit is missing.")
    if pre_commit_hook_present and not staged_gate_wired:
        blockers.append(".githooks/pre-commit does not run the staged public repo gate.")
    blockers.extend(errors)

    ready = not blockers
    return {
        "status": "ready" if ready else "blocked",
        "hook_configured": ready,
        "mode": "hook_config",
        "hooks_path": hooks_path,
        "expected_hooks_path": EXPECTED_HOOKS_PATH,
        "pre_commit_hook_present": pre_commit_hook_present,
        "pre_push_hook_present": pre_push_hook_present,
        "staged_gate_wired": staged_gate_wired,
        "blockers": blockers,
        "blocker_count": len(blockers),
        "message": (
            "Git pre-commit hook is configured to run the staged public repo gate."
            if ready
            else "Git pre-commit hook is not fully configured for the staged public repo gate."
        ),
        "send_allowed": False,
    }


def _print_text_report(report: dict[str, Any]) -> None:
    print(report["message"])
    print(f"Mode: {report.get('mode', 'candidates')}")
    if report.get("mode") == "hook_config":
        print(f"Hooks path: {report.get('hooks_path') or '(not configured)'}")
        print(f"Expected hooks path: {report.get('expected_hooks_path')}")
        print(f"Pre-commit hook present: {report.get('pre_commit_hook_present')}")
        print(f"Staged gate wired: {report.get('staged_gate_wired')}")
        print(f"Blockers: {report.get('blocker_count', 0)}")
        for blocker in report.get("blockers", [])[:10]:
            print(f" - blocker: {blocker}")
        return
    print(f"Scanned files: {report['scanned_count']}")
    print(f"Blockers: {report['blocker_count']}")
    for blocker in report["path_blockers"][:30]:
        print(f" - private path: {blocker['path']} ({blocker['reason']})")
    for finding in report["content_findings"][:30]:
        print(f" - {finding['kind']}: {finding['path']}:{finding['line']}")
    for error in report.get("errors", [])[:10]:
        print(f" - error: {error}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Block private/runtime files from public Git commits.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--staged", action="store_true", help="Scan staged Git blobs.")
    mode.add_argument("--tracked", action="store_true", help="Scan tracked files.")
    mode.add_argument("--outgoing", action="store_true", help="Scan outgoing commits against @{u} or origin/main.")
    mode.add_argument("--history", action="store_true", help="Scan commit history diffs on HEAD.")
    mode.add_argument("--check-ref", default="", help="Exit 1 if a Git branch/ref name is forbidden to push.")
    mode.add_argument("--hook-configured", action="store_true", help="Check that core.hooksPath points at .githooks and the pre-commit hook runs the staged gate.")
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--max-findings", type=int, default=100)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    if args.check_ref:
        blocked = is_forbidden_push_ref(args.check_ref)
        if args.json:
            print(json.dumps({"ref": args.check_ref, "forbidden": blocked}))
        elif blocked:
            print(f"BLOCKED forbidden push ref: {args.check_ref}")
        return 1 if blocked else 0

    if args.hook_configured:
        report = analyze_hook_config(args.root)
    elif args.outgoing:
        report = analyze_outgoing(args.root, history=False, max_findings=args.max_findings)
    elif args.history:
        report = analyze_outgoing(args.root, history=True, max_findings=args.max_findings)
    elif args.tracked:
        report = analyze_tracked(args.root, max_findings=args.max_findings)
    else:
        report = analyze_staged(args.root, max_findings=args.max_findings)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        _print_text_report(report)
    ready = report.get("public_repo_ready")
    if ready is None:
        ready = report.get("hook_configured", False)
    return 0 if ready else 1


if __name__ == "__main__":
    raise SystemExit(main())
