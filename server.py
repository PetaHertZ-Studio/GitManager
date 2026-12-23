"""Magpie stdio MCP and durable execution worker for the Git dashboard."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
import fcntl
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import sqlite3
import stat
import subprocess
import sys
import threading
import time
import uuid

import agent_review
import commit_metadata
import commit_prompt
import delivery
import github_remote
import gitignore_rules
import integration
import model_gateway
import project_import
import repository as repo

ROOT = Path(__file__).resolve().parent
WHISKY = Path.home() / "Desktop/Develop/个人项目/独立/WhiskyMac/main"
ACTIONS = ("commit", "notes", "build", "push", "release")
APPROVAL_SECONDS = 1800
PRIVATE = (".env", ".codex", ".agents", ".ssh")
PROTOCOLS = {"2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"}
MCP_CALL_WORKERS = 4
SQLITE_TIMEOUT = 15


def ident():
    return uuid.uuid4().hex


def decode(row):
    return json.loads(row)


def encode(data):
    return json.dumps(data, ensure_ascii=True, sort_keys=True, separators=(",", ":"))


def tokenhash(ticket):
    return hashlib.sha256(ticket.encode()).hexdigest()


def approval_expired(row):
    return row["status"] == "approved" and time.time() - row["approved"] >= APPROVAL_SECONDS


def is_private(name):
    return any(seg in PRIVATE or seg.startswith(".env.") or seg.lower().endswith((".p12", ".pem", ".p8", ".key"))
               for seg in Path(name).parts)


def commit_allowed(name):
    if agent_review.protected(name):
        return False
    parts = Path(name.casefold()).parts
    team_agent_text = bool({".codex", ".agents"}.intersection(parts)) and agent_review.project_agent_document(parts)
    return not is_private(name) or team_agent_text


class Store:
    def __init__(self, directory):
        self.dir = directory.resolve()
        self.dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.dir, 0o700)
        self.path = self.dir / "dashboard.sqlite3"
        self.schema_lock = self.dir / ".dashboard.sqlite3.schema.lock"
        self.sync_workers = ThreadPoolExecutor(max_workers=2, thread_name_prefix="remote-sync")
        self.sync_checks = {}
        with self.schema_initialization_lock():
            with self.connect() as db:
                db.executescript("""
                    CREATE TABLE IF NOT EXISTS repository (id TEXT PRIMARY KEY, common TEXT UNIQUE, data TEXT);
                    CREATE TABLE IF NOT EXISTS job (
                        id TEXT PRIMARY KEY, repo_id TEXT, plan TEXT, status TEXT, created REAL,
                        digest TEXT, ticket_hash TEXT, approved REAL, started REAL, ended REAL,
                        pid INTEGER, steps TEXT, error TEXT
                    );
                    CREATE TABLE IF NOT EXISTS remote_observation (
                        url TEXT, ref TEXT, at REAL, PRIMARY KEY(url, ref)
                    );
                    CREATE TABLE IF NOT EXISTS dashboard_review (
                        id TEXT PRIMARY KEY, kind TEXT, created REAL, data TEXT
                    );
                    CREATE TABLE IF NOT EXISTS event (
                        id INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT, at REAL, text TEXT
                    );
                """)

    @contextmanager
    def schema_initialization_lock(self):
        with self.schema_lock.open("a+") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=SQLITE_TIMEOUT)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout = 15000")
        try:
            with db:
                yield db
        finally:
            db.close()

    def register(self, path, label=""):
        return self._register(path, label)[0]

    def _register(self, path, label=""):
        if not isinstance(path, str) or not path.strip() or len(path) > 2000:
            raise repo.Problem("请输入本机 Git 仓库的路径。")
        if not isinstance(label, str) or len(label) > 80:
            raise repo.Problem("仓库名称最多 80 个字符。")
        root, common = repo.worktree(path.strip())
        anchor = WHISKY.resolve()
        is_whisky = root == anchor
        if root == anchor.parent / "beta" and anchor.is_dir():
            try:
                anchor_root, anchor_common = repo.worktree(anchor)
                is_whisky = anchor_root == anchor and anchor_common == common
            except (OSError, repo.Problem):
                pass
        if is_whisky:
            root = anchor
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT data FROM repository WHERE common=?", (str(common),)).fetchone()
            if existing:
                return decode(existing["data"]), False
            data = {"id": "whiskymac" if is_whisky else ident(), "label": label.strip() or root.name,
                    "path": str(root), "common": str(common), "profile": "whiskymac" if is_whisky else "generic"}
            db.execute("INSERT INTO repository VALUES (?,?,?)", (data["id"], data["common"], encode(data)))
        return data, True

    def list_repositories(self):
        with self.connect() as db:
            items = db.execute("SELECT data FROM repository ORDER BY id != 'whiskymac', rowid").fetchall()
        # Do not scan every registered worktree during connection startup.
        # A single iCloud or external-disk placeholder can make Git block or
        # fail while the picker itself only needs the saved repository entries.
        return {"repositories": [decode(row["data"]) for row in items],
                "system_language": project_import.system_language()}

    def rename_repository(self, repo_id, label):
        label = label.strip()
        if not label or len(label) > 80 or any(ord(char) < 32 for char in label):
            raise repo.Problem("请输入仓库显示名称，最多 80 个字符。")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            entry = self.repository(repo_id, db)
            entry["label"] = label
            db.execute("UPDATE repository SET data=? WHERE id=?", (encode(entry), repo_id))
        return {"repository": entry}

    def assert_repository_idle(self, db, repo_id):
        if db.execute("SELECT 1 FROM job WHERE repo_id=? AND status IN ('queued','running')", (repo_id,)).fetchone():
            raise repo.Problem("此仓库还有正在执行的任务，请在任务结束后再操作。")

    def preview_repository_removal(self, repo_id, mode):
        if mode not in ("unregister", "remove_git"):
            raise repo.Problem("请选择有效的移除方式。")
        with self.connect() as db:
            entry = self.repository(repo_id, db)
            self.assert_repository_idle(db, repo_id)
        plan = {"repository": entry, "mode": mode}
        if mode == "remove_git":
            plan["git"] = repo.git_removal_snapshot(entry)
            if plan["git"]["metadata"][0] != self.dir.stat().st_dev:
                raise repo.Problem("Git 元数据和恢复目录位于不同磁盘，无法安全移动。可以仅从面板移除。")
        review_id = self.save_review("repository-removal", plan)
        return {"review_id": review_id, "repository": entry, "mode": mode,
                "recovery_path": str(self.git_recovery_path(review_id)) if "git" in plan else None}

    def git_recovery_path(self, review_id):
        return self.dir / "removed-git" / review_id / "git-metadata"

    def archive_git_metadata(self, entry, snapshot, recovery):
        root = Path(entry["path"])
        if recovery.is_dir() and not os.path.lexists(root / ".git"):
            saved, folder = recovery.lstat(), root.lstat()
            if ([saved.st_dev, saved.st_ino] == snapshot["metadata"] and stat.S_ISDIR(saved.st_mode)
                    and [folder.st_dev, folder.st_ino] == snapshot["root"]):
                return
        if repo.git_removal_snapshot(entry) != snapshot:
            raise repo.Problem("Git 元数据已变化，请重新预览。")
        recovery.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        with ExitStack() as handles:
            source = os.open(root, flags)
            handles.callback(os.close, source)
            target = os.open(recovery.parent, flags)
            handles.callback(os.close, target)
            folder = os.fstat(source)
            metadata = os.stat(".git", dir_fd=source, follow_symlinks=False)
            if ([folder.st_dev, folder.st_ino] != snapshot["root"] or
                    [metadata.st_dev, metadata.st_ino] != snapshot["metadata"] or not stat.S_ISDIR(metadata.st_mode)):
                raise repo.Problem("Git 元数据或项目路径已变化，请重新预览。")
            if os.path.lexists(recovery):
                raise repo.Problem("恢复目录已被占用，请重新预览。")
            os.rename(".git", recovery.name, src_dir_fd=source, dst_dir_fd=target)

    def remove_repository(self, review_id, confirmation=""):
        recovery = original = None
        try:
            with self.connect() as db:
                db.execute("BEGIN IMMEDIATE")
                row = db.execute("SELECT kind,created,data FROM dashboard_review WHERE id=?", (review_id,)).fetchone()
                if not row or row["kind"] not in ("repository-removal", "repository-removed"):
                    raise repo.Problem("移除计划已过期，请重新预览。")
                if row["kind"] == "repository-removed":
                    return decode(row["data"])
                if time.time() - row["created"] >= 3600:
                    raise repo.Problem("移除计划已过期，请重新预览。")
                plan = decode(row["data"])
                entry = plan["repository"]
                repo_id = entry["id"]
                if self.repository(repo_id, db) != entry:
                    raise repo.Problem("仓库登记已修改，请重新预览。")
                self.assert_repository_idle(db, repo_id)
                if "git" in plan:
                    if confirmation != entry["label"]:
                        raise repo.Problem("请输入预览中的完整仓库名称以确认移除本机 Git。")
                    target = self.git_recovery_path(review_id)
                    self.archive_git_metadata(entry, plan["git"], target)
                    recovery, original = target, Path(entry["path"]) / ".git"
                db.execute("DELETE FROM repository WHERE id=?", (repo_id,))
                db.execute("DELETE FROM job WHERE repo_id=? AND status='prepared'", (repo_id,))
                db.execute("UPDATE job SET status='failed',ended=?,ticket_hash=NULL,error=? WHERE repo_id=? AND status='approved'",
                           (time.time(), "仓库已从面板移除，确认凭据已失效。", repo_id))
                result = {"repository": entry, "mode": plan["mode"], "recovery_path": str(recovery) if recovery else None}
                db.execute("UPDATE dashboard_review SET kind='repository-removed',data=? WHERE id=?", (encode(result), review_id))
            return result
        except (OSError, sqlite3.Error) as exc:
            if recovery is not None:
                try:
                    if os.path.lexists(original):
                        raise OSError("Git directory already exists")
                    recovery.rename(original)
                except OSError as restore_error:
                    raise repo.Problem(f"登记未能更新。Git 元数据已保存在 {recovery}。") from restore_error
            raise repo.Problem("无法移除仓库。" + repo.safe_error(exc)) from exc

    def save_review(self, kind, data):
        review_id = ident()
        with self.connect() as db:
            db.execute("DELETE FROM dashboard_review WHERE created < ?", (time.time() - 86400,))
            db.execute("INSERT INTO dashboard_review VALUES (?,?,?,?)", (review_id, kind, time.time(), encode(data)))
        return review_id

    def read_review(self, review_id, kind):
        with self.connect() as db:
            row = db.execute("SELECT created,data FROM dashboard_review WHERE id=? AND kind=?", (review_id, kind)).fetchone()
        if not row or time.time() - row["created"] >= 3600:
            raise repo.Problem("审核已过期，请重新预览。")
        return decode(row["data"])

    def preview_project_import(self, paths, mode="local"):
        if mode != "local":
            raise repo.Problem("请用本机 Git 仓库路径重新扫描。")
        result = project_import.candidates(paths, self.list_repositories()["repositories"])
        review_id = self.save_review("import", result["candidates"])
        return {"review_id": review_id, **result}

    def preview_repository_init(self, path, branch="main"):
        branch = branch.strip()
        if not branch or len(branch) > 200:
            raise repo.Problem("请输入有效的初始分支名，例如 main。")
        plan = project_import.init_target(path, branch)
        return {"review_id": self.save_review("init", plan), "path": plan["path"], "branch": plan["branch"]}

    def initialize_repository(self, review_id):
        plan = self.read_review(review_id, "init")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM dashboard_review WHERE id=? AND kind='init'", (review_id,)).fetchone():
                raise repo.Problem("初始化计划已使用，请刷新或导入现有仓库。")
            if project_import.init_target(plan["path"], plan["branch"]) != plan:
                raise repo.Problem("目标目录已变化，请重新预览。")
            repo.git(plan["path"], "init", "--template=", "--initial-branch=" + plan["branch"], "--", plan["path"])
            db.execute("DELETE FROM dashboard_review WHERE id=? AND kind='init'", (review_id,))
        try:
            entry = self.register(plan["path"])
        except (OSError, RuntimeError, sqlite3.Error) as exc:
            raise repo.Problem("Git 仓库已初始化。登记失败，可通过「导入仓库」添加。"
                               + repo.safe_error(exc)) from exc
        return {"repository": entry, "branch": plan["branch"]}

    def preview_remote_add(self, repo_id, url, name="origin"):
        entry = self.repository(repo_id)
        root = repo.resolve_repo(entry)
        name, url = name.strip(), url.strip()
        repo.check_new_remote(root, name, url)
        plan = {"repo_id": repo_id, "path": str(root), "common": entry["common"], "name": name, "url": url}
        review_id = self.save_review("remote-add", plan)
        return {"review_id": review_id, "path": plan["path"], "repository": entry["label"], "name": name, "url": url}

    def add_remote(self, review_id):
        plan = self.read_review(review_id, "remote-add")
        entry = self.repository(plan["repo_id"])
        root = repo.resolve_repo(entry)
        if str(root) != plan["path"] or entry["common"] != plan["common"]:
            raise repo.Problem("本机仓库已变化，请重新预览。")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM dashboard_review WHERE id=? AND kind='remote-add'", (review_id,)).fetchone():
                raise repo.Problem("远程配置计划已使用，请刷新仓库。")
            repo.check_new_remote(root, plan["name"], plan["url"])
            repo.git(root, "remote", "add", "--", plan["name"], plan["url"])
            db.execute("DELETE FROM dashboard_review WHERE id=? AND kind='remote-add'", (review_id,))
        return {"name": plan["name"], "url": plan["url"]}

    def preview_github_remote(self, repo_id, owner, repository_name, visibility="private", protocol="https", name="origin"):
        entry = self.repository(repo_id)
        root = repo.resolve_repo(entry)
        remote = github_remote.preview(owner.strip(), repository_name.strip(), visibility, protocol)
        name = name.strip()
        repo.check_new_remote(root, name, remote["url"])
        plan = {**remote, "repo_id": repo_id, "path": str(root), "common": entry["common"], "name": name}
        review_id = self.save_review("github-remote", plan)
        return {"review_id": review_id, "repository": entry["label"], "path": plan["path"], "name": name,
                **{key: plan[key] for key in ("slug", "visibility", "protocol", "url")}}

    def create_github_remote(self, review_id):
        plan = self.read_review(review_id, "github-remote")
        entry = self.repository(plan["repo_id"])
        root = repo.resolve_repo(entry)
        if str(root) != plan["path"] or entry["common"] != plan["common"]:
            raise repo.Problem("本机仓库已变化，请重新预览。")
        if github_remote.account() != plan["account"]:
            raise repo.Problem("GitHub 登录账号已切换，请重新预览。")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            repo.check_new_remote(root, plan["name"], plan["url"])
            # Consume the approval before the external write, including when the response times out.
            claimed = db.execute("DELETE FROM dashboard_review WHERE id=? AND kind='github-remote'", (review_id,))
            if claimed.rowcount != 1:
                raise repo.Problem("创建计划已使用，请重新预览。")
        created = github_remote.create(plan)
        try:
            root = repo.resolve_repo(entry)
            repo.check_new_remote(root, plan["name"], plan["url"])
            repo.git(root, "remote", "add", "--", plan["name"], plan["url"])
        except (OSError, repo.Problem) as exc:
            return {**created, "name": plan["name"], "linked": False, "error": repo.safe_error(exc)}
        return {**created, "name": plan["name"], "linked": True}

    def import_projects(self, review_id, paths, label=""):
        candidates = {item["path"]: item for item in self.read_review(review_id, "import")}
        if not paths or not all(isinstance(path, str) and path in candidates for path in paths):
            raise repo.Problem("请选择预览过的项目路径。")
        if label and (len(paths) != 1 or len(label) > 80):
            raise repo.Problem("自定义名称适用于单个项目，最多 80 字。")
        results = []
        for path in dict.fromkeys(paths):
            item = candidates[path]
            try:
                _, common = repo.worktree(path)
                if str(common) != item["common"]:
                    raise repo.Problem("仓库路径已变化，请重新扫描。")
                entry, added = self._register(path, label or item["label"][:80])
                results.append({"path": path, "status": "added" if added else "existing", "repository": entry})
            except (OSError, ValueError, RuntimeError) as exc:
                results.append({"path": path, "status": "failed", "error": repo.safe_error(exc)})
        return {"results": results}

    def repository(self, repo_id, db=None):
        if db is None:
            with self.connect() as connection:
                return self.repository(repo_id, connection)
        row = db.execute("SELECT data FROM repository WHERE id=?", (repo_id,)).fetchone()
        if not row:
            raise repo.Problem("仓库未登记。")
        return decode(row["data"])

    def row(self, job_id):
        with self.connect() as db:
            row = db.execute("SELECT * FROM job WHERE id=?", (job_id,)).fetchone()
        if not row:
            raise repo.Problem("任务不存在。")
        return row

    def event(self, job_id, text):
        with self.connect() as db:
            db.execute("INSERT INTO event(job_id,at,text) VALUES(?,?,?)", (job_id, time.time(), repo.safe_error(text)))

    def steps(self, job_id, steps):
        with self.connect() as db:
            db.execute("UPDATE job SET steps=? WHERE id=?", (encode(steps), job_id))

    def finish(self, job_id, status, error=None):
        with self.connect() as db:
            db.execute("UPDATE job SET status=?,error=?,ended=? WHERE id=?", (status, error, time.time(), job_id))

    def describe_job(self, row, events=True):
        plan = decode(row["plan"])
        item = {
            "job_id": row["id"], "status": row["status"], "created": row["created"], "started": row["started"],
            "ended": row["ended"], "error": row["error"], "steps": decode(row["steps"]),
            "repo_id": row["repo_id"], "branch": plan["branch"]["name"],
            "actions": plan["actions"], "version": plan.get("version"),
            "skip_commit_tests": plan.get("commit", {}).get("skip_tests", False),
        }
        if approval_expired(row):
            item.update(status="expired", error="这份计划的确认已过期。请重新预览并确认。")
        if events:
            with self.connect() as db:
                rows = db.execute("SELECT at,text FROM event WHERE job_id=? ORDER BY id DESC LIMIT 45", (row["id"],)).fetchall()
            item["events"] = [dict(x) for x in reversed(rows)]
            logfile = self.dir / (row["id"] + ".log")
            if logfile.is_file():
                with logfile.open("rb") as handle:
                    handle.seek(max(0, logfile.stat().st_size - 6000))
                    item["log"] = repo.safe_error(handle.read().decode(errors="replace")[-1800:])
        return item

    def get_job(self, job_id):
        row = self.row(job_id)
        if row["status"] in ("queued", "running") and time.time() - (row["started"] or row["approved"]) > 35:
            pid = row["pid"]
            active = False
            if pid:
                try:
                    os.kill(pid, 0)
                    active = True
                except ProcessLookupError:
                    pass
            if not active:
                self.finish(job_id, "failed", "执行进程已中断，请先核对已完成的操作。")
                row = self.row(job_id)
        return self.describe_job(row)

    def list_jobs(self, repo_id):
        self.repository(repo_id)
        with self.connect() as db:
            rows = db.execute("SELECT * FROM job WHERE repo_id=? AND status!='prepared' ORDER BY created DESC LIMIT 18",
                              (repo_id,)).fetchall()
        return {"jobs": [self.describe_job(r, events=False) for r in rows]}

    def last_remote_observation(self, target):
        with self.connect() as db:
            observed = db.execute("SELECT at FROM remote_observation WHERE url=? AND ref=?",
                                  (target["url"], target["ref"])).fetchone()
        return {"last_success": observed["at"]} if observed else {}

    def inspect_remote(self, root, sha, target):
        try:
            refs = repo.remote_refs(root, target["url"], target["ref"])
            now = time.time()
            sync = repo.compare(root, sha, refs.get(target["ref"]))
            with self.connect() as db:
                db.execute("INSERT OR REPLACE INTO remote_observation VALUES(?,?,?)", (target["url"], target["ref"], now))
            return {**sync, "checked_at": now, "last_success": now}
        except repo.Problem as exc:
            return {"status": "unknown", "checked_at": time.time(), "error": repo.safe_error(exc),
                    **self.last_remote_observation(target)}

    def start_remote_check(self, root, sha, target):
        now = time.monotonic()
        key = (root, sha, target["url"], target["ref"])
        for request_id, (old_key, started, future) in list(self.sync_checks.items()):
            if future.done() and now - started >= 60:
                del self.sync_checks[request_id]
            elif old_key == key and (not future.done() or now - started < 15):
                return request_id
        if sum(not job[2].done() for job in self.sync_checks.values()) >= 4:
            return None
        request_id = ident()
        self.sync_checks[request_id] = (key, now, self.sync_workers.submit(self.inspect_remote, root, sha, target))
        return request_id

    def repository_sync(self, sync_id):
        check = self.sync_checks.get(sync_id)
        if not check:
            raise repo.Problem("远程检查已过期，请刷新状态。")
        future = check[2]
        return {"sync": future.result() if future.done() else None}

    def inspect(self, repo_id, branch="", remote=True, background_sync=False):
        entry = self.repository(repo_id)
        root = repo.resolve_repo(entry)
        choices = repo.branches(entry, root=root)
        current = repo.active_branch(root)
        selected = next((b for b in choices if b["name"] == (branch or current)), choices[0] if choices else None)
        if not selected:
            raise repo.Problem("仓库没有可用的本地分支或工作树。")
        target_path = selected["path"]
        changes = [dict(change, commit_allowed=commit_allowed(change["path"]))
                   for change in repo.read_changes(target_path)]
        version, source = "", ""
        if selected["sha"]:
            tags = repo.git(root, "describe", "--tags", "--abbrev=0", "--match", "v[0-9]*", "--match", "[0-9]*", selected["sha"], optional=True)
            version = tags.stdout.strip() if tags.returncode == 0 else ""
            source = "可达的 Git 标签" if version else ""
        if not version and selected["sha"]:
            manifest = repo.git(root, "show", f"{selected['sha']}:package.json", optional=True)
            try:
                version = json.loads(manifest.stdout).get("version", "")
                source = "package.json" if version else ""
            except ValueError:
                pass
        sync = {"status": "unknown", "checked_at": time.time()}
        target = None
        sync_id = None
        try:
            target = repo.remote_target(entry, selected, root=root)
            if background_sync:
                sync_id = self.start_remote_check(root, selected["sha"], target)
                sync.update(self.last_remote_observation(target))
                if sync_id:
                    sync["status"] = "checking"
                else:
                    sync["error"] = "远程检查正在排队，请稍后刷新。"
            elif remote:
                sync = self.inspect_remote(root, selected["sha"], target)
            else:
                sync["error"] = "未检查远程"
        except repo.Problem as exc:
            sync["error"] = repo.safe_error(exc)
            if target:
                sync.update(self.last_remote_observation(target))
        github = repo.github_slug(target["url"]) if target else None
        release_reason = ("请先完成初始提交。" if not selected["sha"] else
                          "此分支需要可用的 GitHub 远程。" if not github else
                          "WhiskyMac 发布使用 main 或 Beta。" if entry["profile"] == "whiskymac" and
                          selected["name"] not in ("main", "Beta") else "")
        return {"repository": entry, "branches": choices, "selected": selected, "current_branch": current,
                "changes": changes, "version": version, "version_source": source, "packages": delivery.versions(entry),
                "coauthor_presets": commit_metadata.presets(),
                "remote": target, "sync": sync, "sync_id": sync_id,
                "can_build": entry["profile"] == "whiskymac" and bool(target_path and selected["sha"]) and selected["name"] in ("main", "Beta"),
                "can_release": not release_reason, "release_reason": release_reason, "github_repository": github}

    def preview_notes(self, repo_id, branch, version=""):
        entry = self.repository(repo_id)
        item = repo.select_branch(entry, branch)
        if not item["sha"]:
            raise repo.Problem("请先完成初始提交，再生成发布说明。")
        return repo.release_notes(entry["path"], item["sha"], version[:48])

    def commit_snapshot(self, item, files):
        if not item["path"]:
            raise repo.Problem("提交前需要该分支的已检出工作树。")
        if not isinstance(files, list) or any(not isinstance(f, str) or not commit_allowed(f) for f in files):
            raise repo.Problem("请选择可以提交的文件。凭据和 Agent 私有路径不可提交。")
        return repo.commit_snapshot(item["path"], files)

    def audit_remote(self, entry, branch, actions):
        if not {"push", "release"}.intersection(actions):
            return None
        target = repo.remote_target(entry, branch)
        refs = repo.remote_refs(entry["path"], target["url"], target["ref"])
        return dict(target, before=refs.get(target["ref"]))

    def review_agent_files(self, repo_id, branch, actions, routing=None,
                           disclosure=agent_review.DEFAULT_DISCLOSURE, prompt=""):
        if not actions or any(action not in ACTIONS for action in actions) or not {"commit", "push", "release"}.intersection(actions):
            raise repo.Problem("请选择提交、推送或发布。")
        entry = self.repository(repo_id)
        selected = repo.select_branch(entry, branch)
        remote = self.audit_remote(entry, selected, actions)
        before = remote["before"] if remote else None
        result = agent_review.review(entry["path"], selected, actions, before, routing, disclosure, prompt)
        audit_id = self.save_review("agent", {"repo_id": repo_id, "branch": selected, "actions": sorted(actions),
                                               "remote": remote, **result})
        return {"review_id": audit_id, **result}

    def git_diagnostic_context(self, repo_id, branch):
        entry = self.repository(repo_id)
        selected = repo.select_branch(entry, branch)
        path = selected["path"]
        if not path:
            return {"branch": branch, "checked_out": False}
        changes = repo.read_changes(path)
        tracked = repo.git(path, "ls-files", "-ci", "--exclude-standard", "-z").split("\0")
        safe_changes = [item for item in changes if not agent_review.protected(item["path"])]
        safe_tracked = [name for name in tracked if name and not agent_review.protected(name)]
        try:
            rules = agent_review.gitignore(path)
        except repo.Problem:
            rules = ""
        public_rules = [line for line in rules.splitlines() if not line.lstrip().startswith("#") and not agent_review.SECRET.search(line)]
        return {"branch": branch, "checked_out": True, "change_count": len(changes), "changes": safe_changes[:40],
                "tracked_despite_ignore": safe_tracked[:24], "ignore_rules": "\n".join(public_rules)[:3500]}

    def gitignore_branch(self, repo_id, branch, db=None):
        selected = repo.select_branch(self.repository(repo_id, db), branch)
        if not selected["path"]:
            raise repo.Problem("请选择已检出到工作树的分支。")
        return selected

    def gitignore_last_write(self, db, repo_id, selected):
        kind = self.gitignore_history_kind(repo_id, selected)
        row = db.execute("SELECT data FROM dashboard_review WHERE kind=? AND created>=?",
                         (kind, time.time() - 86400)).fetchone()
        return decode(row["data"]) if row else None

    @staticmethod
    def gitignore_history_kind(repo_id, selected):
        return "gitignore-applied:" + repo.fingerprint([repo_id, selected["name"], selected["path"]])

    def read_gitignore(self, repo_id, branch):
        selected = self.gitignore_branch(repo_id, branch)
        current = gitignore_rules.read(selected["path"])
        with self.connect() as db:
            last_write = self.gitignore_last_write(db, repo_id, selected)
        return {**current, "can_undo": bool(last_write and last_write["revision"] == current["revision"])}

    def check_gitignore(self, repo_id, branch, paths):
        selected = self.gitignore_branch(repo_id, branch)
        return {"matches": gitignore_rules.check(selected["path"], paths)}

    def preview_gitignore(self, repo_id, branch, revision, content=None, paths=None, undo=False):
        selected = self.gitignore_branch(repo_id, branch)
        current = gitignore_rules.read(selected["path"])
        if current["revision"] != revision:
            raise repo.Problem(".gitignore 已变化，请重新打开忽略规则。")
        previous = current["content"]
        checks = []
        if undo:
            if content is not None or paths:
                raise repo.Problem("请单独预览撤销操作。")
            with self.connect() as db:
                last_write = self.gitignore_last_write(db, repo_id, selected)
            if not last_write or last_write["revision"] != revision:
                raise repo.Problem("当前 .gitignore 已变化，无法撤销上一次保存。")
            after = last_write["previous"]
        else:
            after = gitignore_rules.from_editor(content, previous) if content is not None else previous
            if paths:
                after, checks = gitignore_rules.add_paths(selected["path"], after or "", paths,
                                                        existing_rules=after == previous)
            if after == "" and previous is None:
                after = None
            if after is not None:
                gitignore_rules.checked_bytes(after)
        if after == previous:
            return {"review_id": None, "diff": "", "checks": checks}
        plan = {"repo_id": repo_id, "branch": branch, "path": selected["path"], "sha": selected["sha"],
                "revision": revision, "content": after, "checks": checks, "undo": undo}
        return {"review_id": self.save_review("gitignore-edit", plan), "checks": checks,
                "diff": gitignore_rules.diff(previous, after), "undo": undo}

    def apply_gitignore(self, review_id):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT kind,created,data FROM dashboard_review WHERE id=?", (review_id,)).fetchone()
            if not row or time.time() - row["created"] >= 3600:
                raise repo.Problem("忽略规则预览已过期，请重新预览。")
            if row["kind"] == "gitignore-completed":
                return decode(row["data"])
            if row["kind"] != "gitignore-edit":
                raise repo.Problem("请先预览 .gitignore 变更。")
            plan = decode(row["data"])
            self.assert_repository_idle(db, plan["repo_id"])
            selected = self.gitignore_branch(plan["repo_id"], plan["branch"], db)
            path = selected["path"]
            if path != plan["path"] or selected["sha"] != plan["sha"] or repo.active_branch(path) != plan["branch"]:
                raise repo.Problem("工作树或分支已变化，请重新预览。")
            repo.assert_normal(path)
            current = gitignore_rules.read(path)
            if current["revision"] != plan["revision"]:
                raise repo.Problem(".gitignore 已变化，请重新打开忽略规则。")
            checks = [{key: value for key, value in item.items() if key != "result"} for item in plan["checks"]]
            if checks and checks != gitignore_rules.check(path, [item["path"] for item in checks]):
                raise repo.Problem("所选文件的跟踪或忽略状态已变化，请重新预览。")
            revision = gitignore_rules.write(path, plan["content"], expected=current["revision"])
            kind = self.gitignore_history_kind(plan["repo_id"], selected)
            db.execute("DELETE FROM dashboard_review WHERE kind=?", (kind,))
            if not plan["undo"]:
                undo = {"previous": current["content"], "revision": revision}
                db.execute("INSERT INTO dashboard_review VALUES (?,?,?,?)", (ident(), kind, time.time(), encode(undo)))
            result = {"content": plan["content"], "revision": revision, "can_undo": not plan["undo"]}
            db.execute("UPDATE dashboard_review SET kind='gitignore-completed',data=? WHERE id=?",
                       (encode(result), review_id))
            return result

    def prepare_agent_ignore(self, entry, branch, plan, review_id, paths, disclosure, custom_prompt):
        audit = self.read_review(review_id, "agent")
        reviewed_disclosure = audit.get("disclosure", agent_review.DEFAULT_DISCLOSURE)
        if disclosure and disclosure != reviewed_disclosure:
            raise repo.Problem("披露档位已变化，请重新复核 Agent 文件。")
        if custom_prompt.strip() != audit.get("custom_prompt", ""):
            raise repo.Problem("自定义审核提示词已变化，请重新复核 Agent 文件。")
        actions = plan["actions"]
        remote = self.audit_remote(entry, branch, actions)
        before = remote["before"] if remote else None
        if (audit["repo_id"] != entry["id"] or audit["branch"] != branch or audit["actions"] != sorted(actions)
                or audit["remote"] != remote
                or audit["token"] != agent_review.snapshot(entry["path"], branch, actions, before)):
            raise repo.Problem("工作区或远程有变化，请重新进行 Agent 文件审核。")
        records = {row["path"]: row for row in audit["records"]}
        if not all(isinstance(path, str) and path in records and not records[path].get("rule_file") for path in paths):
            raise repo.Problem("忽略路径没有出现在已审核清单中。")
        excluded = set(paths) | {path for path, row in records.items() if not row.get("rule_file") and
                                 (row["protected"] or row["already_ignored"])}
        blocked = sorted(path for path in excluded if {"outgoing", "release"}.intersection(records[path]["states"]))
        if blocked:
            raise repo.Problem("选中的文件已在待推送历史或发布版本内，无法用 .gitignore 移除："
                               + "、".join(blocked[:6]) + "。请先处理相关提交，或在审核中取消忽略可公开的文件。")
        existing = audit["gitignore"]
        rules = sorted({agent_review.rule(path) for path in excluded if not records[path]["already_ignored"] and
                        not records[path]["protected"] and path != ".gitignore"} - set(existing.splitlines())) if branch["path"] else []
        content = agent_review.append_rules(existing, rules)
        if content != existing and "build" in actions:
            raise repo.Problem("请先执行 .gitignore 变更，再预览构建，以便重新冻结打包快照。")
        plan["agent_ignore"] = {"paths": sorted(excluded), "model": audit["model"], "effort": audit["effort"],
                                "disclosure": reviewed_disclosure, "custom_prompt": audit.get("custom_prompt", ""),
                                "token": audit["token"], "remote": remote, "rules": rules,
                                "content": content if content != existing else None}
        return excluded

    def commit_prompt_context(self, repo_id, branch, path=""):
        entry = self.repository(repo_id)
        selected = repo.select_branch(entry, branch)
        if not selected["path"]:
            raise repo.Problem("请先检出要读取规范的分支。")
        root = Path(selected["path"])
        if path:
            return {"path": path, "text": commit_prompt.read(root, path)}
        return {"files": commit_prompt.candidates(root)}

    def describe_commit_selection(self, repo_id, branch, files, ignore_review=""):
        entry = self.repository(repo_id)
        item = repo.select_branch(entry, branch)
        if ignore_review:
            audit = self.read_review(ignore_review, "agent")
            if audit["repo_id"] != repo_id or audit["branch"] != item or "commit" not in audit["actions"]:
                raise repo.Problem("提交文案与 Agent 文件审核不匹配。")
        snapshot = self.commit_snapshot(item, files)
        sample = snapshot["files"][:80]
        raw = repo.git(item["path"], "diff", "--numstat", "-z", "--no-ext-diff", "--no-textconv", "--no-renames",
                       item["sha"], "--", *(row[0] for row in sample)) if item["sha"] else ""
        counts = {}
        for line in filter(None, raw.split("\0")):
            added, removed, path = line.split("\t", 2)
            if added.isdecimal() and removed.isdecimal():
                counts[path] = {"added": int(added), "removed": int(removed)}
        return {"context": repo.fingerprint([item["sha"], snapshot["digest"]]), "total": len(files),
                "changes": [{"path": name[:180], "status": status, **counts.get(name, {})} for name, status, _ in sample]}

    def prepare(self, repo_id, branch, actions, files=None, message="", channel="stable", version="", build_number=0,
                distribution=False, notes="", description=None, coauthors=None, commit_context="", release_mode="publish",
                ignore_review="", ignored_paths=None, skip_commit_tests=False, agent_disclosure="",
                agent_disclosure_prompt=""):
        if not isinstance(actions, list) or not actions or any(a not in ACTIONS for a in actions) or len(actions) != len(set(actions)):
            raise repo.Problem("请选择至少一项操作。")
        if skip_commit_tests and "commit" not in actions:
            raise repo.Problem("跳过提交测试须同时选择 Commit。")
        if channel not in ("stable", "beta") or release_mode not in ("draft", "publish") or not isinstance(notes, str) or len(notes) > 12000:
            raise repo.Problem("发布类型或发布说明无效。")
        actions = [a for a in ACTIONS if a in actions]
        entry = self.repository(repo_id)
        root = repo.resolve_repo(entry)
        item = repo.select_branch(entry, branch)
        if not item["sha"] and ("commit" not in actions or set(actions) - {"commit", "push"}):
            raise repo.Problem("请先完成初始提交。若已配置空远程分支，可以同时勾选 Commit 和 Push。")
        plan = {"repository": entry["label"], "repo_id": repo_id, "branch": item, "actions": actions,
                "channel": channel, "version": version, "notes": notes}
        if agent_disclosure and not ignore_review:
            raise repo.Problem("请先按所选档位复核 Agent 文件。")
        excluded = self.prepare_agent_ignore(entry, item, plan, ignore_review, ignored_paths or [],
                                             agent_disclosure, agent_disclosure_prompt) if ignore_review else set()
        whisky = entry["profile"] == "whiskymac"
        releasing = "release" in actions
        if "build" in actions or (releasing and whisky):
            if not whisky or branch != ("Beta" if channel == "beta" else "main"):
                raise repo.Problem("此构建或发布流程须从 WhiskyMac 对应的 main / Beta 工作树执行。")
            delivery.validate_version(version, channel)
        elif releasing:
            parsed = repo.VERSION.fullmatch(version) if isinstance(version, str) and len(version) <= 48 else None
            if not parsed or bool(parsed[4]) != (channel == "beta"):
                raise repo.Problem("请输入与发布类型相符的版本号，例如 1.0.0 或 1.0.0-beta.1。")
            version = version.removeprefix("v")
            plan["version"] = version
        if "commit" in actions:
            if not isinstance(files, list) or any(not isinstance(path, str) or path in excluded for path in files):
                raise repo.Problem("提交文件包含已选忽略的路径，请重新预览。")
            ignore = plan.get("agent_ignore")
            add_rule_file = bool(ignore and ignore["content"] is not None and
                                 (".gitignore" in files or not any(change["path"] == ".gitignore" for change in repo.read_changes(item["path"]))))
            snapshot = self.commit_snapshot(item, files) if files or not add_rule_file else None
            if commit_context and commit_context != repo.fingerprint([item["sha"], snapshot["digest"]]):
                raise repo.Problem("生成文案期间选定改动或暂存区已变化，请重新预览。")
            plan["commit"] = {"snapshot": snapshot, "message": commit_metadata.format_message(message, description, coauthors)}
            if skip_commit_tests:
                plan["commit"]["skip_tests"] = True
            if ignore:
                ignore["commit_rules"] = add_rule_file
        if "notes" in actions:
            plan["notes_source"] = self.preview_notes(repo_id, branch, version)["source"]
        if "build" in actions:
            if not item["path"]:
                raise repo.Problem("此分支缺少已检出的工作树。")
            if type(build_number) is not int or build_number <= delivery.versions(entry)["latest_build"] or build_number > 2_147_483_647:
                raise repo.Problem("Build 号必须高于现有打包记录。")
            if (delivery.whisky_dist(entry) / version).exists():
                raise repo.Problem("该版本的交付目录已存在。")
            public = bool(distribution or "release" in actions)
            changes = repo.read_changes(item["path"])
            if public and changes and ("commit" not in actions or set(files or ()) != {r["path"] for r in changes}):
                raise repo.Problem("公开分发包需要干净且完整的提交。请确认并提交全部要发布的改动，或先选用本地验收包。")
            snapshot = delivery.working_files(item["path"])
            private = next((name for name in snapshot if is_private(name)), None)
            if private:
                raise repo.Problem(f"构建快照包含私有路径：{private}")
            plan["build"] = {"version": version, "number": build_number, "distribution": public,
                             "snapshot": repo.fingerprint(snapshot), "changes": changes,
                             "directory": str(delivery.whisky_dist(entry) / version), "signing": "ad-hoc",
                             "assets": delivery.asset_names(version) if public else
                             [delivery.asset_names(version)[0], "SHA256SUMS.txt"]}
        if any(a in actions for a in ("push", "release")):
            target = repo.remote_target(entry, item)
            slug = repo.github_slug(target["url"])
            tag = "v" + version
            tag_ref = "refs/tags/" + tag
            refs = repo.remote_refs(root, target["url"], target["ref"],
                                    *((tag_ref, tag_ref + "^{}") if "release" in actions else ()))
            remote_sha = refs.get(target["ref"])
            if plan.get("agent_ignore") and plan["agent_ignore"]["remote"] != dict(target, before=remote_sha):
                raise repo.Problem("远程在审核后有变化，请重新预览。")
            if "push" in actions:
                if remote_sha and (not item["sha"] or not repo.ancestor(root, remote_sha, item["sha"])):
                    raise repo.Problem("远程有本地未包含的提交，无法快进。")
                trees = (refs.get("HEAD"), item["sha"])
                ci = repo.workflow_checks(root, trees, "branch", target["ref"].removeprefix("refs/heads/"), entry["profile"] == "whiskymac") if slug else []
                revision = f"{remote_sha}..{item['sha']}" if remote_sha else item["sha"]
                pending = repo.git(root, "log", "--max-count=30", "--oneline", revision).splitlines() if revision else []
                count = int(repo.git(root, "rev-list", "--count", revision).strip()) if revision else 0
                plan["push"] = dict(target, before=remote_sha, ci=ci, commits=pending, commit_count=count)
            if "release" in actions:
                if not slug:
                    raise repo.Problem("该项目未配置 GitHub 发布目标。")
                if "commit" in actions and "push" not in actions:
                    raise repo.Problem("新的发布提交需要先明确授权 Push。")
                if "push" not in actions and remote_sha != item["sha"]:
                    raise repo.Problem("远程分支还未指向此提交。可先推送，或明确勾选 Push 一起审核。")
                tag_sha = refs.get(tag_ref + "^{}", refs.get(tag_ref))
                if tag_sha and (tag_sha != item["sha"] or "commit" in actions):
                    raise repo.Problem("远程标签已指向其他提交。")
                prerelease = channel == "beta"
                workflows = repo.workflow_checks(root, (refs.get("HEAD"), item["sha"]), "release", branch,
                                                 release_slug=slug, prerelease=prerelease) if release_mode == "publish" else []
                draft = delivery.draft_snapshot(delivery.find_release(slug, tag))
                require_bundle = whisky and (release_mode == "publish" or "build" in actions)
                prepared_assets = delivery.verified_assets(entry, version, item["sha"]) if require_bundle and "build" not in actions else None
                release = dict(target, slug=slug, sha=item["sha"], tag=tag, tag_sha=tag_sha, branch=item["name"],
                               prerelease=prerelease, bundle=prepared_assets, require_bundle=require_bundle,
                               default_sha=refs.get("HEAD"), before=remote_sha, mode=release_mode, draft=draft, workflows=workflows)
                delivery.check_draft_target(draft, release)
                plan["release"] = release
                if draft and not notes.strip():
                    plan["notes"] = draft["body"] or ""
        return self.record_plan(plan)

    def record_plan(self, plan):
        job_id = ident()
        checksum = repo.fingerprint(plan)
        steps = [{"action": action, "status": "pending"} for action in plan["actions"]]
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self.repository(plan["repo_id"], db)
            db.execute("INSERT INTO job(id,repo_id,plan,status,created,digest,steps) VALUES(?,?,?,'prepared',?,?,?)",
                       (job_id, plan["repo_id"], encode(plan), time.time(), checksum, encode(steps)))
            db.execute("DELETE FROM job WHERE status='prepared' AND created < ?", (time.time() - 86400,))
        return {"job_id": job_id, "digest": checksum, "plan": plan}

    def integration_sources(self, repo_id, remote=""):
        return integration.sources(self.repository(repo_id), remote)

    def analyze_integration(self, repo_id, target, source, expected_sha, remote="", requirements=""):
        entry = self.repository(repo_id)
        selected = repo.select_branch(entry, target)
        if not selected["sha"]:
            raise repo.Problem("请先完成初始提交，再整合其他分支。")
        return integration.start(self.dir, ident(), entry, selected, source, remote, expected_sha, requirements)

    def integration_file(self, draft_id, path):
        if is_private(path):
            raise repo.Problem("此受保护文件不可读取给 AI 或在页面编辑。需要在仓库中处理。")
        return integration.read_file(self.dir, draft_id, path)

    def preview_integration(self, draft_id, changes, destination, requirements=""):
        _, draft = integration.read_draft(self.dir, draft_id)
        if any(is_private(name) for name in changes) or any(is_private(name) for name in draft["conflicts"]):
            raise repo.Problem("冲突涉及受保护文件，需要在仓库中处理。")
        entry = self.repository(draft["repo_id"])
        branch, spec = integration.preview(self.dir, draft_id, entry, changes, destination, requirements)
        return self.record_plan({"repository": entry["label"], "repo_id": entry["id"], "branch": branch,
                                 "actions": ["integrate"], "integration": spec})

    def review_waiting_job(self, job_id):
        row = self.row(job_id)
        if row["status"] != "approved" or approval_expired(row):
            raise repo.Problem("计划已开始或确认已过期。请刷新执行记录。")
        return {"job_id": row["id"], "digest": row["digest"], "plan": decode(row["plan"]), "resuming": True}

    def confirm(self, job_id, digest, confirm_push=False, confirm_release=False, resume=False):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM job WHERE id=?", (job_id,)).fetchone()
            expected = "approved" if resume else "prepared"
            if (not row or digest != row["digest"] or row["status"] != expected
                    or (approval_expired(row) if resume else time.time() - row["created"] > 3600)):
                raise repo.Problem("计划已处理、过期或被修改。请重新预览。")
            plan = decode(row["plan"])
            if ("push" in plan["actions"] and confirm_push is not True) or ("release" in plan["actions"] and confirm_release is not True):
                raise repo.Problem("请分别确认推送与发布。")
            ticket = secrets.token_urlsafe(32)
            db.execute("UPDATE job SET status='approved',approved=?,ticket_hash=? WHERE id=?",
                       (time.time(), tokenhash(ticket), job_id))
        return {"job_id": job_id, "ticket": ticket}

    def start(self, job_id, ticket):
        if not isinstance(ticket, str) or len(ticket) > 100:
            raise repo.Problem("执行凭据无效。")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM job WHERE id=?", (job_id,)).fetchone()
            if not row or not row["ticket_hash"] or not hmac.compare_digest(row["ticket_hash"], tokenhash(ticket)):
                raise repo.Problem("执行需要 GUI 审核后签发的凭据。")
            if row["status"] != "approved":
                return self.describe_job(row, events=False)
            if approval_expired(row):
                raise repo.Problem("确认已过期，请重新预览。")
            running = db.execute("SELECT id FROM job WHERE repo_id=? AND status IN ('queued','running')",
                                 (row["repo_id"],)).fetchone()
            if running:
                raise repo.Problem("此仓库还有正在进行的任务。")
            db.execute("UPDATE job SET status='queued' WHERE id=?", (job_id,))
        try:
            worker = subprocess.Popen(
                [sys.executable, "-B", str(ROOT / "server.py"), "--state", str(self.dir), "--worker", job_id],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
            )
            with self.connect() as db:
                db.execute("UPDATE job SET pid=? WHERE id=?", (worker.pid, job_id))
            threading.Thread(target=worker.wait, daemon=True).start()
        except OSError as exc:
            self.finish(job_id, "failed", repo.safe_error(exc))
        return self.get_job(job_id)

    def execute(self, job_id):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM job WHERE id=? AND status='queued'", (job_id,)).fetchone()
            if not row:
                return
            db.execute("UPDATE job SET status='running',started=?,pid=? WHERE id=?", (time.time(), os.getpid(), job_id))
        plan = decode(row["plan"])
        steps = decode(row["steps"])
        active = None

        def note(text):
            self.event(job_id, text)

        try:
            entry = self.repository(row["repo_id"])
            root = repo.resolve_repo(entry)
            branch = repo.select_branch(entry, plan["branch"]["name"])
            if branch != plan["branch"] or repo.fingerprint(plan) != row["digest"]:
                raise repo.Problem("分支引用、工作树或计划已变化，请重新预览。")
            sha = branch["sha"]
            ignore = plan.get("agent_ignore")
            if "commit" in plan:
                approved = plan["commit"]["snapshot"]
                if approved and self.commit_snapshot(branch, [f[0] for f in approved["files"]])["digest"] != approved["digest"]:
                    raise repo.Problem("所选文件或暂存区已变化，请重新预览。")
            if ignore:
                remote = self.audit_remote(entry, branch, plan["actions"])
                if (remote != ignore["remote"] or
                        agent_review.snapshot(root, branch, plan["actions"], remote["before"] if remote else None) != ignore["token"]):
                    raise repo.Problem("Agent 文件审核后有变化，请重新检查。")
            if "build" in plan and delivery.snapshot_digest(branch["path"]) != plan["build"]["snapshot"]:
                raise repo.Problem("构建快照已变化，请重新预览。")
            if "push" in plan or "release" in plan:
                remote = plan.get("push") or plan["release"]
                if any(repo.remote_target(entry, branch)[k] != remote[k] for k in ("url", "name", "ref")):
                    raise repo.Problem("远程配置已经变化。")
                refs = repo.remote_refs(root, remote["url"], remote["ref"])
                if refs.get(remote["ref"]) != remote["before"]:
                    raise repo.Problem("远程分支已变化，请重新预览。")
            if ignore and ignore["content"] is not None:
                agent_review.write_gitignore(branch["path"], ignore["content"])
                note("已写入确认过的 .gitignore 规则")
            for step in steps:
                active = step
                action = step["action"]
                step.update(status="running", started=time.time())
                self.steps(job_id, steps)
                note(f"开始 {action}")
                if action == "commit":
                    if plan["commit"].get("skip_tests"):
                        note("本机直接提交，跳过额外的本地测试。")
                    snapshot = plan["commit"]["snapshot"]
                    if ignore and ignore["commit_rules"]:
                        prior = {name: (status, contents) for name, status, contents in snapshot["files"]} if snapshot else {}
                        snapshot = self.commit_snapshot(branch, sorted(prior.keys() | {".gitignore"}))
                        if any(list(prior[name][1]) != list(contents) or prior[name][0] != status
                               for name, status, contents in snapshot["files"] if name != ".gitignore"):
                            raise repo.Problem("写入 .gitignore 后，其他提交文件发生了变化，请重新预览。")
                    sha = repo.write_commit(branch, snapshot, plan["commit"]["message"])
                    step["result"] = {"sha": sha}
                elif action == "notes":
                    step["result"] = {"text": plan["notes"], "source": plan["notes_source"]}
                elif action == "integrate":
                    step["result"] = integration.apply(self.dir, entry, branch, plan["integration"])
                elif action == "build":
                    logfile = self.dir / (job_id + ".log")
                    step["result"] = delivery.build_whisky(entry, branch, plan, sha, logfile, note)
                elif action == "push":
                    p = plan["push"]
                    refs = repo.remote_refs(root, p["url"], p["ref"])
                    before = refs.get(p["ref"])
                    if before != p["before"] or (before and not repo.ancestor(root, before, sha)):
                        raise repo.Problem("推送目标已变化或无法快进。")
                    if repo.github_slug(p["url"]):
                        ci = repo.workflow_checks(root, (refs.get("HEAD"), sha), "branch",
                                                  p["ref"].removeprefix("refs/heads/"), entry["profile"] == "whiskymac")
                        if ci != p["ci"]:
                            raise repo.Problem("GitHub 自动检查已变化。")
                    if before != sha:
                        repo.git(root, "-c", "push.followTags=false", "push", "--porcelain", "--no-follow-tags",
                                 "--recurse-submodules=no", "--", p["url"], f"{sha}:{p['ref']}", timeout=120)
                    current = repo.remote_refs(root, p["url"], p["ref"]).get(p["ref"])
                    if current != sha:
                        raise repo.Problem("远程返回的提交不同，请核对推送结果。")
                    step["result"] = {"sha": sha, "remote": p["name"], "branch": p["ref"]}
                elif action == "release":
                    p = plan["release"]
                    tag_ref = "refs/tags/" + p["tag"]
                    refs = repo.remote_refs(root, p["url"], p["ref"], tag_ref, tag_ref + "^{}")
                    if refs.get(p["ref"]) != sha or refs.get(tag_ref + "^{}", refs.get(tag_ref)) != p["tag_sha"]:
                        raise repo.Problem("发布的远程分支或标签已变化。")
                    if p.get("mode", "publish") == "publish":
                        workflows = repo.workflow_checks(root, (refs.get("HEAD"), sha), "release", branch["name"],
                                                         release_slug=p["slug"], prerelease=p["prerelease"])
                        if workflows != p.get("workflows", []):
                            raise repo.Problem("发布触发的 GitHub 工作流有变化，请重新预览。")
                    bundle = delivery.verified_assets(entry, plan["version"], sha) if p.get("require_bundle", True) else {"assets": []}
                    if p["bundle"] is not None and bundle != p["bundle"]:
                        raise repo.Problem("已审核的发布附件发生变化。")
                    p = dict(p, sha=sha, root=str(root), branch_ref=p["ref"])
                    step["result"] = delivery.publish_release(p, plan["notes"], bundle["assets"], note)
                step.update(status="completed", ended=time.time())
                self.steps(job_id, steps)
                note(f"{action} 已完成")
                active = None
            self.finish(job_id, "completed")
        except Exception as exc:
            error = repo.safe_error(exc)
            if active:
                active.update(status="failed", error=error, ended=time.time())
            for step in steps:
                if step["status"] == "pending":
                    step["status"] = "skipped"
            self.steps(job_id, steps)
            note(error)
            self.finish(job_id, "failed", error)


def schema(kind, **extra):
    return {"type": kind, **extra}


STRING = schema("string")
BOOLEAN = schema("boolean")
INTEGER = schema("integer")
OBJECT = schema("object")
STRINGS = schema("array", items=STRING)


def tool(name, description, props, required=(), read=False):
    return {"name": name, "description": description,
            "inputSchema": {"type": "object", "properties": props, "required": list(required), "additionalProperties": False},
            "annotations": {"readOnlyHint": read, "idempotentHint": read or name in ("start_job", "remove_repository"),
                            "openWorldHint": name not in ("list_repositories", "list_jobs", "get_job", "pick_project_paths",
                                                         "rename_repository", "preview_repository_removal", "remove_repository",
                                                         "open_magpie", "read_gitignore", "check_gitignore",
                                                         "preview_gitignore", "apply_gitignore")}}


TOOLS = [
    tool("list_repositories", "List registered local Git repositories.", {}, read=True),
    tool("register_repository", "Register an owner-selected local Git worktree path.", {"path": STRING, "label": STRING}, ("path",)),
    tool("rename_repository", "Update the display label of a registered repository without changing its path or Git configuration.",
         {"repo_id": STRING, "label": STRING}, ("repo_id", "label")),
    tool("preview_repository_removal", "Prepare a review to unregister a repository or move its standalone .git directory into the local recovery folder.",
         {"repo_id": STRING, "mode": STRING}, ("repo_id", "mode")),
    tool("remove_repository", "Apply a reviewed repository removal. Removing Git requires the exact reviewed display label and retains a local backup.",
         {"review_id": STRING, "confirmation": STRING}, ("review_id",)),
    tool("pick_project_paths", "Choose local project directories on macOS. Only pass dropped_names on a Finder file drop. No import or initialization.",
         {"initializing": BOOLEAN, "dropped_names": STRINGS}),
    tool("preview_project_import", "Preview independent Git repositories under explicitly selected local directories.",
         {"paths": STRINGS, "mode": STRING}, ("paths",)),
    tool("preview_repository_init", "Validate a local directory and initial branch without creating the repository.",
         {"path": STRING, "branch": STRING}, ("path",)),
    tool("initialize_repository", "Initialize and register the exact repository selected in a reviewed local initialization plan.",
         {"review_id": STRING}, ("review_id",)),
    tool("preview_remote_add", "Review a new HTTPS or SSH remote before changing local Git configuration.",
         {"repo_id": STRING, "url": STRING, "name": STRING}, ("repo_id", "url")),
    tool("add_remote", "Add the new remote to local Git configuration using its reviewed plan.",
         {"review_id": STRING}, ("review_id",)),
    tool("list_github_remote_owners", "Read the GitHub CLI account and its visible organizations.", {}, read=True),
    tool("preview_github_remote", "Review an empty GitHub repository and its local remote configuration.",
         {"repo_id": STRING, "owner": STRING, "repository_name": STRING, "visibility": STRING, "protocol": STRING,
          "name": STRING}, ("repo_id", "owner", "repository_name")),
    tool("create_github_remote", "Create the reviewed empty GitHub repository and link it as a local remote.",
         {"review_id": STRING}, ("review_id",)),
    tool("import_projects", "Register only the repositories explicitly selected from an import preview.",
         {"review_id": STRING, "paths": STRINGS, "label": STRING}, ("review_id", "paths")),
    tool("review_agent_files", "Ask the selected model which reviewed relative paths should be added to .gitignore. The dashboard validates and writes the rules separately.",
         {"repo_id": STRING, "branch": STRING, "actions": STRINGS, "routing": OBJECT, "disclosure": STRING,
          "prompt": STRING}, ("repo_id", "branch", "actions")),
    tool("list_dashboard_models", "List Magpie models and supported reasoning efforts for the dashboard.", {}, read=True),
    tool("open_magpie", "Open the installed local Magpie app on the user's click.", {}),
    tool("reveal_repository", "Reveal a registered repository directory in Finder on macOS.", {"repo_id": STRING}, ("repo_id",)),
    tool("run_dashboard_model", "Ask the selected Magpie model for structured Git advice or text, without executing model output.",
         {"task": STRING, "model": STRING, "effort": STRING, "prompt": STRING}, ("task", "model", "effort", "prompt")),
    tool("git_diagnostic_context", "Read a bounded diagnostic snapshot of the selected Git worktree.",
         {"repo_id": STRING, "branch": STRING}, ("repo_id", "branch"), True),
    tool("read_gitignore", "Read the root .gitignore and its revision in a registered worktree.",
         {"repo_id": STRING, "branch": STRING}, ("repo_id", "branch"), True),
    tool("check_gitignore", "Check literal relative paths for effective Git ignore rules and index tracking.",
         {"repo_id": STRING, "branch": STRING, "paths": STRINGS}, ("repo_id", "branch", "paths"), True),
    tool("preview_gitignore", "Review edits, exact path additions, or undo for the root .gitignore without changing the worktree.",
         {"repo_id": STRING, "branch": STRING, "revision": STRING, "content": STRING, "paths": STRINGS,
          "undo": BOOLEAN}, ("repo_id", "branch", "revision")),
    tool("apply_gitignore", "Apply a reviewed .gitignore update without changing the Git index or any other file.",
         {"review_id": STRING}, ("review_id",)),
    tool("inspect_repository", "Read local Git state. The remote check can run in the background without fetching.",
         {"repo_id": STRING, "branch": STRING, "remote": BOOLEAN, "background_sync": BOOLEAN}, ("repo_id",), True),
    tool("repository_sync", "Read a background remote check started by inspect_repository without waiting for the network.",
         {"sync_id": STRING}, ("sync_id",), True),
    tool("preview_notes", "Read a release note draft from the version changelog or selected branch history.", {"repo_id": STRING, "branch": STRING, "version": STRING}, ("repo_id", "branch"), True),
    tool("describe_commit_selection", "Read selected file names, status and line counts for a commit draft. No source text.",
         {"repo_id": STRING, "branch": STRING, "files": STRINGS, "ignore_review": STRING}, ("repo_id", "branch", "files"), True),
    tool("commit_prompt_context", "Find commit guidance files or read an explicitly associated file from the selected worktree.",
         {"repo_id": STRING, "branch": STRING, "path": STRING}, ("repo_id", "branch"), True),
    tool("resolve_coauthor", "Resolve an explicit GitHub user profile link into a co-author identity.", {"value": STRING}, ("value",), True),
    tool("integration_sources", "List local branches and configured remotes, or live branches for one remote.",
         {"repo_id": STRING, "remote": STRING}, ("repo_id",), True),
    tool("analyze_integration", "Fetch the chosen source into an isolated repository and analyze it against the selected local target.",
         {"repo_id": STRING, "target": STRING, "source": STRING, "expected_sha": STRING, "remote": STRING, "requirements": STRING},
         ("repo_id", "target", "source", "expected_sha")),
    tool("integration_file", "Read base, target, source and candidate versions of one non-protected integration file.",
         {"draft_id": STRING, "path": STRING}, ("draft_id", "path"), True),
    tool("preview_integration", "Freeze and preview an integration with explicit file resolutions and a local destination.",
         {"draft_id": STRING, "changes": OBJECT, "destination": STRING, "requirements": STRING},
         ("draft_id", "changes", "destination")),
    tool("prepare_plan", "Freeze an operation plan. Performs read-only Git checks and records a proposal.", {
        "repo_id": STRING, "branch": STRING, "actions": STRINGS, "files": STRINGS, "message": STRING,
        "channel": STRING, "version": STRING, "build_number": INTEGER, "distribution": BOOLEAN, "notes": STRING,
        "description": STRING, "coauthors": STRINGS, "commit_context": STRING, "release_mode": STRING,
        "ignore_review": STRING, "ignored_paths": STRINGS, "skip_commit_tests": BOOLEAN, "agent_disclosure": STRING,
        "agent_disclosure_prompt": STRING,
    }, ("repo_id", "branch", "actions")),
    tool("confirm_plan", "Authorize a reviewed GUI plan and return a short-lived launch ticket.",
         {"job_id": STRING, "digest": STRING, "confirm_push": BOOLEAN, "confirm_release": BOOLEAN, "resume": BOOLEAN}, ("job_id", "digest")),
    tool("review_waiting_job", "Reopen a waiting plan in the GUI for fresh confirmation. Does not issue a launch ticket.",
         {"job_id": STRING}, ("job_id",), True),
    tool("start_job", "Start only the exact previously GUI-approved plan using its one-use ticket. Repeated calls return its existing task.",
         {"job_id": STRING, "ticket": STRING}, ("job_id", "ticket")),
    tool("get_job", "Read progress, results and errors for a dashboard job.", {"job_id": STRING}, ("job_id",), True),
    tool("list_jobs", "List recent confirmed dashboard jobs for one repository.", {"repo_id": STRING}, ("repo_id",), True),
]


def reveal_repository(store, repo_id):
    if sys.platform != "darwin":
        raise repo.Problem("在 macOS 上才能在 Finder 中显示仓库。")
    entry = store.repository(repo_id)
    root = repo.resolve_repo(entry)
    repo.run(["/usr/bin/open", "-R", str(root)], timeout=10)
    return {"path": str(root), "opened": True}


def serve(store, agent_only):
    handlers = {
        "list_repositories": store.list_repositories, "register_repository": store.register,
        "rename_repository": store.rename_repository, "preview_repository_removal": store.preview_repository_removal,
        "remove_repository": store.remove_repository,
        "pick_project_paths": project_import.pick_project_paths,
        "preview_project_import": store.preview_project_import, "import_projects": store.import_projects,
        "preview_repository_init": store.preview_repository_init, "initialize_repository": store.initialize_repository,
        "preview_remote_add": store.preview_remote_add, "add_remote": store.add_remote,
        "list_github_remote_owners": github_remote.owners, "preview_github_remote": store.preview_github_remote,
        "create_github_remote": store.create_github_remote,
        "review_agent_files": store.review_agent_files,
        "list_dashboard_models": model_gateway.settings_catalogue, "run_dashboard_model": model_gateway.generate_for_task,
        "open_magpie": model_gateway.open_magpie,
        "reveal_repository": lambda repo_id: reveal_repository(store, repo_id),
        "git_diagnostic_context": store.git_diagnostic_context,
        "read_gitignore": store.read_gitignore, "check_gitignore": store.check_gitignore,
        "preview_gitignore": store.preview_gitignore, "apply_gitignore": store.apply_gitignore,
        "inspect_repository": store.inspect, "repository_sync": store.repository_sync, "preview_notes": store.preview_notes,
        "describe_commit_selection": store.describe_commit_selection, "resolve_coauthor": commit_metadata.coauthor,
        "commit_prompt_context": store.commit_prompt_context,
        "integration_sources": store.integration_sources, "analyze_integration": store.analyze_integration,
        "integration_file": store.integration_file, "preview_integration": store.preview_integration,
        "prepare_plan": store.prepare, "confirm_plan": store.confirm, "review_waiting_job": store.review_waiting_job,
        "start_job": store.start,
        "get_job": store.get_job, "list_jobs": store.list_jobs,
    }
    specs = [t for t in TOOLS if not agent_only or t["name"] in ("start_job", "get_job")]
    allowed = {t["name"]: t["inputSchema"] for t in specs}
    output_lock = threading.Lock()

    def emit(response):
        with output_lock:
            print(encode(response), flush=True)

    def handle(line):
        request_id = None
        try:
            request = json.loads(line)
            request_id = request.get("id")
            if "id" not in request:
                return
            method, params = request.get("method"), request.get("params") or {}
            response = {"jsonrpc": "2.0", "id": request_id}
            if method == "initialize":
                version = params.get("protocolVersion")
                response["result"] = {"protocolVersion": version if version in PROTOCOLS else "2025-03-26",
                                      "capabilities": {"tools": {}}, "serverInfo": {"name": "git-dashboard", "version": "1.0.0"}}
            elif method == "ping":
                response["result"] = {}
            elif method == "tools/list":
                response["result"] = {"tools": specs}
            elif method == "tools/call":
                name, arguments = params.get("name"), params.get("arguments") or {}
                try:
                    contract = allowed.get(name)
                    if not contract or not isinstance(arguments, dict) or set(arguments) - contract["properties"].keys() or set(contract["required"]) - arguments.keys():
                        raise repo.Problem("工具名或输入参数无效。")
                    formats = {"string": str, "array": list, "boolean": bool, "integer": int, "object": dict}
                    if any(type(v) is not formats[contract["properties"][k]["type"]] for k, v in arguments.items()):
                        raise repo.Problem("工具参数类型有误。")
                    result = handlers[name](**arguments)
                    response["result"] = {"content": [{"type": "text", "text": encode(result)}], "structuredContent": result}
                except Exception as exc:
                    detail = repo.safe_error(exc)
                    response["result"] = {"isError": True, "content": [{"type": "text", "text": detail}]}
                    if isinstance(exc, model_gateway.MagpieRequestError):
                        response["result"]["structuredContent"] = {"code": "magpie_request_failed", "message": detail}
            else:
                response["error"] = {"code": -32601, "message": "Method not found"}
        except (ValueError, AttributeError, TypeError):
            response = {"jsonrpc": "2.0", "id": request_id, "error": {"code": -32600, "message": "Invalid request"}}
        emit(response)

    # A tool call may wait on a model, Finder, GitHub or a remote Git server.
    # Keep the stdio reader alive so a ping or a lightweight read can still be
    # answered while that call is in progress.
    pending = []
    with ThreadPoolExecutor(max_workers=MCP_CALL_WORKERS, thread_name_prefix="mcp-call") as calls:
        for line in sys.stdin:
            try:
                request = json.loads(line)
                method = request.get("method") if isinstance(request, dict) else None
            except (ValueError, AttributeError, TypeError):
                handle(line)
                continue
            if method == "tools/call":
                pending.append(calls.submit(handle, line))
            else:
                handle(line)
        for future in pending:
            future.result()


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("--state", type=Path, default=ROOT / ".state")
    parser.add_argument("--worker")
    parser.add_argument("--agent", action="store_true")
    args = parser.parse_args()
    store = Store(args.state)
    if args.worker:
        store.execute(args.worker)
    else:
        serve(store, args.agent)


if __name__ == "__main__":
    main()
