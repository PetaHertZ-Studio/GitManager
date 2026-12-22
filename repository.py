"""Read Git state and execute exact-path commits and fast-forward branch pushes."""
from __future__ import annotations

import fnmatch
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess

GIT = "/usr/bin/git"
VERSION = re.compile(r"(?:v)?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z]+(?:[.-][0-9A-Za-z]+)*))?")
SHA = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
SAFE_CI = {
    "9bbefab8cf66768a0141f0665d52811ccac7cf1ebe78d6bdc27a176cd5bf0bd3",
    "617b9c5a613ab8bb482ae181208e65d644afa2d6120f92be6cc527f5556758b4",
    "2f45eb4870bf474af169c9300961b3256db02577aa3285f834b372e6a2071c93",
}
GAPP_RELEASE_WORKFLOW = "648c9c15acc320daff1a4e4696279f1f72de9b3ab62fc86e61b040c98d36f565"
GAPP_RELEASE_SCRIPT = "41e0a355553db0604a487f2563c470d103961974872a2445550ddbdd7a9f1f29"


class Problem(RuntimeError):
    pass


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=True, sort_keys=True).encode()).hexdigest()


def git_env():
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    protocols = "https:ssh"
    if os.environ.get("GIT_DASHBOARD_TEST_LOCAL") == "1":
        protocols += ":file"
    env.update(
        GIT_OPTIONAL_LOCKS="0",
        GIT_TERMINAL_PROMPT="0",
        GCM_INTERACTIVE="never",
        GIT_SSH_COMMAND="/usr/bin/ssh -oBatchMode=yes",
        GIT_ALLOW_PROTOCOL=protocols,
        LC_ALL="en_US.UTF-8",
    )
    return env


def safe_error(value):
    text = str(value)
    text = re.sub(r"https?://[^\s/]+@", "https://[redacted]@", text)
    return re.sub(r"\b(?:gh[pousr]_|github_pat_)[A-Za-z0-9_]+", "[redacted]", text)[:1800]


def run(argv, *, cwd=None, env=None, timeout=30, input_text=None, optional=False):
    try:
        result = subprocess.run(
            argv, cwd=cwd, env=env, input=input_text, capture_output=True,
            text=True, errors="replace", timeout=timeout, check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise Problem("命令超时。请核对当前状态后再试。") from exc
    except OSError as exc:
        raise Problem(safe_error(exc)) from exc
    if result.returncode and not optional:
        detail = result.stderr.strip() or result.stdout.strip() or f"退出码 {result.returncode}"
        if re.search(r"mmap failed|Resource deadlock avoided", detail, re.IGNORECASE):
            raise Problem("Git 无法读取本机文件。仓库或其中的文件可能仍是 iCloud Drive、网盘或外置磁盘上的占位文件。请在 Finder 中将仓库设为‘始终保留在本机’，等待下载完成后再刷新。")
        raise Problem(safe_error(detail))
    return result if optional else result.stdout


def git(path, *args, optional=False, timeout=25, input_text=None):
    return run(
        [GIT, "-C", str(path), "--literal-pathspecs", "-c", "core.fsmonitor=false",
         "-c", "core.hooksPath=/dev/null", *args],
        env=git_env(), timeout=timeout, optional=optional, input_text=input_text,
    )


def worktree(path):
    p = Path(path).expanduser().resolve(strict=True)
    if any(part in (".git", ".codex", ".ssh") for part in p.parts) or p == Path.home():
        raise Problem("请提供项目的 Git 工作树路径。")
    root = Path(git(p, "rev-parse", "--show-toplevel").strip()).resolve()
    common = Path(git(root, "rev-parse", "--path-format=absolute", "--git-common-dir").strip()).resolve()
    return root, common


def resolve_repo(repo):
    root, common = worktree(repo["path"])
    if str(root) != repo["path"] or str(common) != repo["common"]:
        raise Problem("仓库路径或工作树归属已变化，请重新登记。")
    return root


def git_removal_snapshot(entry):
    root = resolve_repo(entry)
    metadata = root / ".git"
    if str(metadata) != entry["common"] or metadata.is_symlink() or not metadata.is_dir():
        raise Problem("此仓库的 Git 元数据存放在独立目录，或与其他工作树共用。可以仅从面板移除。")
    if (git(root, "worktree", "list", "--porcelain", "-z").count("\0worktree ")
            or git(root, "rev-parse", "--show-superproject-working-tree").strip()
            or os.path.lexists(metadata / "modules")):
        raise Problem("此仓库有关联工作树或子模块。可以仅从面板移除。")
    assert_normal(root)
    files = {}
    for name in ("HEAD", "index", "config", "packed-refs"):
        marker = metadata / name
        if marker.exists():
            info = marker.stat()
            files[name] = [info.st_ino, info.st_size, info.st_mtime_ns]
    root_stat, git_stat = root.stat(), metadata.lstat()
    return {
        "root": [root_stat.st_dev, root_stat.st_ino], "metadata": [git_stat.st_dev, git_stat.st_ino],
        "version": fingerprint({"refs": git(root, "for-each-ref", "--format=%(refname) %(objectname)"), "files": files}),
    }


def branches(repo, *, root=None):
    root = root if root is not None else resolve_repo(repo)
    raw = git(root, "for-each-ref", "--format=%(refname:short)%00%(objectname)%00%(upstream:remotename)%00%(upstream:remoteref)", "refs/heads")
    trees = {}
    unborn = {}
    for entry in git(root, "worktree", "list", "--porcelain", "-z").split("\0\0"):
        fields = dict(line.split(" ", 1) for line in entry.split("\0") if " " in line)
        ref, path = fields.get("branch", ""), fields.get("worktree")
        if not ref.startswith("refs/heads/") or not path:
            continue
        try:
            target, common = (root, Path(repo["common"])) if path == str(root) else worktree(path)
        except (Problem, OSError):
            continue
        if str(common) == repo["common"] and (repo["profile"] != "whiskymac" or target in (root, root.parent / "beta")):
            name = ref.removeprefix("refs/heads/")
            trees[name] = str(target)
            oid = fields.get("HEAD", "")
            if SHA.fullmatch(oid) and not oid.strip("0"):
                unborn[name] = str(target)
    result = []
    for line in raw.splitlines():
        name, sha, remote, ref = line.split("\0")
        if SHA.fullmatch(sha) and not sha.strip("0"):
            sha = None
        result.append({"name": name, "sha": sha, "path": trees.get(name), "remote": remote, "ref": ref})
    existing = {branch["name"] for branch in result}
    for name in unborn.keys() - existing:
        result.append({"name": name, "sha": None, "path": unborn[name], "remote": "", "ref": ""})
    result.sort(key=lambda b: (b["name"] != "main", b["name"].lower() != "beta", b["name"].casefold()))
    return result


def active_branch(path):
    return git(path, "branch", "--show-current").strip()


def select_branch(repo, branch_name):
    for item in branches(repo):
        if item["name"] == branch_name:
            return item
    raise Problem("该本地分支已不存在。")


def read_changes(path):
    if not path:
        return []
    try:
        raw = git(path, "status", "--porcelain=v1", "-z", "--no-renames", "--untracked-files=all")
        return [{"status": row[:2], "path": row[3:]} for row in raw.split("\0") if row]
    except Problem as exc:
        # An initialized repository with an unborn or damaged HEAD can make
        # `git status` fail before it prints the working-tree entries. Keep the
        # dashboard usable and expose the index/untracked files as a safe
        # fallback. Commit validation still checks the HEAD again before write.
        if not re.search(r"(?:bad object HEAD|failed to resolve HEAD)", str(exc), re.IGNORECASE):
            raise
        indexed = []
        for row in git(path, "ls-files", "--stage", "-z").split("\0"):
            if "\t" in row:
                indexed.append(row.split("\t", 1)[1])
        untracked = [name for name in git(path, "ls-files", "--others", "--exclude-standard", "-z").split("\0") if name]
        entries = [{"status": "A ", "path": name} for name in indexed]
        entries.extend({"status": "??", "path": name} for name in untracked if name not in set(indexed))
        return entries


def assert_normal(path):
    for marker in ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-apply", "rebase-merge", "sequencer", "index.lock"):
        marker_path = git(path, "rev-parse", "--path-format=absolute", "--git-path", marker).strip()
        if Path(marker_path).exists():
            raise Problem("此工作树正在进行其他 Git 操作。请完成后重新预览。")
    if git(path, "ls-files", "--unmerged", "-z"):
        raise Problem("工作树存在尚未解决的冲突。")


def relative(value, *, allow_codex=False):
    p = PurePosixPath(value)
    blocked = (".", "..", ".git") if allow_codex else (".", "..", ".git", ".codex")
    if p.is_absolute() or str(p) != value or any(part.casefold() in blocked for part in p.parts) or not p.parts or "\ufffd" in value:
        raise Problem("文件路径无法安全处理。")
    return p


def file_data(path, filename, *, allow_codex=False):
    clean = relative(filename, allow_codex=allow_codex)
    root = Path(path).resolve()
    target = root.joinpath(*clean.parts)
    if not target.parent.resolve().is_relative_to(root):
        raise Problem(f"文件位于工作树之外：{filename}")
    if target.is_symlink():
        return ("link", os.readlink(target))
    if not target.exists():
        return ("missing", "")
    if not target.is_file():
        raise Problem(f"请选择普通文件或符号链接：{filename}")
    stat = target.stat()
    filehash = hashlib.sha256()
    with target.open("rb") as handle:
        for block in iter(lambda: handle.read(262144), b""):
            filehash.update(block)
    return ("executable" if stat.st_mode & 0o111 else "file", filehash.hexdigest())


def commit_snapshot(path, files):
    assert_normal(path)
    if not files or len(files) != len(set(files)) or len(files) > 1000:
        raise Problem("请选择一组要提交的改动文件。")
    changes = {item["path"]: item["status"] for item in read_changes(path)}
    current = []
    for name in sorted(files):
        if name not in changes:
            raise Problem(f"文件已不在改动列表：{name}")
        current.append([name, changes[name], file_data(path, name, allow_codex=True)])
    index = git(path, "ls-files", "--stage", "-z")
    return {"digest": fingerprint([current, index]), "files": current}


def write_commit(branch, planned, message):
    path = branch["path"]
    names = [f[0] for f in planned["files"]]
    head = git(path, "rev-parse", "--verify", "--quiet", "HEAD^{commit}", optional=True)
    current_sha = head.stdout.strip() if head.returncode == 0 else None
    if active_branch(path) != branch["name"] or current_sha != branch["sha"]:
        raise Problem("工作树分支或提交已改变，请重新预览。")
    if commit_snapshot(path, names)["digest"] != planned["digest"]:
        raise Problem("所选文件或暂存区有变化，请重新预览。")
    new_paths = [name for name, status, _ in planned["files"] if status == "??"]
    if new_paths:
        git(path, "add", "--intent-to-add", "--", *new_paths)
    try:
        git(path, "commit", "--only", "--cleanup=verbatim", "--file=-", "--", *names, input_text=message + "\n")
    except Problem as exc:
        if new_paths:
            raise Problem(f"{exc}\n新文件已记录为待暂存，请重新读取 Git 状态。") from exc
        raise
    actual = git(path, "rev-parse", "HEAD").strip()
    parents = git(path, "show", "-s", "--format=%P", actual).split()
    if parents != ([branch["sha"]] if branch["sha"] else []):
        raise Problem(f"提交已生成（{actual[:12]}），但父提交已变化。任务已停止。")
    actual_paths = set(git(path, "diff-tree", "--root", "--no-renames", "--no-commit-id", "--name-only", "-r", "-z", actual).split("\0")) - {""}
    if not actual_paths.issubset(set(names)):
        raise Problem(f"提交 {actual[:12]} 有意外的文件范围。任务已停止。")
    return actual


def validate_remote_url(url):
    safe = re.fullmatch(r"(?:https://[a-zA-Z0-9.-]+(?::\d+)?/[^\s?#]+|ssh://[\w.-]+@[\w.-]+(?::\d+)?/[^\s?#]+|[\w.-]+@[\w.-]+:[\w./-]+)", url)
    if not safe and not (os.environ.get("GIT_DASHBOARD_TEST_LOCAL") == "1" and Path(url).is_absolute()):
        raise Problem("远程地址须使用 HTTPS 或 SSH，且不能内嵌凭据。")
    return url


def remote_url(path, name, push=False):
    result = git(path, "remote", "get-url", *(("--push", "--all") if push else ("--all",)), name, optional=True)
    values = result.stdout.splitlines()
    if len(values) != 1 or result.returncode:
        raise Problem("远程地址缺失或存在多个地址。")
    return validate_remote_url(values[0])


def check_new_remote(path, name, url):
    if (not name or len(name) > 200 or name.startswith("-")
            or git(path, "check-ref-format", f"refs/remotes/{name}/dashboard", optional=True).returncode):
        raise Problem("请输入有效的远程名称，例如 origin。")
    if name in git(path, "remote").splitlines():
        raise Problem(f"远程 {name} 已存在，请确认原有配置或使用其他名称。")
    if len(url) > 2000 or any(ord(char) < 32 or ord(char) == 127 for char in url):
        raise Problem("请输入有效的 Git 远程地址。")
    validate_remote_url(url)


def remote_target(repo, branch, *, root=None):
    root = root if root is not None else resolve_repo(repo)
    remotes = git(root, "remote").splitlines()
    name = branch["remote"] or ("origin" if "origin" in remotes else remotes[0] if len(remotes) == 1 else "")
    if not name:
        raise Problem("该分支没有可确定的远程目标。")
    target = branch["ref"] or "refs/heads/" + branch["name"]
    if not target.startswith("refs/heads/") or git(root, "check-ref-format", target, optional=True).returncode:
        raise Problem("远程分支无效。")
    url = remote_url(root, name, push=True)
    if remote_url(root, name) != url:
        raise Problem("此远程的读取和推送地址不同，无法核实同一个目标。")
    return {"name": name, "ref": target, "url": url}


def remote_refs(path, url, *refs):
    output = git(path, "ls-remote", "--symref", "--", url, "HEAD", *refs, timeout=10)
    data = {}
    for line in output.splitlines():
        value, sep, ref = line.partition("\t")
        if sep and SHA.fullmatch(value):
            data[ref] = value
    return data


def ancestor(path, one, two):
    return git(path, "merge-base", "--is-ancestor", one, two, optional=True).returncode == 0


def compare(path, local, remote):
    if not local:
        return {"status": "initial", "sha": remote}
    if not remote:
        return {"status": "unpublished"}
    result = git(path, "rev-list", "--left-right", "--count", f"{local}...{remote}", optional=True)
    if result.returncode:
        return {"status": "unknown", "sha": remote}
    ahead, behind = [int(n) for n in result.stdout.split()]
    return {"status": "known", "ahead": ahead, "behind": behind, "sha": remote}


def github_slug(url):
    match = re.fullmatch(r"(?:https://github\.com/|ssh://git@github\.com/|git@github\.com:)([\w.-]+/[\w.-]+)", url)
    if not match:
        return None
    return match[1].removesuffix(".git")


def web_url(url):
    """Return a browser URL for common HTTPS and SSH remotes."""
    if not isinstance(url, str):
        return None
    if url.startswith("https://"):
        return url.removesuffix(".git").split("#", 1)[0].split("?", 1)[0]
    match = re.fullmatch(r"(?:ssh://[^@]+@|[^@]+@)([^:/]+)(?::\d+)?[:/](.+?)(?:\.git)?", url)
    if match:
        return "https://" + match[1] + "/" + match[2]
    return None


def workflow_checks(root, trees, mode, branch, whisky=False, *, release_slug=None, prerelease=False):
    """Audit workflows triggered by a branch push or release.

    Ordinary branch CI is returned for the Push preview. Workflows that look
    like release, deployment, or chained automation remain blocked because
    they can create side effects outside the reviewed plan.
    """
    if mode not in ("branch", "release"):
        raise ValueError("unknown workflow mode")
    allowed = set()
    for tree in set(filter(None, trees)):
        paths = git(root, "ls-tree", "-r", "--name-only", "-z", tree, "--", ".github/workflows").split("\0")
        for name in paths:
            if not name.endswith((".yml", ".yaml")):
                continue
            body = git(root, "show", f"{tree}:{name}")
            try:
                output = run(["/usr/bin/ruby", "-r", "yaml", "-r", "json", "-e", "puts YAML.safe_load(STDIN.read).to_json"], input_text=body, timeout=5)
                data = json.loads(output)
            except (Problem, ValueError) as exc:
                raise Problem(f"无法核实 GitHub 工作流 {name}。") from exc
            if not isinstance(data, dict):
                raise Problem(f"无法核实 GitHub 工作流 {name}。")
            trigger = data.get("on", data.get("true"))
            if isinstance(trigger, str):
                trigger = {trigger: None}
            if isinstance(trigger, list) and all(isinstance(x, str) for x in trigger):
                trigger = dict.fromkeys(trigger)
            if not isinstance(trigger, dict):
                raise Problem(f"无法核实 GitHub 工作流 {name} 的触发事件。")
            if mode == "release":
                if (release_slug and release_slug.lower() == "lshayc1own/gapp" and name == ".github/workflows/agensi-release.yml"
                        and hashlib.sha256(body.encode()).hexdigest() == GAPP_RELEASE_WORKFLOW):
                    script = git(root, "show", f"{tree}:.github/scripts/prepare_agensi_release.py")
                    if hashlib.sha256(script.encode()).hexdigest() == GAPP_RELEASE_SCRIPT:
                        if not prerelease:
                            allowed.add("Prepare Agensi release（生成 Actions 产物）")
                        continue
                if {"create", "release", "workflow_run"} & trigger.keys():
                    raise Problem(f"发布可能触发额外工作流：{name}。")
                continue
            if {"workflow_run", "check_run", "check_suite", "status"} & trigger.keys():
                raise Problem(f"推送可能间接触发计划之外的工作流：{name}。")
            if "push" not in trigger:
                continue
            push = trigger["push"] or {}
            if not isinstance(push, dict):
                raise Problem(f"无法核实 GitHub 工作流 {name} 的推送条件。")
            if ("tags" in push or "tags-ignore" in push) and "branches" not in push and "branches-ignore" not in push:
                continue
            patterns = push.get("branches")
            if isinstance(patterns, list) and patterns and all(re.fullmatch(r"[\w./-]+", str(p)) for p in patterns):
                if branch not in patterns:
                    continue
            checksum = hashlib.sha256(body.encode()).hexdigest()
            if whisky and checksum in SAFE_CI:
                allowed.add(str(data.get("name", name)))
                continue
            workflow_name = str(data.get("name", name))
            risky = re.search(
                r"(?i)(?:^\s*name\s*:\s*.*(?:release|deploy|publish)|^\s*(?:release|deploy|publish)\s*:)|"
                r"(?:gh\s+release|softprops/action-gh-release|ncipollo/release-action|"
                r"appleboy/ssh-action|aws\s+(?:s3|lambda)\b|vercel\s+deploy|netlify\s+deploy)",
                body,
            )
            if risky:
                raise Problem(f"推送可能触发计划之外的发布或部署工作流：{name}。")
            allowed.add(workflow_name + " · " + checksum[:12] + "（Push 后运行）")
    return sorted(allowed)


def release_notes(root, sha, version):
    previous = git(root, "describe", "--tags", "--abbrev=0", "--match", "v[0-9]*", sha, optional=True).stdout.strip()
    source = git(root, "show", f"{sha}:CHANGELOG.md", optional=True)
    if source.returncode == 0 and version:
        match = re.search(r"^##\s+\[?" + re.escape(version) + r"\]?(?=\s|$).*?\n(.*?)(?=^##\s|\Z)", source.stdout, re.M | re.S)
        if match and match[1].strip():
            return {"text": match[1].strip()[:12000], "source": f"CHANGELOG.md · {version}"}
    span = f"{previous}..{sha}" if previous else sha
    items = git(root, "log", "--no-merges", "--max-count=30", "--format=%s", span)
    return {"text": "\n".join(f"- {line}" for line in dict.fromkeys(items.splitlines()))[:12000],
            "source": f"{previous + ' → ' if previous else ''}{sha[:12]}"}
