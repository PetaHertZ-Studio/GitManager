"""Prepare and inspect local-only branch integrations in isolated bare repositories."""
from __future__ import annotations

import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

import repository as repo

DRAFT_ID = re.compile(r"[a-f0-9]{32}")
REGULAR = {"100644", "100755"}
MAX_TEXT = 60 * 1024
MARKERS = re.compile(r"^(?:<{7,} |\|{7,} |>{7,} )", re.MULTILINE)
STRUCTURAL = re.compile(r"(?:directory|rename|file location|submodule|distinct types)", re.IGNORECASE)


def dump(path, value):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
        json.dump(value, stream, ensure_ascii=True)
        temporary = Path(stream.name)
    temporary.replace(path)


def source_url(root, remote):
    if not remote or remote not in repo.git(root, "remote").splitlines():
        raise repo.Problem("该远程已不存在。")
    return repo.remote_url(root, remote)


def source_refs(root, remote):
    url = source_url(root, remote)
    # The complete format keeps slash-containing branch names intact.
    prefix = "refs/heads/"
    raw = repo.git(root, "ls-remote", "--heads", "--", url, timeout=12)
    return {ref.removeprefix(prefix): oid for line in raw.splitlines()
            for oid, _, ref in [line.partition("\t")] if ref.startswith(prefix) and repo.SHA.fullmatch(oid)}


def checked_branch(root, branch):
    if repo.git(root, "check-ref-format", "refs/heads/" + branch, optional=True).returncode:
        raise repo.Problem("来源分支名无效。")


def select_source(entry, branch, remote):
    root = repo.resolve_repo(entry)
    checked_branch(root, branch)
    if remote:
        url = source_url(root, remote)
        sha = repo.remote_refs(root, url, "refs/heads/" + branch).get("refs/heads/" + branch)
        if not sha:
            raise repo.Problem("远程上找不到选中的分支。")
        return {"branch": branch, "remote": remote, "sha": sha, "url": url}
    sha = repo.select_branch(entry, branch)["sha"]
    if not sha:
        raise repo.Problem("来源分支还没有提交。")
    return {"branch": branch, "remote": "", "sha": sha}


def sources(entry, remote=""):
    root = repo.resolve_repo(entry)
    if remote:
        return {"branches": [{"name": name, "sha": sha} for name, sha in sorted(source_refs(root, remote).items())]}
    return {"branches": [{"name": b["name"], "sha": b["sha"]} for b in repo.branches(entry) if b["sha"]],
            "remotes": repo.git(root, "remote").splitlines()}


def workspace(state, draft_id):
    if not DRAFT_ID.fullmatch(draft_id):
        raise repo.Problem("整合草稿无效。")
    return state / "integrations" / draft_id


def read_draft(state, draft_id):
    path = workspace(state, draft_id)
    try:
        return path, json.loads((path / "draft.json").read_text())
    except (ValueError, OSError) as exc:
        raise repo.Problem("找不到整合草稿，请重新分析分支。") from exc


def parse_merge(output):
    records = iter(output.split("\0"))
    merged = next(records, "")
    if not repo.SHA.fullmatch(merged):
        raise repo.Problem("Git 没有生成可审阅的合并树。")
    conflicts = {}
    for record in records:
        if not record:
            break
        metadata, _, path = record.partition("\t")
        mode, oid, stage = metadata.split()
        conflicts.setdefault(path, {})[int(stage)] = {"mode": mode, "oid": oid}
    messages = []
    for record in records:
        if not record:
            break
        paths = [next(records) for _ in range(int(record))]
        category, msg = next(records), next(records)
        if category.startswith("CONFLICT"):
            messages.append({"paths": paths, "category": category, "message": msg.strip()})
    return merged, conflicts, messages


def path_list(path, one, other):
    return set(repo.git(path, "diff", "--name-only", "--no-ext-diff", "--no-renames", "-z",
                        one, other, "--", timeout=60).split("\0")) - {""}


def start(state, draft_id, entry, target, branch, remote, expected_sha, requirements):
    if len(requirements) > 2500:
        raise repo.Problem("处理要求最多 2500 字。")
    source = select_source(entry, branch, remote)
    if expected_sha != source["sha"]:
        raise repo.Problem("来源分支已更新，请刷新来源列表后再分析。")
    if not remote and target["name"] == branch:
        raise repo.Problem("请选择不同于目标的来源分支。")
    root = repo.resolve_repo(entry)
    folder = workspace(state, draft_id)
    folder.mkdir(parents=True)
    bare = folder / "git"
    try:
        object_format = repo.git(root, "rev-parse", "--show-object-format").strip()
        repo.git(folder, "init", "--bare", f"--object-format={object_format}", str(bare))
        objects = repo.git(root, "rev-parse", "--path-format=absolute", "--git-path", "objects").strip()
        if "\n" in objects or "\r" in objects:
            raise repo.Problem("无法读取此仓库的 Git 对象路径。")
        (bare / "objects/info/alternates").write_text(objects + "\n")
        if remote:
            repo.git(bare, "fetch", "--no-tags", "--no-recurse-submodules", "--no-write-fetch-head", "--",
                     source["url"], f"refs/heads/{branch}:refs/heads/source", timeout=180)
            actual = repo.git(bare, "rev-parse", "refs/heads/source").strip()
            if actual != source["sha"]:
                raise repo.Problem("拉取过程中来源已更新，请刷新来源列表。")
        ours, theirs = target["sha"], source["sha"]
        bases = repo.git(bare, "merge-base", "--all", ours, theirs, optional=True)
        if bases.returncode:
            raise repo.Problem("两条分支没有可用的共同祖先。")
        base = bases.stdout.splitlines()[0]
        raw = repo.git(bare, "merge-tree", "--write-tree", "-z", "--messages", ours, theirs, optional=True, timeout=120)
        if raw.returncode not in (0, 1):
            raise repo.Problem(repo.safe_error(raw.stderr.strip()) or "Git 无法分析这次分支整合。")
        merged, conflicts, notices = parse_merge(raw.stdout)
        if raw.returncode == 1 and not conflicts and not notices:
            raise repo.Problem("Git 检测到冲突，未返回可审核的结果。")
        paths = sorted(path_list(bare, base, ours) | path_list(bare, base, theirs) | set(conflicts))
        draft = {"draft_id": draft_id, "repo_id": entry["id"], "target": target, "source": source,
                 "base": base, "multiple_bases": len(bases.stdout.splitlines()) > 1, "merge_tree": merged,
                 "conflicts": conflicts, "notices": notices, "paths": paths, "requirements": requirements.strip(),
                 "blocked": any(STRUCTURAL.search(n["category"]) for n in notices)}
        dump(folder / "draft.json", draft)
    except Exception:
        shutil.rmtree(folder)
        raise
    return {"draft_id": draft_id, "target": target["name"], "target_sha": ours,
            "source": "/".join(filter(None, (remote, branch))), "source_sha": theirs,
            "files": [{"path": p, "conflict": p in conflicts} for p in paths],
            "notices": notices, "blocked": draft["blocked"]}


def entry_at(bare, revision, path):
    output = repo.git(bare, "ls-tree", "-z", revision, "--", path)
    if not output:
        return None
    meta, _, name = output.rstrip("\0").partition("\t")
    if name != path:
        return None
    mode, kind, oid = meta.split()
    return {"mode": mode, "oid": oid} if kind != "tree" else None


def file_entries(bare, draft, path):
    stages = draft["conflicts"].get(path)
    if stages is not None:
        return {"base": stages.get("1"), "target": stages.get("2"), "source": stages.get("3"),
                "merged": entry_at(bare, draft["merge_tree"], path)}
    return {"base": entry_at(bare, draft["base"], path), "target": entry_at(bare, draft["target"]["sha"], path),
            "source": entry_at(bare, draft["source"]["sha"], path), "merged": entry_at(bare, draft["merge_tree"], path)}


def text_of(bare, item):
    if item is None:
        return {"exists": False, "text": None}
    result = {"exists": True, "text": None}
    if item["mode"] not in REGULAR:
        return result
    size = int(repo.git(bare, "cat-file", "-s", item["oid"]).strip())
    if size > MAX_TEXT:
        return result
    blob = subprocess.check_output([repo.GIT, "-C", str(bare), "cat-file", "blob", item["oid"]],
                                   env=repo.git_env(), timeout=10).decode("utf-8", errors="replace")
    if "\0" not in blob and "\ufffd" not in blob:
        result["text"] = blob
    return result


def read_file(state, draft_id, path):
    folder, draft = read_draft(state, draft_id)
    if path not in draft["paths"]:
        raise repo.Problem("此文件不在整合范围内。")
    versions = file_entries(folder / "git", draft, path)
    return {"path": path, "conflict": path in draft["conflicts"],
            "versions": {key: text_of(folder / "git", item) for key, item in versions.items()}}


def index_git(bare, index, *args, input_text=None):
    env = dict(repo.git_env(), GIT_INDEX_FILE=str(index))
    return repo.run([repo.GIT, "-C", str(bare), "--literal-pathspecs", *args], env=env, input_text=input_text, timeout=120)


def resolved_tree(folder, draft, changes):
    if draft["blocked"]:
        raise repo.Problem("这次整合包含重命名、目录或子模块结构冲突，需要在项目中处理这些结构变化。")
    if not isinstance(changes, dict) or set(changes) - set(draft["paths"]):
        raise repo.Problem("整合结果含有未审核的路径。")
    unresolved = set(draft["conflicts"]) - set(changes)
    if unresolved:
        raise repo.Problem(f"还有 {len(unresolved)} 个冲突未处理。")
    bare = folder / "git"
    with tempfile.TemporaryDirectory(dir=folder) as temporary:
        index = Path(temporary) / "index"
        index_git(bare, index, "read-tree", draft["merge_tree"])
        for path, choice in sorted(changes.items()):
            repo.relative(path)
            versions = file_entries(bare, draft, path)
            if not isinstance(choice, dict):
                raise repo.Problem("文件处理方式无效。")
            kind = choice.get("choice")
            if kind in ("target", "source"):
                entry = versions[kind]
            elif kind == "delete":
                entry = None
            elif kind == "text":
                text = choice.get("text")
                if not isinstance(text, str) or "\0" in text or len(text.encode()) > MAX_TEXT or MARKERS.search(text):
                    raise repo.Problem(f"文本太大、无效或仍包含冲突标记：{path}")
                baseline = next((v for k, v in versions.items() if k != "base" and v and v["mode"] in REGULAR), None)
                if not baseline or text_of(bare, baseline)["text"] is None:
                    raise repo.Problem(f"此文件不支持直接编辑文本：{path}")
                oid = repo.git(bare, "hash-object", "-w", "--stdin", input_text=text).strip()
                entry = {"mode": baseline["mode"], "oid": oid}
            else:
                raise repo.Problem(f"请选择文件处理方式：{path}")
            if entry is None:
                index_git(bare, index, "update-index", "-z", "--index-info",
                          input_text=f"0 {'0' * len(draft['merge_tree'])}\t{path}\0")
            else:
                index_git(bare, index, "update-index", "--add", "--cacheinfo", entry["mode"], entry["oid"], path)
        tree = index_git(bare, index, "write-tree").strip()
    return tree


def preview(state, draft_id, entry, changes, destination, requirements):
    folder, draft = read_draft(state, draft_id)
    if len(requirements) > 2500:
        raise repo.Problem("处理要求最多 2500 字。")
    target = repo.select_branch(entry, draft["target"]["name"])
    if target != draft["target"]:
        raise repo.Problem("目标分支已变化，请重新分析。")
    if destination not in ("review", "target"):
        raise repo.Problem("请选择本地交付方式。")
    if destination == "target" and (not target["path"] or repo.read_changes(target["path"])):
        raise repo.Problem("直接应用需要干净且已检出的目标工作树。可先生成审阅分支。")
    tree = resolved_tree(folder, draft, changes)
    bare = folder / "git"
    sha = target["sha"]
    diff = repo.git(bare, "diff", "--no-ext-diff", "--no-textconv", "--no-color", sha, tree, "--", timeout=60)
    changed = sorted(path_list(bare, sha, tree))
    patch_check = repo.git(bare, "diff", "--check", "--no-ext-diff", sha, tree, "--", optional=True, timeout=60)
    if "leftover conflict marker" in patch_check.stdout:
        raise repo.Problem("候选结果仍包含 Git 冲突标记。请检查预览文件。")
    target_ref = "dashboard/integration-" + draft_id[:12] if destination == "review" else target["name"]
    spec = {"draft_id": draft_id, "source": draft["source"], "destination": destination, "result_branch": target_ref,
            "tree": tree, "files": changed, "diff_excerpt": diff[:21000], "diff_truncated": len(diff) > 21000,
            "warnings": patch_check.stdout[:4000], "requirements": requirements.strip(),
            "resolved": sorted(draft["conflicts"])}
    return target, spec


def apply(state, entry, branch, spec):
    folder, draft = read_draft(state, spec["draft_id"])
    root = repo.resolve_repo(entry)
    source = spec["source"]
    if select_source(entry, source["branch"], source["remote"]) != source:
        raise repo.Problem("来源分支已更新，请重新分析并审核。")
    if branch != draft["target"]:
        raise repo.Problem("目标分支已变化，请重新分析并审核。")
    if spec["destination"] == "target":
        if not branch["path"] or repo.active_branch(branch["path"]) != branch["name"]:
            raise repo.Problem("目标分支已经切换。")
        repo.assert_normal(branch["path"])
        if repo.read_changes(branch["path"]):
            raise repo.Problem("目标工作树产生了未提交改动。可改用审阅分支。")
    bare = folder / "git"
    ours, theirs, tree = branch["sha"], source["sha"], spec["tree"]
    ours_tree = repo.git(bare, "rev-parse", f"{ours}^{{tree}}").strip()
    theirs_tree = repo.git(bare, "rev-parse", f"{theirs}^{{tree}}").strip()
    if tree == ours_tree and repo.ancestor(bare, theirs, ours):
        result = ours
    elif tree == theirs_tree and repo.ancestor(bare, ours, theirs):
        result = theirs
    else:
        author_env = repo.git_env()
        for role in ("AUTHOR", "COMMITTER"):
            value = repo.git(root, "var", f"GIT_{role}_IDENT").strip()
            match = re.fullmatch(r"(.*) <([^<>]+)> \d+ [+-]\d{4}", value)
            if not match:
                raise repo.Problem("请先配置仓库的 Git 作者身份。")
            author_env[f"GIT_{role}_NAME"], author_env[f"GIT_{role}_EMAIL"] = match.groups()
        parents = ["-p", ours] + ([] if repo.ancestor(bare, theirs, ours) else ["-p", theirs])
        result = repo.run([repo.GIT, "-C", str(bare), "commit-tree", tree, *parents],
                          env=author_env, input_text=f"Integrate {source['branch']} into {branch['name']}\n").strip()
    if result != ours:
        # Import only the approved commit and its dependencies, without FETCH_HEAD or tracking refs.
        export_ref = "refs/heads/result-" + result
        repo.git(bare, "update-ref", export_ref, result)
        repo.run([repo.GIT, "-C", str(root), "-c", "core.hooksPath=/dev/null", "fetch", "--no-tags",
                  "--no-recurse-submodules", "--no-write-fetch-head", "--", str(bare), export_ref],
                 env=dict(repo.git_env(), GIT_ALLOW_PROTOCOL="file"), timeout=180)
    destination = spec["result_branch"]
    if spec["destination"] == "review":
        repo.git(root, "update-ref", "refs/heads/" + destination, result, "0" * len(result))
    elif result != ours:
        path = branch["path"]
        if repo.active_branch(path) != branch["name"] or repo.git(path, "rev-parse", "HEAD").strip() != ours or repo.read_changes(path):
            raise repo.Problem("目标工作树已变化。")
        repo.git(path, "merge", "--ff-only", "--no-autostash", result, timeout=120)
    return {"sha": result, "branch": destination, "integration": spec["destination"]}
