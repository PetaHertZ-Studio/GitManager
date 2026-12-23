"""Acceptance checks against throwaway repositories and simulated GitHub releases."""
from pathlib import Path
from contextlib import redirect_stdout
import io
import json
import os
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import agent_review
import commit_metadata
import delivery
import model_gateway
import project_import
import repository as git
import server
from server import APPROVAL_SECONDS, Store, serve


class DashboardTests(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.TemporaryDirectory(dir="/private/tmp")
        self.addCleanup(self.work.cleanup)
        self.directory = Path(self.work.name)
        self.source = self.directory / "repo"
        self.remote = self.directory / "remote.git"
        self.env = patch.dict(os.environ, {"GIT_DASHBOARD_TEST_LOCAL": "1"})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.source.mkdir()
        self.git("init", "--initial-branch=main")
        self.git("config", "user.name", "Dashboard test")
        self.git("config", "user.email", "fixture@example.invalid")
        (self.source / "tracked").write_text("first")
        (self.source / "staged").write_text("first")
        self.git("add", ".")
        self.git("commit", "-m", "baseline")
        git.run([git.GIT, "init", "--bare", "--initial-branch=main", str(self.remote)])
        self.git("remote", "add", "origin", str(self.remote))
        self.git("push", "-u", "origin", "main")
        self.store = Store(self.directory / "state")
        self.repo = self.store.register(str(self.source))
        self.id = self.repo["id"]

    def git(self, *args):
        return git.git(self.source, *args).strip()

    def prepare(self, actions, **kwargs):
        return self.store.prepare(self.id, "main", actions, **kwargs)

    def approve(self, plan, **kwargs):
        return self.store.confirm(plan["job_id"], plan["digest"], **kwargs)

    def wait_for_job(self, plan, **confirmation):
        approved = self.approve(plan, **confirmation)
        self.store.start(approved["job_id"], approved["ticket"])
        self.store.start(approved["job_id"], approved["ticket"])
        until = time.monotonic() + 9
        while time.monotonic() < until:
            job = self.store.get_job(approved["job_id"])
            if job["status"] in ("completed", "failed"):
                return job
            time.sleep(0.05)
        self.fail("worker did not finish")

    def test_background_remote_check_returns_branches_and_changes_before_network(self):
        (self.source / "tracked").write_text("local edit")
        self.git("branch", "topic")
        head = self.git("rev-parse", "HEAD")
        started = threading.Event()
        release = threading.Event()

        def blocked_remote(root, url, ref):
            started.set()
            if not release.wait(5):
                raise git.Problem("fixture remote timed out")
            return {ref: head}

        self.addCleanup(self.store.sync_workers.shutdown)
        with patch.object(git, "remote_refs", side_effect=blocked_remote) as remote:
            try:
                view = self.store.inspect(self.id, "main", remote=False, background_sync=True)
                self.assertTrue(started.wait(2))
                self.assertEqual(view["sync"]["status"], "checking")
                self.assertEqual([branch["name"] for branch in view["branches"]], ["main", "topic"])
                self.assertEqual([change["path"] for change in view["changes"]], ["tracked"])
                self.assertIsNone(self.store.repository_sync(view["sync_id"])["sync"])
                repeated = self.store.inspect(self.id, "main", remote=False, background_sync=True)
                self.assertEqual(repeated["sync_id"], view["sync_id"])
            finally:
                release.set()
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                result = self.store.repository_sync(view["sync_id"])["sync"]
                if result is not None:
                    break
                time.sleep(0.02)
            self.assertIsNotNone(result)
            self.assertEqual(result["status"], "known")
            self.assertEqual(result["sha"], head)
            remote.assert_called_once()

    def test_rename_and_unregister_keep_git_and_invalidate_waiting_jobs(self):
        self.assertEqual(self.store.rename_repository(self.id, " Team App ")["repository"],
                         {**self.repo, "label": "Team App"})
        self.assertEqual(self.store.list_repositories()["repositories"][0]["label"], "Team App")
        head, remote = self.git("rev-parse", "HEAD"), self.git("remote", "get-url", "origin")
        approved = self.approve(self.prepare(["notes"], version="1.0.0"))
        preview = self.store.preview_repository_removal(self.id, "unregister")
        result = self.store.remove_repository(preview["review_id"])
        self.assertEqual(self.store.remove_repository(preview["review_id"]), result)
        self.assertEqual(self.store.list_repositories()["repositories"], [])
        self.assertIsNone(result["recovery_path"])
        self.assertEqual(self.git("rev-parse", "HEAD"), head)
        self.assertEqual(self.git("remote", "get-url", "origin"), remote)
        with self.assertRaisesRegex(git.Problem, "凭据"):
            self.store.start(approved["job_id"], approved["ticket"])
        self.assertEqual(self.store.register(str(self.source))["path"], str(self.source))

    def test_remove_git_archives_history_and_preserves_working_files_and_remote(self):
        (self.source / "tracked").write_text("local edit")
        self.git("add", "tracked")
        head = self.git("rev-parse", "HEAD")
        preview = self.store.preview_repository_removal(self.id, "remove_git")
        with self.assertRaisesRegex(git.Problem, "完整仓库名称"):
            self.store.remove_repository(preview["review_id"], "wrong")
        self.assertTrue((self.source / ".git").is_dir())
        self.git("branch", "since-preview")
        with self.assertRaisesRegex(git.Problem, "已变化"):
            self.store.remove_repository(preview["review_id"], self.repo["label"])
        preview = self.store.preview_repository_removal(self.id, "remove_git")
        result = self.store.remove_repository(preview["review_id"], self.repo["label"])
        self.assertEqual(self.store.remove_repository(preview["review_id"]), result)
        self.assertEqual(result["recovery_path"], preview["recovery_path"])
        recovery = Path(result["recovery_path"])
        self.assertFalse((self.source / ".git").exists())
        self.assertEqual((self.source / "tracked").read_text(), "local edit")
        self.assertEqual(git.git(self.remote, "rev-parse", "HEAD").strip(), head)
        recovery.rename(self.source / ".git")
        self.assertEqual(self.git("rev-parse", "HEAD"), head)
        self.assertIn("tracked", self.git("diff", "--cached", "--name-only"))

    def test_remove_git_refuses_shared_worktrees_and_running_jobs(self):
        tree = self.directory / "second"
        self.git("worktree", "add", "-b", "beta", str(tree))
        with self.assertRaisesRegex(git.Problem, "关联工作树"):
            self.store.preview_repository_removal(self.id, "remove_git")
        self.git("worktree", "remove", str(tree))
        preview = self.store.preview_repository_removal(self.id, "remove_git")
        approved = self.approve(self.prepare(["notes"], version="1.0.0"))
        with self.store.connect() as db:
            db.execute("UPDATE job SET status='queued' WHERE id=?", (approved["job_id"],))
        with self.assertRaisesRegex(git.Problem, "正在执行"):
            self.store.remove_repository(preview["review_id"], self.repo["label"])
        self.assertTrue((self.source / ".git").is_dir())

    def test_remove_git_restores_metadata_when_registration_update_fails(self):
        preview = self.store.preview_repository_removal(self.id, "remove_git")
        with self.store.connect() as db:
            db.execute("CREATE TRIGGER abort_unregistration BEFORE DELETE ON repository "
                       "BEGIN SELECT RAISE(ABORT, 'fixture'); END")
        with self.assertRaisesRegex(git.Problem, "无法移除仓库"):
            self.store.remove_repository(preview["review_id"], self.repo["label"])
        self.assertEqual(self.store.repository(self.id), self.repo)
        self.assertTrue((self.source / ".git").is_dir())
        self.assertFalse(Path(preview["recovery_path"]).exists())

    def test_commit_prompt_uses_selected_worktree_and_blocks_outside_files(self):
        guidance = self.source / ".github" / "prompts" / "git-commit.prompt.md"
        guidance.parent.mkdir(parents=True)
        guidance.write_text("Subject: use the name of the affected command.\n")
        rel = ".github/prompts/git-commit.prompt.md"
        other = self.directory / "outside.md"
        other.write_text("Outside the worktree.\n")
        (self.source / "linked.md").symlink_to(other)
        (self.source / ".env").write_text("TEST_VALUE=fixture\n")
        self.assertIn(rel, self.store.commit_prompt_context(self.id, "main")["files"])
        self.assertEqual(self.store.commit_prompt_context(self.id, "main", rel)["text"],
                         "Subject: use the name of the affected command.")
        guidance.write_text("Keep the title under 48 characters.\n")
        self.assertEqual(self.store.commit_prompt_context(self.id, "main", rel)["text"],
                         "Keep the title under 48 characters.")
        for invalid in ("../outside.md", "linked.md", ".env"):
            with self.subTest(path=invalid), self.assertRaises(git.Problem):
                self.store.commit_prompt_context(self.id, "main", invalid)

    def fresh_repository(self, branch="main"):
        root = self.directory / "initial"
        root.mkdir()
        git.git(root, "init", "--initial-branch=" + branch)
        git.git(root, "config", "user.name", "Initial test")
        git.git(root, "config", "user.email", "initial@example.invalid")
        git.git(root, "config", "commit.gpgsign", "false")
        return root, self.store.register(str(root))["id"]

    def test_initialize_repository_registers_the_directory_for_its_first_commit(self):
        root = self.directory / "New Project"
        root.mkdir()
        readme = root / "README.md"
        readme.write_text("Keep this text\n")
        preview = self.store.preview_repository_init(str(root), "trunk")
        self.assertFalse((root / ".git").exists())
        result = self.store.initialize_repository(preview["review_id"])
        state = self.store.inspect(result["repository"]["id"])
        self.assertEqual(result["branch"], "trunk")
        self.assertEqual(state["selected"]["name"], "trunk")
        self.assertIsNone(state["selected"]["sha"])
        self.assertEqual([item["path"] for item in state["changes"]], ["README.md"])
        self.assertEqual(readme.read_text(), "Keep this text\n")
        self.assertFalse(git.git(root, "remote").strip())
        self.assertFalse(git.git(root, "ls-files").strip())
        with self.assertRaisesRegex(git.Problem, "重新预览"):
            self.store.initialize_repository(preview["review_id"])
        with self.assertRaisesRegex(git.Problem, "导入"):
            self.store.preview_repository_init(str(root))

    def test_broken_unborn_head_keeps_repository_readable(self):
        root = self.directory / "broken-head"
        root.mkdir()
        git.git(root, "init", "--initial-branch=Test")
        git.git(root, "config", "user.name", "Broken HEAD test")
        git.git(root, "config", "user.email", "broken-head@example.invalid")
        (root / "README.md").write_text("unborn repository\n")
        (root / ".git" / "refs" / "heads" / "Test").write_text("0" * 40 + "\n")
        repo_id = self.store.register(str(root))["id"]
        state = self.store.inspect(repo_id, "Test", remote=False)
        self.assertIsNone(state["selected"]["sha"])
        self.assertEqual([item["path"] for item in state["changes"]], ["README.md"])

    def test_mmap_deadlock_is_reported_as_a_local_file_availability_problem(self):
        result = type("Result", (), {"returncode": 128, "stderr": "fatal: mmap failed: Resource deadlock avoided", "stdout": ""})()
        with patch("repository.subprocess.run", return_value=result):
            with self.assertRaisesRegex(git.Problem, "iCloud Drive、网盘或外置磁盘"):
                git.run([git.GIT, "status"])

    def test_initialize_repository_refuses_stale_directory_and_existing_parent_repository(self):
        root = self.directory / "replace-me"
        root.mkdir()
        with self.assertRaisesRegex(git.Problem, "初始分支名"):
            self.store.preview_repository_init(str(root), "bad branch")
        child = self.source / "child"
        child.mkdir()
        with self.assertRaisesRegex(git.Problem, "已有仓库"):
            self.store.preview_repository_init(str(child))
        preview = self.store.preview_repository_init(str(root))
        root.rename(self.directory / "moved")
        root.mkdir()
        with self.assertRaisesRegex(git.Problem, "目录已变化"):
            self.store.initialize_repository(preview["review_id"])
        self.assertFalse((root / ".git").exists())

    def test_initial_commit_uses_only_selected_files_and_keeps_other_staged_files(self):
        root, repo_id = self.fresh_repository("trunk")
        (root / "README.md").write_text("Initial README\n")
        (root / "leave-staged.txt").write_text("Keep me staged\n")
        git.git(root, "add", "--", "leave-staged.txt")
        state = self.store.inspect(repo_id)
        self.assertEqual(state["selected"]["name"], "trunk")
        self.assertIsNone(state["selected"]["sha"])
        self.assertEqual(state["selected"]["path"], str(root))
        self.assertFalse(state["can_release"])
        summary = self.store.describe_commit_selection(repo_id, "trunk", ["README.md"])
        self.assertEqual(summary["changes"], [{"path": "README.md", "status": "??"}])
        plan = self.store.prepare(repo_id, "trunk", ["commit"], files=["README.md"], message="Initial commit",
                                  commit_context=summary["context"])
        job = self.wait_for_job(plan)
        self.assertEqual(job["status"], "completed", job)
        self.assertEqual(git.git(root, "show", "-s", "--format=%P", "HEAD").strip(), "")
        self.assertEqual(git.git(root, "ls-tree", "--name-only", "HEAD").strip(), "README.md")
        self.assertEqual(git.git(root, "diff", "--cached", "--name-only").strip(), "leave-staged.txt")
        self.assertEqual(self.store.inspect(repo_id)["selected"]["sha"], job["steps"][0]["result"]["sha"])

    def test_initial_commit_can_push_to_empty_remote_with_confirmed_ignore_rules(self):
        root, repo_id = self.fresh_repository()
        remote = self.directory / "empty.git"
        git.run([git.GIT, "init", "--bare", "--initial-branch=main", str(remote)])
        preview_remote = self.store.preview_remote_add(repo_id, str(remote))
        self.assertFalse(git.git(root, "remote").strip())
        self.store.add_remote(preview_remote["review_id"])
        (root / "README.md").write_text("Project readme\n")
        (root / "AGENTS.md").write_text("Local assistant instructions\n")
        with patch("agent_review.gateway_review", side_effect=lambda model, effort, rows, disclosure, custom_prompt="": [
            row["path"] for row in rows if row["path"] == "AGENTS.md"
        ]):
            audit = self.store.review_agent_files(repo_id, "main", ["commit", "push"])
        plan = self.store.prepare(repo_id, "main", ["commit", "push"], files=["README.md"], message="Initial commit",
                                  ignore_review=audit["review_id"], ignored_paths=["AGENTS.md"])
        with self.assertRaisesRegex(git.Problem, "分别确认"):
            self.approve(plan)
        job = self.wait_for_job(plan, confirm_push=True)
        self.assertEqual(job["status"], "completed", job)
        self.assertEqual(git.git(remote, "ls-tree", "--name-only", "main").splitlines(), [".gitignore", "README.md"])
        self.assertIn("/AGENTS.md", git.git(remote, "show", "main:.gitignore"))
        self.assertTrue((root / "AGENTS.md").is_file())

    def test_remote_add_only_changes_local_config_for_approved_repository(self):
        root, repo_id = self.fresh_repository("trunk")
        url = "git@github.com:example/demo.git"
        preview = self.store.preview_remote_add(repo_id, url)
        self.assertEqual(preview["name"], "origin")
        self.assertEqual(preview["path"], str(root))
        self.assertEqual(git.git(root, "remote").strip(), "")
        self.assertEqual(self.store.add_remote(preview["review_id"]), {"name": "origin", "url": url})
        self.assertEqual(git.git(root, "config", "--local", "--get", "remote.origin.url").strip(), url)
        self.assertIsNone(self.store.inspect(repo_id, remote=False)["selected"]["sha"])
        self.assertEqual(self.store.inspect(repo_id, remote=False)["remote"]["ref"], "refs/heads/trunk")
        with self.assertRaisesRegex(git.Problem, "重新预览"):
            self.store.add_remote(preview["review_id"])

    def test_remote_add_rejects_credentials_and_preserves_concurrently_added_remote(self):
        root, repo_id = self.fresh_repository()
        with self.assertRaisesRegex(git.Problem, "不能内嵌凭据"):
            self.store.preview_remote_add(repo_id, "https://user:token@example.invalid/repo.git")
        with self.assertRaisesRegex(git.Problem, "有效的远程名称"):
            self.store.preview_remote_add(repo_id, "https://example.invalid/reviewed.git", "-origin")
        preview = self.store.preview_remote_add(repo_id, "https://example.invalid/reviewed.git")
        git.git(root, "remote", "add", "origin", "https://example.invalid/current.git")
        with self.assertRaisesRegex(git.Problem, "远程 origin 已存在"):
            self.store.add_remote(preview["review_id"])
        self.assertEqual(git.git(root, "config", "--get", "remote.origin.url").strip(), "https://example.invalid/current.git")

    def test_github_remote_creates_empty_private_repo_and_links_without_pushing(self):
        root, repo_id = self.fresh_repository()
        actor = {"login": "fixture", "id": 101}
        remote = {"full_name": "fixture/project", "owner": {"id": 101}, "visibility": "private"}
        with patch("delivery.gh_json", side_effect=[actor, [], None, actor, remote]) as api:
            review = self.store.preview_github_remote(repo_id, "fixture", "project")
            self.assertEqual(len(api.call_args_list), 3)
            self.assertFalse(git.git(root, "remote").strip())
            self.assertEqual(review["visibility"], "private")
            result = self.store.create_github_remote(review["review_id"])
            api.assert_called_with("api", "--method", "POST", "user/repos", timeout=30,
                                   data={"name": "project", "private": True, "auto_init": False})
            self.assertTrue(result["linked"])
            self.assertEqual(git.remote_url(root, "origin"), "https://github.com/fixture/project.git")
            self.assertFalse(git.git(root, "rev-parse", "--verify", "HEAD", optional=True).stdout.strip())
            with self.assertRaisesRegex(git.Problem, "重新预览"):
                self.store.create_github_remote(review["review_id"])
            self.assertEqual(api.call_count, 5)

    def test_github_remote_public_org_reports_created_when_local_link_collides(self):
        root, repo_id = self.fresh_repository()
        actor = {"login": "fixture", "id": 101}
        organization = {"login": "team", "id": 202}

        def create_while_origin_is_added():
            git.git(root, "remote", "add", "origin", "https://example.invalid/existing.git")
            return {"full_name": "team/project", "owner": {"id": 202}, "visibility": "public"}

        def api(*args, **kwargs):
            path = args[-1]
            if path == "user":
                return actor
            if path.startswith("user/orgs?"):
                return [organization]
            if path == "repos/team/project":
                return None
            if path == "orgs/team/repos":
                self.assertEqual(kwargs["data"], {"name": "project", "private": False, "auto_init": False})
                return create_while_origin_is_added()
            self.fail(f"Unexpected GitHub call: {path}")

        with patch("delivery.gh_json", side_effect=api):
            review = self.store.preview_github_remote(repo_id, "team", "project", "public", "ssh")
            result = self.store.create_github_remote(review["review_id"])
        self.assertFalse(result["linked"])
        self.assertEqual(result["html_url"], "https://github.com/team/project")
        self.assertEqual(result["url"], "git@github.com:team/project.git")
        self.assertIn("远程 origin 已存在", result["error"])
        self.assertEqual(git.remote_url(root, "origin"), "https://example.invalid/existing.git")

    def test_github_remote_rejects_existing_repo_and_changed_login(self):
        root, repo_id = self.fresh_repository()
        actor = {"login": "fixture", "id": 101}
        with patch("delivery.gh_json", side_effect=[actor, [], {"id": 88}]):
            with self.assertRaisesRegex(git.Problem, "已存在"):
                self.store.preview_github_remote(repo_id, "fixture", "project")
        with patch("delivery.gh_json", side_effect=[actor, [], None, {"login": "other", "id": 102}]) as api:
            review = self.store.preview_github_remote(repo_id, "fixture", "project")
            with self.assertRaisesRegex(git.Problem, "登录账号已切换"):
                self.store.create_github_remote(review["review_id"])
            self.assertEqual(api.call_count, 4)
        self.assertFalse(git.git(root, "remote").strip())

    def test_initial_plan_refuses_a_push_to_an_existing_remote_branch(self):
        root, repo_id = self.fresh_repository()
        (root / "README.md").write_text("Unrelated project\n")
        git.git(root, "remote", "add", "origin", str(self.remote))
        with self.assertRaisesRegex(git.Problem, "先完成初始提交"):
            self.store.prepare(repo_id, "main", ["push"])
        with self.assertRaisesRegex(git.Problem, "无法快进"):
            self.store.prepare(repo_id, "main", ["commit", "push"], files=["README.md"], message="Initial commit")
        self.assertIsNone(self.store.inspect(repo_id)["selected"]["sha"])

    def test_commit_is_exact_and_does_not_push(self):
        (self.source / "tracked").write_text("changed")
        (self.source / "staged").write_text("staged independently")
        (self.source / "untracked").write_text("new file to commit")
        self.git("add", "staged")
        before = self.git("rev-parse", "HEAD")
        plan = self.prepare(["commit"], files=["tracked", "untracked"], message="Exact commit")
        self.assertEqual(self.git("rev-parse", "HEAD"), before)
        job = self.wait_for_job(plan)
        self.assertEqual(job["status"], "completed", job)
        self.assertEqual(self.git("diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD"), "tracked\nuntracked")
        self.assertEqual(self.git("diff", "--cached", "--name-only"), "staged")
        self.assertEqual(git.git(self.remote, "rev-parse", "main").strip(), before)
        self.assertEqual(len(job["steps"]), 1)

    def test_skip_commit_tests_is_reviewed_and_keeps_push_confirmation(self):
        (self.source / "tracked").write_text("ready to commit")
        with self.assertRaisesRegex(git.Problem, "同时选择 Commit"):
            self.prepare(["push"], skip_commit_tests=True)
        prepared = self.prepare(["commit", "push"], files=["tracked"], message="Update tracked",
                                skip_commit_tests=True)
        self.assertTrue(prepared["plan"]["commit"]["skip_tests"])
        with self.assertRaisesRegex(git.Problem, "确认推送"):
            self.approve(prepared)
        job = self.wait_for_job(prepared, confirm_push=True)
        self.assertEqual(job["status"], "completed", job["error"])
        self.assertTrue(job["skip_commit_tests"])
        self.assertTrue(any("跳过额外的本地测试" in line["text"] for line in job["events"]))

    def test_stale_commit_stops_before_any_step(self):
        before = self.git("rev-parse", "HEAD")
        (self.source / "tracked").write_text("planned")
        plan = self.prepare(["commit", "notes"], files=["tracked"], message="New")
        (self.source / "tracked").write_text("changed after review")
        job = self.wait_for_job(plan)
        self.assertEqual(job["status"], "failed")
        self.assertEqual([s["status"] for s in job["steps"]], ["skipped", "skipped"])
        self.assertEqual(self.git("rev-parse", "HEAD"), before)

    def test_commit_selection_excludes_protected_paths(self):
        (self.source / "tracked").write_text("changed")
        (self.source / ".env.local").write_text("fixture")
        view = self.store.inspect(self.id, "main", remote=False)
        selection = {item["path"]: item["commit_allowed"] for item in view["changes"]}
        self.assertEqual(selection, {"tracked": True, ".env.local": False})
        with self.assertRaisesRegex(git.Problem, "不可提交"):
            self.prepare(["commit"], files=list(selection), message="invalid selection")
        plan = self.prepare(["commit"], files=[path for path, allowed in selection.items() if allowed], message="select all")
        self.assertEqual([item[0] for item in plan["plan"]["commit"]["snapshot"]["files"]], ["tracked"])

    def test_commit_draft_context_uses_only_selected_metadata_and_expires(self):
        (self.source / "tracked").write_text("changed private text\n")
        (self.source / "staged").write_text("unselected\n")
        summary = self.store.describe_commit_selection(self.id, "main", ["tracked"])
        self.assertEqual(summary["changes"], [{"path": "tracked", "status": " M", "added": 1, "removed": 1}])
        (self.source / "tracked").write_text("changed again\n")
        with self.assertRaisesRegex(git.Problem, "重新预览"):
            self.prepare(["commit"], files=["tracked"], message="Title", description="Body", commit_context=summary["context"])

    def test_commit_body_and_multiple_attributions_match_the_review(self):
        (self.source / "tracked").write_text("update")
        fixture = {"login": "Example-Author", "account_id": 1234, "name": "Example Author"}
        with patch("commit_metadata.github_profile", return_value=fixture) as resolve:
            plan = self.prepare(["commit"], files=["tracked"], message="Title", description="# Body",
                                coauthors=["codex", "claude", "https://github.com/example-author/", "https://github.com/Codex"])
        resolve.assert_called_once_with("example-author")
        expected = ("Title\n\n# Body\n\nCo-authored-by: Codex <267193182+codex@users.noreply.github.com>\n"
                    "Co-authored-by: Claude <81847+claude@users.noreply.github.com>\n"
                    "Co-authored-by: Example Author <1234+Example-Author@users.noreply.github.com>")
        self.assertEqual(plan["plan"]["commit"]["message"], expected)
        self.assertEqual(self.wait_for_job(plan)["status"], "completed")
        self.assertEqual(self.git("log", "-1", "--format=%B"), expected)
        with self.assertRaisesRegex(git.Problem, "个人主页"):
            commit_metadata.coauthor("https://github.com/openai/codex")

    def test_notes_only_does_not_write_repo(self):
        before = self.git("rev-parse", "HEAD")
        draft = self.store.preview_notes(self.id, "main")
        self.assertIn("baseline", draft["text"])
        result = self.wait_for_job(self.prepare(["notes"], notes=draft["text"]))
        self.assertEqual(result["steps"][0]["result"]["text"], draft["text"])
        self.assertEqual(self.git("rev-parse", "HEAD"), before)
        self.assertFalse(self.git("status", "--short"))

    def test_waiting_push_can_be_reviewed_again_and_rotates_the_ticket(self):
        prepared = self.prepare(["push"])
        prior_ticket = self.approve(prepared, confirm_push=True)["ticket"]
        waiting = self.store.review_waiting_job(prepared["job_id"])
        self.assertEqual(waiting["plan"], prepared["plan"])
        self.assertTrue(waiting["resuming"])
        with self.assertRaisesRegex(git.Problem, "分别确认"):
            self.approve(waiting, resume=True)
        next_ticket = self.approve(waiting, resume=True, confirm_push=True)["ticket"]
        self.assertNotEqual(next_ticket, prior_ticket)
        with self.assertRaisesRegex(git.Problem, "凭据"):
            self.store.start(prepared["job_id"], prior_ticket)
        self.assertEqual(self.store.get_job(prepared["job_id"])["status"], "approved")

    def test_expired_approval_is_visible_and_cannot_be_started(self):
        prepared = self.prepare(["notes"])
        approved = self.approve(prepared)
        job_id = prepared["job_id"]
        with self.store.connect() as db:
            db.execute("UPDATE job SET approved=? WHERE id=?", (time.time() - APPROVAL_SECONDS - 1, job_id))
        self.assertEqual(self.store.get_job(job_id)["status"], "expired")
        self.assertEqual(self.store.list_jobs(self.id)["jobs"][0]["status"], "expired")
        with self.assertRaisesRegex(git.Problem, "过期"):
            self.store.review_waiting_job(job_id)
        with self.assertRaisesRegex(git.Problem, "过期"):
            self.store.start(job_id, approved["ticket"])

    def integration_conflict(self):
        self.git("branch", "team/source")
        (self.source / "tracked").write_text("target version\n")
        self.git("commit", "-am", "target")
        self.git("switch", "team/source")
        (self.source / "tracked").write_text("source version\n")
        (self.source / "new-on-source.txt").write_text("from the team\n")
        self.git("add", ".")
        self.git("commit", "-m", "source")
        source_sha = self.git("rev-parse", "HEAD")
        self.git("push", "origin", "team/source")
        self.git("switch", "main")
        return self.git("rev-parse", "HEAD"), source_sha

    def test_integration_fetches_remote_resolves_conflict_and_keeps_dirty_target(self):
        target_sha, source_sha = self.integration_conflict()
        self.git("branch", "-D", "team/source")
        (self.source / "staged").write_text("keep my working copy")
        before = self.git("status", "--porcelain")
        sources = self.store.integration_sources(self.id, remote="origin")
        self.assertIn({"name": "team/source", "sha": source_sha}, sources["branches"])
        draft = self.store.analyze_integration(self.id, "main", "team/source", source_sha, remote="origin")
        self.assertFalse(draft["blocked"])
        self.assertEqual([x["path"] for x in draft["files"] if x["conflict"]], ["tracked"])
        file = self.store.integration_file(draft["draft_id"], "tracked")
        self.assertEqual(file["versions"]["target"]["text"], "target version\n")
        self.assertEqual(file["versions"]["source"]["text"], "source version\n")
        with self.assertRaisesRegex(git.Problem, "未处理"):
            self.store.preview_integration(draft["draft_id"], {}, "review")
        resolution = {"tracked": {"choice": "text", "text": "source version\nkeep target behavior\n"}}
        with self.assertRaisesRegex(git.Problem, "干净"):
            self.store.preview_integration(draft["draft_id"], resolution, "target")
        plan = self.store.preview_integration(draft["draft_id"], resolution, "review")
        spec = plan["plan"]["integration"]
        self.assertIn("keep target behavior", spec["diff_excerpt"])
        self.assertEqual(self.git("rev-parse", "HEAD"), target_sha)
        job = self.wait_for_job(plan)
        self.assertEqual(job["status"], "completed", job)
        result = spec["result_branch"]
        self.assertEqual(self.git("rev-parse", f"{result}^1", f"{result}^2"), f"{target_sha}\n{source_sha}")
        self.assertEqual(self.git("show", f"{result}:tracked"), "source version\nkeep target behavior")
        self.assertEqual(self.git("show", f"{result}:new-on-source.txt"), "from the team")
        self.assertEqual(self.git("status", "--porcelain"), before)
        self.assertEqual(self.git("rev-parse", "HEAD"), target_sha)

    def test_clean_target_application_checks_source_and_rejects_conflict_markers(self):
        target_sha, source_sha = self.integration_conflict()
        draft = self.store.analyze_integration(self.id, "main", "team/source", source_sha)
        draft_id = draft["draft_id"]
        with self.assertRaisesRegex(git.Problem, "冲突标记"):
            self.store.preview_integration(draft_id, {"tracked": {"choice": "text", "text": "<<<<<<< target\n"}}, "target")
        plan = self.store.preview_integration(draft_id, {"tracked": {"choice": "delete"}}, "target")
        job = self.wait_for_job(plan)
        self.assertEqual(job["status"], "completed", job)
        self.assertFalse((self.source / "tracked").exists())
        self.assertEqual(self.git("rev-parse", "HEAD^1", "HEAD^2"), f"{target_sha}\n{source_sha}")

    def test_integration_stops_if_source_changes_after_preview(self):
        target_sha, source_sha = self.integration_conflict()
        draft = self.store.analyze_integration(self.id, "main", "team/source", source_sha)
        plan = self.store.preview_integration(draft["draft_id"], {"tracked": {"choice": "source"}}, "target")
        self.git("switch", "team/source")
        self.git("commit", "--allow-empty", "-m", "new team tip")
        self.git("switch", "main")
        result = self.wait_for_job(plan)
        self.assertEqual(result["status"], "failed", result)
        self.assertIn("来源分支已更新", result["error"])
        self.assertEqual(self.git("rev-parse", "HEAD"), target_sha)

    def test_worktree_and_unpushed_counts_are_independent(self):
        def check(files, ahead, behind):
            view = self.store.inspect(self.id, "main")
            self.assertEqual({item["path"] for item in view["changes"]}, files)
            sync = view["sync"]
            self.assertEqual((sync["status"], sync["ahead"], sync["behind"]), ("known", ahead, behind))

        check(set(), 0, 0)
        (self.source / "tracked").write_text("staged change")
        self.git("add", "tracked")
        (self.source / "tracked").write_text("more edits")
        (self.source / "new").write_text("untracked")
        check({"tracked", "new"}, 0, 0)
        self.git("commit", "-m", "first")
        check({"tracked", "new"}, 1, 0)
        self.git("add", "tracked", "new")
        self.git("commit", "-m", "second")
        check(set(), 2, 0)
        self.git("push", "origin", "main")
        check(set(), 0, 0)

    def test_unpublished_and_unknown_are_distinct_from_synced(self):
        self.git("branch", "local-only")
        view = self.store.inspect(self.id, "local-only")
        self.assertIsNone(view["selected"]["path"])
        self.assertEqual(view["sync"]["status"], "unpublished")
        self.assertNotIn("ahead", view["sync"])
        with patch("repository.remote_refs", side_effect=git.Problem("offline")):
            sync = self.store.inspect(self.id, "main")["sync"]
        self.assertEqual(sync["status"], "unknown")
        self.assertNotIn("ahead", sync)

    def test_push_requires_confirmation_and_pushes_only_the_branch(self):
        (self.source / "tracked").write_text("next")
        self.git("commit", "-am", "next")
        self.git("tag", "v9.9.9")
        self.git("config", "push.followTags", "true")
        with patch("repository.github_slug", return_value="test/repo"):
            plan = self.prepare(["push"])
        with self.assertRaisesRegex(git.Problem, "分别确认"):
            self.approve(plan)
        before = self.git("rev-parse", "HEAD")
        job = self.wait_for_job(plan, confirm_push=True)
        self.assertEqual(job["status"], "completed", job)
        self.assertEqual(git.git(self.remote, "rev-parse", "main").strip(), before)
        self.assertFalse(git.git(self.remote, "tag"))
        self.assertEqual(len(job["steps"]), 1)

    def test_push_stops_when_remote_changes(self):
        other = self.directory / "other"
        git.run([git.GIT, "clone", str(self.remote), str(other)])
        git.git(other, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                "commit", "--allow-empty", "-m", "other")
        self.git("commit", "--allow-empty", "-m", "mine")
        plan = self.prepare(["push"])
        git.git(other, "push", "origin", "main")
        job = self.wait_for_job(plan, confirm_push=True)
        self.assertEqual(job["status"], "failed")
        with self.assertRaisesRegex(git.Problem, "无法快进"):
            self.prepare(["push"])

    def test_linked_worktree_keeps_case_and_does_not_checkout(self):
        beta = self.directory / "second"
        self.git("worktree", "add", "-b", "Beta", str(beta))
        view = self.store.inspect(self.id, "Beta", remote=False)
        self.assertEqual(view["selected"]["name"], "Beta")
        self.assertEqual(view["selected"]["path"], str(beta.resolve()))
        self.assertEqual(self.git("branch", "--show-current"), "main")

    def test_workflow_may_not_publish_implicitly(self):
        workflows = self.source / ".github/workflows"
        workflows.mkdir(parents=True)
        (workflows / "release.yml").write_text("name: Release\non:\n  push:\n    tags: ['v*']\n")
        self.git("add", ".")
        self.git("commit", "-m", "tag-only release")
        sha = self.git("rev-parse", "HEAD")
        self.assertEqual(git.workflow_checks(self.source, [sha], "branch", "main"), [])
        (workflows / "release.yml").write_text("name: Release\non: [release]\n")
        self.git("commit", "-am", "release-triggered workflow")
        with self.assertRaisesRegex(git.Problem, "额外工作流"):
            git.workflow_checks(self.source, [self.git("rev-parse", "HEAD")], "release", "main")

    def test_branch_push_workflow_is_audited_and_workflow_commit_can_push(self):
        workflows = self.source / ".github/workflows"
        workflows.mkdir(parents=True)
        verify = workflows / "verify.yml"
        verify.write_text("""name: Verify
on:
  push:
    branches: [main]
jobs:
  verify:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - run: echo verify
""")
        self.git("add", ".github/workflows/verify.yml")
        self.git("commit", "-m", "Add verification workflow")
        sha = self.git("rev-parse", "HEAD")
        workflow_ci = git.workflow_checks(self.source, [sha], "branch", "main")
        self.assertEqual(len(workflow_ci), 1)
        self.assertRegex(workflow_ci[0], r"^Verify · [0-9a-f]{12}（Push 后运行）$")
        with patch("repository.github_slug", return_value="test/repo"):
            plan = self.prepare(["push"])
        self.assertEqual(plan["plan"]["push"]["ci"], workflow_ci)

        (self.source / ".github/workflows/verify.yml").write_text("""name: Deploy
on:
  push:
    branches: [main]
jobs:
  deploy:
    runs-on: ubuntu-latest
    steps:
      - run: echo deploy
""")
        self.git("commit", "-am", "Make workflow deploy")
        with patch("repository.github_slug", return_value="test/repo"):
            with self.assertRaisesRegex(git.Problem, "发布或部署"):
                self.store.prepare(self.id, "main", ["push"])

    def test_release_checks_draft_assets_and_channel(self):
        file = self.directory / "payload.zip"
        file.write_bytes(b"artifact")
        sha = self.git("rev-parse", "HEAD")
        for prerelease in (True, False):
            requests = []
            asset = {"path": str(file), "name": file.name, "sha256": delivery.asset_hash(file), "size": file.stat().st_size}
            release = {"slug": "test/repo", "tag": "v0.1.1", "sha": sha, "prerelease": prerelease,
                       "root": str(self.source), "url": str(self.remote), "branch_ref": "refs/heads/main"}

            def provider(*args, data=None, **kwargs):
                requests.append((args, data))
                if data and data.get("draft") is True:
                    return {"id": 123, "html_url": "https://github.com/test/repo/releases/tag/draft"}
                if data and data.get("draft") is False:
                    return {"draft": False, "prerelease": prerelease, "html_url": "https://github.com/test/repo/releases/tag/v0.1.1"}
                return {"tag_name": "v0.1.1", "draft": True, "prerelease": prerelease, "body": "supplied",
                        "target_commitish": sha, "assets": [{"state": "uploaded", "size": asset["size"],
                                                             "digest": "sha256:" + asset["sha256"]}]}

            with patch("delivery.find_release", return_value=None), patch("delivery.gh_json", side_effect=provider), patch("delivery.run"):
                result = delivery.publish_release(release, "supplied", [asset], lambda _: None)
            self.assertEqual(result["prerelease"], prerelease)
            self.assertEqual(requests[0][1]["target_commitish"], sha)
            self.assertIs(requests[0][1]["prerelease"], prerelease)
            self.assertFalse(requests[0][1]["generate_release_notes"])
            self.assertFalse(requests[-1][1]["draft"])

    def test_generic_release_saves_github_draft_then_publishes_same_record(self):
        sha = self.git("rev-parse", "HEAD")
        url = "https://github.com/test/generic.git"
        self.git("remote", "set-url", "origin", url)
        refs = {"HEAD": sha, "refs/heads/main": sha}
        remote_release = None
        writes = []

        def api(*args, data=None, **kwargs):
            nonlocal remote_release
            if data is None:
                return [remote_release.copy()] if "per_page=" in args[-1] and remote_release else (
                    [] if "per_page=" in args[-1] else remote_release.copy())
            writes.append((args[2], data.copy()))
            if args[2] == "POST":
                remote_release = dict(data, id=314, html_url="https://github.com/test/generic/releases/tag/untagged", assets=[])
            else:
                self.assertEqual(args[-1], "repos/test/generic/releases/314")
                remote_release.update(data)
            return remote_release.copy()

        def run_approved(plan):
            with self.assertRaisesRegex(git.Problem, "分别确认"):
                self.approve(plan)
            approved = self.approve(plan, confirm_release=True)
            with self.store.connect() as db:
                db.execute("UPDATE job SET status='queued' WHERE id=?", (approved["job_id"],))
            self.store.execute(approved["job_id"])
            job = self.store.get_job(approved["job_id"])
            self.assertEqual(job["status"], "completed", job)
            return job["steps"][0]["result"]

        with patch("repository.remote_refs", return_value=refs), patch("delivery.gh_json", side_effect=api):
            self.assertTrue(self.store.inspect(self.id, "main")["can_release"])
            draft = self.prepare(["release"], release_mode="draft", notes="My draft", version="1.2.3")
            self.assertFalse(writes)
            self.assertTrue(run_approved(draft)["draft"])
            self.assertEqual([method for method, _ in writes], ["POST"])
            publish = self.prepare(["release"], release_mode="publish", version="1.2.3")
            self.assertEqual(publish["plan"]["notes"], "My draft")
            self.assertEqual(publish["plan"]["release"]["draft"]["id"], 314)
            self.assertFalse(run_approved(publish)["draft"])
            self.assertEqual([method for method, _ in writes], ["POST", "PATCH"])
            self.assertFalse(writes[-1][1]["draft"])
            with self.assertRaisesRegex(git.Problem, "已公开发布"):
                self.prepare(["release"], release_mode="draft", version="1.2.3")

    def test_changed_github_draft_stops_before_write(self):
        draft = {"id": 14, "tag_name": "v1.2.3", "draft": True, "body": "approved", "assets": []}
        release = {"slug": "test/repo", "tag": "v1.2.3", "sha": "f" * 40, "prerelease": False,
                   "draft": delivery.draft_snapshot(draft)}
        with patch("delivery.find_release", return_value=dict(draft, body="changed elsewhere")), patch("delivery.gh_json") as api:
            with self.assertRaisesRegex(git.Problem, "审核后发生变化"):
                delivery.publish_release(release, "approved", [], lambda _: None)
            api.assert_not_called()

    def test_manual_gitignore_adds_literal_paths_and_can_undo_creation(self):
        name = "notes [draft]*.txt"
        (self.source / name).write_text("keep my file")
        (self.source / "notes d1.txt").write_text("also keep")
        (self.source / "logs").mkdir()
        (self.source / "logs" / "today.txt").write_text("log")
        self.git("add", "staged")
        index_before = self.git("ls-files", "--stage")
        head_before = self.git("rev-parse", "HEAD")
        current = self.store.read_gitignore(self.id, "main")
        self.assertIsNone(current["content"])
        review = self.store.preview_gitignore(self.id, "main", current["revision"],
                                             paths=[name, "logs/", "tracked", ".gitignore"])
        self.assertIn(r"+/notes\ \[draft\]\*.txt", review["diff"])
        self.assertEqual([item["result"] for item in review["checks"]], ["added", "added", "tracked", "rule_file"])
        self.assertFalse((self.source / ".gitignore").exists())
        saved = self.store.apply_gitignore(review["review_id"])
        self.assertEqual(self.store.apply_gitignore(review["review_id"]), saved)
        checks = self.store.check_gitignore(self.id, "main", [name, "notes d1.txt", "logs/today.txt", "tracked"])
        self.assertEqual([row["ignored"] for row in checks["matches"]], [True, False, True, False])
        self.assertTrue(self.store.read_gitignore(self.id, "main")["can_undo"])
        duplicate = self.store.preview_gitignore(self.id, "main", saved["revision"], paths=[name])
        self.assertIsNone(duplicate["review_id"])
        self.assertEqual(duplicate["checks"][0]["result"], "already_ignored")
        self.assertEqual(self.git("ls-files", "--stage"), index_before)
        self.assertEqual(self.git("rev-parse", "HEAD"), head_before)
        undo = self.store.preview_gitignore(self.id, "main", saved["revision"], undo=True)
        self.assertIn("+++ /dev/null", undo["diff"])
        self.store.apply_gitignore(undo["review_id"])
        self.assertFalse((self.source / ".gitignore").exists())
        self.assertEqual((self.source / name).read_text(), "keep my file")
        self.assertFalse(self.store.read_gitignore(self.id, "main")["can_undo"])

    def test_manual_gitignore_checks_all_sources_and_edits_linked_worktree(self):
        beta = self.directory / "beta"
        self.git("worktree", "add", "-b", "Beta", str(beta))
        rules = beta / ".gitignore"
        rules.write_bytes(b"*.log\r\n/tracked\r\n")
        (beta / "nested").mkdir()
        (beta / "nested" / ".gitignore").write_text("!keep.log\n")
        (self.source / ".git" / "info" / "exclude").write_text("private.local\n")
        global_rules = self.directory / "global-ignore"
        global_rules.write_text("global.tmp\n")
        self.git("config", "core.excludesFile", str(global_rules))
        checked = self.store.check_gitignore(self.id, "Beta", ["tracked", "nested/keep.log", "private.local", "global.tmp"])
        tracked, negated, local, global_match = checked["matches"]
        self.assertTrue(tracked["tracked"] and tracked["ignored"])
        self.assertFalse(negated["ignored"])
        self.assertEqual((negated["source"], negated["line"], negated["pattern"]), ("nested/.gitignore", 1, "!keep.log"))
        self.assertTrue(local["ignored"])
        self.assertTrue(local["source"].endswith("info/exclude"))
        self.assertEqual(global_match["source"], str(global_rules))
        current = self.store.read_gitignore(self.id, "Beta")
        edit = self.store.preview_gitignore(self.id, "Beta", current["revision"], content="/tracked\n/cache/\n")
        self.assertIn("-*.log", edit["diff"])
        saved = self.store.apply_gitignore(edit["review_id"])
        self.assertEqual(rules.read_bytes(), b"/tracked\r\n/cache/\r\n")
        self.assertFalse((self.source / ".gitignore").exists())
        rules.write_text("# changed externally\n")
        self.assertFalse(self.store.read_gitignore(self.id, "Beta")["can_undo"])
        with self.assertRaisesRegex(git.Problem, "已变化"):
            self.store.preview_gitignore(self.id, "Beta", saved["revision"], undo=True)

    def test_manual_gitignore_rejects_stale_rules_and_newly_tracked_paths(self):
        target = self.source / ".gitignore"
        current = self.store.read_gitignore(self.id, "main")
        review = self.store.preview_gitignore(self.id, "main", current["revision"], content="*.log\n")
        target.write_text("# external change\n")
        with self.assertRaisesRegex(git.Problem, "已变化"):
            self.store.apply_gitignore(review["review_id"])
        current = self.store.read_gitignore(self.id, "main")
        review = self.store.preview_gitignore(self.id, "main", current["revision"], paths=["new.txt"])
        (self.source / "new.txt").write_text("to track")
        self.git("add", "new.txt")
        with self.assertRaisesRegex(git.Problem, "跟踪或忽略状态已变化"):
            self.store.apply_gitignore(review["review_id"])
        self.assertEqual(target.read_text(), "# external change\n")
        with self.assertRaises(git.Problem):
            self.store.check_gitignore(self.id, "main", ["../outside"])
        external = self.directory / "file"
        target.rename(external)
        target.symlink_to(external)
        with self.assertRaisesRegex(git.Problem, "安全读取"):
            self.store.read_gitignore(self.id, "main")

    def test_agent_review_uses_text_overrides_and_writes_gitignore_on_execution(self):
        (self.source / ".gitignore").write_text("/.claude/\n")
        self.git("add", ".gitignore")
        self.git("commit", "-m", "Keep existing ignore rule")
        (self.source / ".claude").mkdir()
        (self.source / ".claude" / "CLAUDE.md").write_text("Existing instructions")
        (self.source / "routine-note.md").write_text("AI-only context for the next coding session")
        (self.source / "optional-guide.md").write_text("Assistant onboarding that I choose to publish")
        (self.source / "secret-settings.txt").write_text("password = 'fixture_secret_not_for_model'")
        (self.source / "tracked").write_text("normal changes")
        with patch("agent_review.gateway_review", return_value=["routine-note.md"]) as gateway:
            check = self.store.review_agent_files(self.id, "main", ["commit"])
        rules = {row["path"]: row for row in check["records"]}
        self.assertTrue(rules[".claude/CLAUDE.md"]["already_ignored"])
        self.assertEqual(rules["routine-note.md"]["decision"], "ignore")
        self.assertEqual(rules["optional-guide.md"]["decision"], "keep")
        self.assertNotIn("secret-settings.txt", rules)
        self.assertEqual({row["path"] for row in gateway.call_args.args[2]},
                         {"routine-note.md", "optional-guide.md"})
        self.assertNotIn("tracked", rules)
        planned = self.prepare(["commit"], files=["tracked", "optional-guide.md"], message="Working files",
                               ignore_review=check["review_id"], ignored_paths=["routine-note.md"])
        self.assertEqual(planned["plan"]["agent_ignore"]["rules"], ["/routine-note.md"])
        self.assertEqual((self.source / ".gitignore").read_text(), "/.claude/\n")
        job = self.wait_for_job(planned)
        self.assertEqual(job["status"], "completed", job)
        self.assertIn("/routine-note.md", self.git("show", "HEAD:.gitignore"))
        self.assertIn("Assistant onboarding", self.git("show", "HEAD:optional-guide.md"))
        self.assertEqual(git.run([git.GIT, "-C", str(self.source), "check-ignore", "routine-note.md"]).strip(), "routine-note.md")

    def test_agent_review_blocks_file_added_then_removed_in_unpushed_history(self):
        (self.source / "team-notes.md").write_text("private notes for the agent")
        self.git("add", "team-notes.md")
        self.git("commit", "-m", "Add work notes")
        self.git("rm", "team-notes.md")
        self.git("commit", "-m", "Remove work notes")

        def classify(model, effort, rows, disclosure):
            return [{"id": row["id"], "decision": "ignore", "reason": "private notes"} for row in rows]

        with patch("agent_review.gateway_review", return_value=["team-notes.md"]):
            check = self.store.review_agent_files(self.id, "main", ["push"])
        with self.assertRaisesRegex(git.Problem, "待推送历史"):
            self.prepare(["push"], ignore_review=check["review_id"], ignored_paths=["team-notes.md"])
        opted_in = self.prepare(["push"], ignore_review=check["review_id"], ignored_paths=[])
        self.assertFalse(opted_in["plan"]["agent_ignore"]["paths"])

    def test_agent_disclosure_is_applied_to_review_and_frozen_plan(self):
        (self.source / "AGENTS.md").write_text("Internal assistant instructions")
        private = self.source / ".codex"
        (private / "prompts").mkdir(parents=True)
        (private / "prompts" / "draft.md").write_text("Example coding prompt")
        (private / "credentials.json").write_text("fixture private")
        (self.source / "tracked").write_text("ordinary change")
        with patch("agent_review.gateway_review", return_value=[]) as gateway:
            for level, guidance in agent_review.DISCLOSURE.items():
                with self.subTest(level=level):
                    audit = self.store.review_agent_files(self.id, "main", ["commit"], disclosure=level)
                    records = {row["path"]: row for row in audit["records"]}
                    self.assertEqual(audit["disclosure"], level)
                    self.assertEqual(records["AGENTS.md"]["decision"], "ignore" if level == "none" else "keep")
                    self.assertEqual(records[".codex/prompts/draft.md"]["decision"], "ignore" if level == "none" else "keep")
                    self.assertTrue(records[".codex/credentials.json"]["protected"])
                    if level == "none":
                        gateway.assert_not_called()
                    else:
                        reviewed_paths = {row["path"] for row in gateway.call_args.args[2]}
                        self.assertIn("AGENTS.md", reviewed_paths)
                        self.assertIn(".codex/prompts/draft.md", reviewed_paths)
                    plan = self.prepare(["commit"], files=["tracked"], message="Update tracked",
                                        ignore_review=audit["review_id"], agent_disclosure=level,
                                        ignored_paths=["AGENTS.md"] if level == "none" else [])
                    self.assertEqual(plan["plan"]["agent_ignore"]["disclosure"], level)
            with self.assertRaisesRegex(git.Problem, "披露档位已变化"):
                self.prepare(["commit"], files=["tracked"], message="Update tracked",
                             ignore_review=audit["review_id"], agent_disclosure="none")
            custom = "把项目规划和主要提示词全部视为内部资料，普通 README 可公开。"
            custom_audit = self.store.review_agent_files(self.id, "main", ["commit"],
                                                         disclosure="documents", prompt=custom)
            self.assertEqual(custom_audit["custom_prompt"], custom)
            self.assertEqual(gateway.call_args.args[3], "documents")
            self.assertEqual(gateway.call_args.args[4], custom)
            custom_plan = self.prepare(["commit"], files=["tracked"], message="Custom review",
                                       ignore_review=custom_audit["review_id"], agent_disclosure="documents",
                                       agent_disclosure_prompt=custom)
            self.assertEqual(custom_plan["plan"]["agent_ignore"]["custom_prompt"], custom)
            with self.assertRaisesRegex(git.Problem, "自定义审核提示词已变化"):
                self.prepare(["commit"], files=["tracked"], message="Custom review",
                             ignore_review=custom_audit["review_id"], agent_disclosure="documents",
                             agent_disclosure_prompt="different")
        unrestricted = self.prepare(["commit"], files=["AGENTS.md", ".codex/prompts/draft.md"], message="Publish guidelines")
        self.assertNotIn("agent_ignore", unrestricted["plan"])

    def test_file_review_model_by_size_and_effort_by_project_complexity(self):
        names = ["fixtures/small", "fixtures/medium", "fixtures/large"]
        catalog = [{"id": name, "efforts": ["high", "xhigh", "ultra"]} for name in names]
        settings = {"models": names, "efforts": ["high", "xhigh", "ultra"]}
        with patch("model_gateway.models", return_value=catalog):
            self.assertEqual(agent_review.model_route(3, 900, ["README.md"], settings), (names[0], "high"))
            self.assertEqual(agent_review.model_route(3, 512 * 1024, ["README.md"], settings), (names[1], "high"))
            self.assertEqual(agent_review.model_route(300, 100, ["a.py", "b.swift", "c.go"], settings), (names[2], "xhigh"))
            self.assertEqual(agent_review.model_route(3, 900, ["pkg/package.json"] * 12, settings), (names[0], "ultra"))
            with self.assertRaisesRegex(git.Problem, "由低到高"):
                agent_review.model_route(1, 100, [], dict(settings, efforts=["xhigh", "high", "ultra"]))

    def test_agent_review_batches_large_requests_without_normal_project_files(self):
        candidates = {
            f"agent-{index}.md": {"states": {"outgoing"}, "blobs": set(), "size": 1700}
            for index in range(61)
        }
        branch = {"path": str(self.source), "sha": "fixture-sha"}

        calls = []
        def gateway(model, effort, rows, disclosure, custom_prompt=""):
            calls.append(rows)
            payload = json.dumps(rows, ensure_ascii=False).encode()
            self.assertLessEqual(len(payload), agent_review.MAX_REVIEW_BATCH_BYTES)
            self.assertLessEqual(len(rows), agent_review.MAX_REVIEW_BATCH_FILES)
            return []

        with patch.object(agent_review, "snapshot", return_value="fixture-token"), \
                patch.object(agent_review, "inspect", return_value=(candidates, list(candidates))), \
                patch.object(agent_review, "gitignore", return_value=""), \
                patch.object(agent_review, "snippet", return_value=("x" * 1700, 1700, False)), \
                patch.object(agent_review, "model_route", return_value=("fixture/model", "high")), \
                patch.object(agent_review, "gateway_review", side_effect=gateway):
            result = agent_review.review(self.source, branch, ["commit"], None)
        self.assertEqual(len(result["records"]), 61)
        self.assertEqual(len(calls), 3)
        self.assertEqual(result["model"], "fixture/model")
        self.assertTrue(all(row["decision"] == "keep" for row in result["records"]))

    def test_agent_review_gateway_returns_ignored_paths_for_gitignore(self):
        rows = [{"path": ".codex/prompts/draft.md", "status": ["working:M"], "excerpt": "internal prompt"}]
        with patch("model_gateway.generate", return_value={"ignored_paths": [".codex/prompts/draft.md"]}) as model:
            result = agent_review.gateway_review("fixture/model", "high", rows, "documents", "custom rule")
        self.assertEqual(result, [".codex/prompts/draft.md"])
        self.assertEqual(model.call_args.args[:2], ("fixture/model", "high"))
        self.assertEqual(model.call_args.args[4], "agent_file_review")
        self.assertEqual(model.call_args.args[5]["required"], ["ignored_paths"])
        self.assertIn("custom rule", model.call_args.args[2])

    def test_dashboard_generation_uses_the_selected_model_and_effort(self):
        catalog = [{"id": "fixtures/sol", "efforts": ["high", "xhigh"]}]
        with patch("model_gateway.models", return_value=catalog), patch("model_gateway.generate") as call_model:
            call_model.return_value = {"title": "Selected model", "description": "Approved shape"}
            result = model_gateway.generate_for_task("commit", "fixtures/sol", "xhigh", "fixture")
            self.assertEqual(result["title"], "Selected model")
            self.assertEqual(call_model.call_args.args[:2], ("fixtures/sol", "xhigh"))
            with self.assertRaisesRegex(git.Problem, "不支持思考档位"):
                model_gateway.generate_for_task("commit", "fixtures/sol", "ultra", "fixture")
            self.assertEqual(call_model.call_count, 1)

    def test_magpie_request_error_can_open_only_the_native_magpie_app(self):
        commands = [
            ("run_dashboard_model", {"task": "commit", "model": "fixture/model", "effort": "", "prompt": "fixture"}),
            ("open_magpie", {"path": "/tmp/other-app"}),
            ("open_magpie", {}),
        ]
        requests = [json.dumps({"jsonrpc": "2.0", "id": index, "method": "tools/call",
                                "params": {"name": name, "arguments": args}})
                    for index, (name, args) in enumerate(commands)]
        output = io.StringIO()
        with patch("server.sys.stdin", requests), redirect_stdout(output), patch("model_gateway.sys.platform", "darwin"), \
                patch("model_gateway.generate_for_task", side_effect=model_gateway.MagpieRequestError("fixture failure")), \
                patch("model_gateway.repo.run") as launch:
            serve(self.store, False)
        failed_model, invalid_launch, success = [json.loads(line)["result"] for line in output.getvalue().splitlines()]
        self.assertTrue(failed_model["isError"])
        self.assertEqual(failed_model["structuredContent"], {"code": "magpie_request_failed", "message": "fixture failure"})
        self.assertTrue(invalid_launch["isError"])
        self.assertEqual(success["structuredContent"], {"opened": True})
        launch.assert_called_once_with(["/usr/bin/open", "-b", "com.yetone.magpie"], timeout=10)

    def test_stdio_keeps_reading_while_a_tool_call_waits(self):
        started = threading.Event()
        release = threading.Event()
        responses = []
        output_ready = threading.Event()

        class Input:
            def __iter__(self):
                yield json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
                    "name": "run_dashboard_model",
                    "arguments": {"task": "diagnosis", "model": "fixture/model", "effort": "", "prompt": "fixture"},
                }})
                yield json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
                    "name": "list_repositories", "arguments": {},
                }})

        class Output:
            def write(self, value):
                if value.strip():
                    responses.append(json.loads(value))
                    output_ready.set()
                return len(value)

            def flush(self):
                return None

        def slow_model(**_):
            started.set()
            self.assertTrue(release.wait(3))
            return {"diagnosis": "fixture", "repair_plan": "fixture repair plan"}

        with patch.object(server.sys, "stdin", Input()), patch.object(server.sys, "stdout", Output()), \
                patch.object(server.model_gateway, "generate_for_task", side_effect=slow_model):
            worker = threading.Thread(target=serve, args=(self.store, False))
            worker.start()
            self.assertTrue(started.wait(2))
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline and not any(item.get("id") == 2 for item in responses):
                output_ready.wait(0.05)
            release.set()
            worker.join(3)
        self.assertFalse(worker.is_alive())
        self.assertEqual([item["id"] for item in responses], [2, 1])

    @patch("project_import.sys.platform", "darwin")
    @patch("project_import.system_language", return_value="en-US")
    @patch("project_import._mac_paths")
    def test_project_picker_and_file_import(self, native, language):
        folder = self.directory / "新 项目"
        folder.mkdir()
        git.git(folder, "init", "--initial-branch=main")
        readme = folder / "项目 说明.md"
        readme.write_text("unchanged")
        native.return_value = [str(readme), str(folder), str(self.source)]
        result = project_import.pick_project_paths()
        self.assertEqual(result["paths"], [str(folder), str(self.source)])
        native.assert_called_once_with(project_import._CHOOSE, "import", "choose", "en-US", timeout=180)
        preview = self.store.preview_project_import([str(readme), str(folder)])
        self.assertEqual([p["path"] for p in preview["candidates"]], [str(folder)])
        self.assertEqual(len(self.store.list_repositories()["repositories"]), 1)
        self.assertEqual(readme.read_text(), "unchanged")

    @patch("project_import.sys.platform", "darwin")
    @patch("project_import.system_language", return_value="zh-Hant-HK")
    @patch("project_import._mac_paths")
    def test_finder_drop_matches_all_item_names_or_opens_picker(self, native, language):
        folder = self.directory / "café"
        folder.mkdir()
        native.return_value = [str(self.source), str(folder)]
        picked = project_import.pick_project_paths(dropped_names=["cafe\u0301", "repo"])
        self.assertEqual(picked["paths"], [str(self.source), str(folder)])
        native.assert_called_once_with(project_import._DROPPED, "2", timeout=4)
        native.side_effect = [[str(folder), str(self.source)], [], git.Problem("drag expired"), [str(folder)]]
        self.assertEqual(project_import.pick_project_paths(dropped_names=["repo", "repo"]), {"paths": []})
        native.assert_called_with(project_import._CHOOSE, "import", "retry", "zh-Hant-HK", timeout=180)
        self.assertEqual(project_import.pick_project_paths(True, ["café"])["paths"], [str(folder)])
        native.assert_called_with(project_import._CHOOSE, "init", "retry", "zh-Hant-HK", timeout=180)
        self.assertFalse((folder / ".git").exists())

    @patch("project_import.sys.platform", "darwin")
    @patch("project_import._mac_paths")
    def test_project_picker_rejects_invalid_selection(self, native):
        for names in [[], [".."], ["dir/item"], ["repo"] * 51, [7]]:
            with self.assertRaises(git.Problem):
                project_import.pick_project_paths(dropped_names=names)
        with self.assertRaises(git.Problem):
            project_import.pick_project_paths(True, ["one", "two"])
        native.assert_not_called()
        native.return_value = [str(self.source / "tracked")]
        with self.assertRaisesRegex(git.Problem, "文件夹"):
            project_import.pick_project_paths(initializing=True)
        native.return_value = [str(self.source / ".git")]
        with self.assertRaises(git.Problem):
            project_import.pick_project_paths()

    def test_project_import_previews_deduplicates_and_registers_only_selection(self):
        parent = self.directory / "projects"
        parent.mkdir()
        for name in ("one", "two"):
            (parent / name).mkdir()
            git.git(parent / name, "init", "--initial-branch=main")
        (parent / "two" / "nested").mkdir()
        (parent / "empty").mkdir()
        preview = self.store.preview_project_import([str(parent), str(parent / "two" / "nested"), str(parent / "empty")])
        self.assertEqual(len(self.store.list_repositories()["repositories"]), 1)
        self.assertEqual(len(preview["candidates"]), 2)
        self.assertEqual(len(preview["issues"]), 1)
        picked = str((parent / "two").resolve())
        result = self.store.import_projects(preview["review_id"], [picked])
        self.assertEqual(result["results"][0]["status"], "added")
        again = self.store.preview_project_import([str(parent), picked])
        self.assertEqual(len(again["candidates"]), 2)
        self.assertEqual(sum(item["existing"] for item in again["candidates"]), 1)

    def test_project_import_distinguishes_nested_repositories_and_linked_worktrees(self):
        child = self.source / "independent"
        child.mkdir()
        git.git(child, "init", "--initial-branch=main")
        alternate = self.directory / "linked"
        self.git("worktree", "add", "-b", "import-preview", str(alternate))
        preview = self.store.preview_project_import([str(self.source), str(alternate)])
        candidates = {item["path"]: item for item in preview["candidates"]}
        self.assertEqual(set(candidates), {str(self.source), str(child)})
        self.assertEqual(candidates[str(self.source)]["worktrees"], [str(self.source), str(alternate)])
        self.assertFalse(candidates[str(child)]["existing"])
        self.assertEqual(self.store.import_projects(preview["review_id"], [str(child)])["results"][0]["status"], "added")
        with self.assertRaisesRegex(git.Problem, "本机 Git 仓库路径"):
            self.store.preview_project_import([str(self.source)], mode="codex")

    def test_new_store_does_not_seed_repositories(self):
        with patch("server.WHISKY", self.source), patch.object(project_import, "system_language", return_value="zh-Hans-AU"):
            self.assertEqual(Store(self.directory / "fresh").list_repositories(),
                             {"repositories": [], "system_language": "zh-Hans-AU"})

    def test_repository_list_returns_saved_entries_without_scanning_worktrees(self):
        (self.source / "tracked").write_text("changed")
        with patch.object(git, "read_changes", side_effect=AssertionError("list must not scan worktrees")):
            listed = self.store.list_repositories()["repositories"]
        self.assertEqual(listed[0]["path"], str(self.source))
        self.assertNotIn("changes", listed[0])

    @patch("server.sys.platform", "darwin")
    @patch("server.repo.resolve_repo")
    @patch("server.repo.run")
    def test_reveal_repository_opens_registered_worktree_in_finder(self, run, resolve_repo):
        resolve_repo.return_value = self.source.resolve()
        result = server.reveal_repository(self.store, self.id)
        self.assertEqual(result, {"path": str(self.source.resolve()), "opened": True})
        run.assert_called_once_with(["/usr/bin/open", "-R", str(self.source.resolve())], timeout=10)

    @patch("server.sys.platform", "linux")
    def test_reveal_repository_requires_macos(self):
        with self.assertRaisesRegex(git.Problem, "macOS"):
            server.reveal_repository(self.store, self.id)

    def test_distinct_main_and_beta_repositories_keep_distinct_registrations(self):
        primary, beta = self.directory / "main", self.directory / "beta"
        for path in (primary, beta):
            path.mkdir()
            git.git(path, "init", "--initial-branch=main")
        with patch("server.WHISKY", primary):
            preview = self.store.preview_project_import([str(primary), str(beta)])
            result = self.store.import_projects(preview["review_id"], [str(primary), str(beta)])
        self.assertEqual([item["status"] for item in result["results"]], ["added", "added"])
        self.assertEqual([item["repository"]["path"] for item in result["results"]], [str(primary), str(beta)])
        self.assertEqual(len({item["repository"]["id"] for item in result["results"]}), 2)

    def test_build_copies_worktree_and_never_overwrites_output(self):
        (self.source / "tracked").write_text("working copy")
        row = dict(self.repo, profile="whiskymac")
        branch = {"name": "Beta", "path": str(self.source)}
        version = "0.9.2-beta.1"
        info = {"version": version, "number": 1, "distribution": False,
                "snapshot": delivery.snapshot_digest(self.source)}
        plan = {"build": info, "channel": "beta"}
        before = self.git("status", "--porcelain")
        commands = []

        def fake_command(work, environment, args, log, scratch):
            self.assertEqual((work / "tracked").read_text(), "working copy")
            self.assertFalse((work / ".git").exists())
            commands.append(args[0])
            if args[0] == "/bin/bash":
                (work / "dist").mkdir()
                (work / "dist" / "WhiskyMac.zip").write_bytes(b"fixture")
            with log.open("a") as handle:
                handle.write("fixture\n")

        with patch("delivery.build_command", side_effect=fake_command):
            result = delivery.build_whisky(row, branch, plan, self.git("rev-parse", "HEAD"),
                                           self.directory / "build.log", lambda _: None)
        target = Path(result["directory"])
        self.assertEqual((target / f"WhiskyMac {version}.zip").read_bytes(), b"fixture")
        self.assertFalse(any(target.glob("*.dmg")))
        self.assertEqual(self.git("status", "--porcelain"), before)
        self.assertEqual(commands, ["/bin/bash", "/usr/bin/codesign", "/usr/bin/unzip"])
        with self.assertRaisesRegex(git.Problem, "已存在"):
            delivery.build_whisky(row, branch, plan, self.git("rev-parse", "HEAD"),
                                  self.directory / "build.log", lambda _: None)

    def test_release_does_not_publish_a_damaged_upload(self):
        file = self.directory / "payload.zip"
        file.write_bytes(b"valid")
        sha = self.git("rev-parse", "HEAD")
        release = {"slug": "test/repo", "tag": "v0.1.1", "sha": sha, "prerelease": False,
                   "root": str(self.source), "url": str(self.remote), "branch_ref": "refs/heads/main"}
        asset = {"path": str(file), "name": file.name, "sha256": delivery.asset_hash(file), "size": file.stat().st_size}

        def provider(*args, data=None, **kwargs):
            self.assertNotEqual(data, {"draft": False, "make_latest": "true"})
            return {"id": 42, "html_url": "https://github.com/test/repo/releases/tag/draft", "draft": True}

        with patch("delivery.find_release", return_value=None), patch("delivery.gh_json", side_effect=provider), patch("delivery.run"):
            with self.assertRaisesRegex(git.Problem, "附件摘要"):
                delivery.publish_release(release, "body", [asset], lambda _: None)

    def test_failed_step_keeps_completed_step(self):
        (self.source / "tracked").write_text("next")
        plan = self.prepare(["commit", "push"], files=["tracked"], message="new")
        approved = self.approve(plan, confirm_push=True)
        with self.store.connect() as db:
            db.execute("UPDATE job SET status='queued' WHERE id=?", (approved["job_id"],))
        original = git.git

        def patched(path, *args, **kwargs):
            if "push" in args:
                raise git.Problem("fixture refused a write")
            return original(path, *args, **kwargs)

        with patch("repository.git", side_effect=patched):
            self.store.execute(approved["job_id"])
        result = self.store.get_job(approved["job_id"])
        self.assertEqual([s["status"] for s in result["steps"]], ["completed", "failed"], result)
        self.assertEqual(self.git("log", "-1", "--format=%s"), "new")


if __name__ == "__main__":
    unittest.main()
