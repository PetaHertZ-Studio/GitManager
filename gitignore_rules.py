"""Inspect and edit ignore rules in a registered Git worktree."""
from bisect import bisect_left
from contextlib import contextmanager
import difflib
import os
from pathlib import Path
import secrets
import stat

import repository as repo


NAME = ".gitignore"
MAX_BYTES = 256 * 1024
MAX_PATHS = 1000


@contextmanager
def directory(worktree):
    try:
        descriptor = os.open(worktree, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            yield descriptor
        finally:
            os.close(descriptor)
    except OSError as exc:
        raise repo.Problem("无法安全读取或写入工作树的 .gitignore。") from exc


def read_at(directory_fd):
    root = os.fstat(directory_fd)
    identity = (root.st_dev, root.st_ino)
    try:
        descriptor = os.open(NAME, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory_fd)
    except FileNotFoundError:
        return None, repo.fingerprint(identity), 0o644
    with os.fdopen(descriptor, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise repo.Problem(".gitignore 需要是普通文件。")
        raw = handle.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise repo.Problem(".gitignore 超过 256 KiB，请在编辑器中处理。")
    try:
        text = raw.decode("utf-8")
    except UnicodeError as exc:
        raise repo.Problem(".gitignore 需要使用 UTF-8 编码。") from exc
    if "\0" in text:
        raise repo.Problem(".gitignore 需要是 UTF-8 文本文件。")
    revision = repo.fingerprint([identity, info.st_ino, info.st_mtime_ns, info.st_ctime_ns, text])
    return text, revision, stat.S_IMODE(info.st_mode)


def read(worktree):
    with directory(worktree) as directory_fd:
        text, revision, _ = read_at(directory_fd)
        return {"content": text, "revision": revision}


def checked_bytes(text):
    data = text.encode("utf-8")
    if len(data) > MAX_BYTES or "\0" in text:
        raise repo.Problem(".gitignore 必须是 256 KiB 以内的 UTF-8 文本。")
    return data


def write(worktree, content, *, expected=None):
    with directory(worktree) as directory_fd:
        previous, revision, mode = read_at(directory_fd)
        if expected is not None and revision != expected:
            raise repo.Problem(".gitignore 已变化，请重新读取并预览。")
        if previous == content:
            return revision
        if content is None:
            os.unlink(NAME, dir_fd=directory_fd)
        else:
            data = checked_bytes(content)
            name = ".gitignore.dashboard-" + secrets.token_hex(12)
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
            descriptor = os.open(name, flags, 0o600, dir_fd=directory_fd)
            try:
                with os.fdopen(descriptor, "wb") as handle:
                    handle.write(data)
                    os.fchmod(handle.fileno(), mode)
                if read_at(directory_fd)[1] != revision:
                    raise repo.Problem(".gitignore 已变化，请重新读取并预览。")
                if previous is None:
                    os.link(name, NAME, src_dir_fd=directory_fd, dst_dir_fd=directory_fd)
                else:
                    os.replace(name, NAME, src_dir_fd=directory_fd, dst_dir_fd=directory_fd)
            finally:
                try:
                    os.unlink(name, dir_fd=directory_fd)
                except FileNotFoundError:
                    pass
        return read_at(directory_fd)[1]


def rule(path):
    if any(char in path for char in ("\r", "\n", "\0")):
        raise repo.Problem("含换行的路径需手动配置忽略。")
    return "/" + "".join("\\" + char if char in "\\*[?] " else char for char in path)


def check(worktree, paths):
    if not 1 <= len(paths) <= MAX_PATHS:
        raise repo.Problem("请输入 1 至 1000 个仓库内的相对路径。")
    targets = {}
    for value in paths:
        if not isinstance(value, str):
            raise repo.Problem("请提供有效的相对路径。")
        path = value.removeprefix("./")
        if len(path.encode("utf-8")) > 4096 or any(char in path for char in "\r\n\0"):
            raise repo.Problem("路径过长或包含换行符。")
        clean = repo.relative(path.removesuffix("/"), allow_codex=True)
        targets[path] = str(clean)
    # check-ignore does not accept the global --literal-pathspecs option.
    result = repo.run([repo.GIT, "-C", worktree, "check-ignore", "--no-index", "-v", "-n", "-z", "--stdin"],
                      env=repo.git_env(), input_text="".join("./" + path + "\0" for path in targets), optional=True)
    if result.returncode not in (0, 1):
        raise repo.Problem(repo.safe_error(result.stderr.strip()))
    fields = result.stdout.split("\0")[:-1]
    matches = {}
    for offset in range(0, len(fields) - 3, 4):
        source, line, pattern, path = fields[offset:offset + 4]
        matches[path.removeprefix("./")] = (source, line, pattern)
    if len(fields) != len(targets) * 4 or matches.keys() != targets.keys():
        raise repo.Problem("Git 返回的忽略规则不完整，请刷新后重试。")
    tracked = sorted(set(filter(None, repo.git(worktree, "ls-files", "--cached", "-z").split("\0"))))
    tracked_files = set(tracked)
    output = []
    root = Path(worktree)
    for path, clean in targets.items():
        source, line, pattern = matches[path]
        # '/' and '0' are adjacent in the sort order. This range counts only descendants.
        children = bisect_left(tracked, clean + "0") - bisect_left(tracked, clean + "/")
        target = root / clean
        directory_path = bool(path.endswith("/") or children or (not target.is_symlink() and target.is_dir()))
        output.append({"path": path, "directory": directory_path, "tracked": clean in tracked_files,
                       "tracked_children": children, "ignored": bool(pattern and not pattern.startswith("!")),
                       "source": source, "line": int(line) if line else None, "pattern": pattern})
    return output


def add_paths(worktree, draft, paths, *, existing_rules):
    checks = check(worktree, paths)
    newline = "\r\n" if "\r\n" in draft else "\n"
    lines = draft.splitlines()
    rules = []
    for item in checks:
        path = item["path"].removesuffix("/")
        pattern = rule(path + ("/" if item["directory"] else ""))
        if path == NAME:
            item["result"] = "rule_file"
        elif item["tracked"]:
            item["result"] = "tracked"
        elif existing_rules and item["ignored"]:
            item["result"] = "already_ignored"
        elif pattern in rules or (lines and pattern == lines[-1]):
            item["result"] = "present"
        else:
            item["result"] = "added"
            rules.append(pattern)
    if rules:
        separator = "" if not draft or draft.endswith("\n") else newline
        draft += separator + newline.join(rules) + newline
    return draft, checks


def from_editor(content, previous):
    text = content.replace("\r\n", "\n")
    if previous and "\r\n" in previous:
        normalized = previous.replace("\r\n", "\n")
        if text == normalized:
            return previous
        if "\n" not in previous.replace("\r\n", ""):
            return text.replace("\n", "\r\n")
    return text


def diff(before, after):
    def lines(content):
        return (content or "").splitlines(keepends=True)
    changes = difflib.unified_diff(lines(before), lines(after),
                                   "/dev/null" if before is None else "a/.gitignore",
                                   "/dev/null" if after is None else "b/.gitignore")
    return "".join(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n" for line in changes)
