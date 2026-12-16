"""Find and read explicitly selected commit guidance in a local worktree."""
from contextlib import ExitStack
import os
from pathlib import Path, PurePosixPath
import re
import stat

import agent_review
import repository as repo


MAX_BYTES = 12 * 1024
COMMON_FILES = (".gitmessage", ".gitmessage.txt", "COMMIT_MESSAGE.md", "AGENTS.md", "CONTRIBUTING.md")
COMMIT_NAME = re.compile(r"(?:^|[./_-])commits?(?:[./_-]|$)", re.IGNORECASE)


def relative_path(value):
    path = PurePosixPath(value)
    if (not path.parts or path.is_absolute() or path.as_posix() != value or ".." in path.parts
            or any(ord(char) < 32 for char in value) or agent_review.protected(value)):
        raise repo.Problem("请选择项目内可读取的相对文件路径。")
    return path


def candidates(root):
    files = repo.git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard").split("\0")
    names = set(COMMON_FILES)
    names.update(path for path in files if COMMIT_NAME.search(path) and
                 (Path(path).suffix.lower() in (".md", ".txt", ".prompt") or Path(path).name.startswith(".gitmessage")))
    template = repo.git(root, "config", "--local", "--get", "commit.template", optional=True)
    if template.returncode == 0 and template.stdout.strip():
        path = Path(template.stdout.strip()).expanduser()
        if path.is_absolute() and path.is_relative_to(root):
            path = path.relative_to(root)
        names.add(path.as_posix())
    ordered = sorted(names, key=lambda name: (name not in COMMON_FILES, name.casefold()))
    found = []
    for name in ordered:
        try:
            path = root / relative_path(name)
            if path.resolve() != path or not path.is_file() or any(
                    os.path.lexists(parent / ".git") for parent in path.parents if parent.is_relative_to(root) and parent != root):
                continue
            found.append(name)
        except (repo.Problem, OSError, RuntimeError):
            continue
        if len(found) == 30:
            break
    return found


def read(root, value):
    path = relative_path(value)
    try:
        with ExitStack() as handles:
            directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
            parent = os.open(root, directory_flags)
            handles.callback(os.close, parent)
            for segment in path.parts[:-1]:
                parent = os.open(segment, directory_flags, dir_fd=parent)
                handles.callback(os.close, parent)
                try:
                    os.stat(".git", dir_fd=parent, follow_symlinks=False)
                except FileNotFoundError:
                    continue
                raise repo.Problem("该文件位于另一个 Git 仓库。请切换到对应项目后关联。")
            descriptor = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
            with os.fdopen(descriptor, "rb") as file:
                if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
                    raise repo.Problem("请关联普通文本文件。")
                raw = file.read(MAX_BYTES + 1)
    except (OSError, ValueError) as exc:
        raise repo.Problem("无法读取此文件。请确认它在当前工作树内，且路径中没有符号链接。") from exc
    if len(raw) > MAX_BYTES:
        raise repo.Problem("规范文件超过 12 KiB。请关联一份专门的提交规范文件。")
    try:
        text = raw.decode("utf-8-sig").strip()
    except UnicodeError as exc:
        raise repo.Problem("提交规范文件需要使用 UTF-8 文本。") from exc
    if not text or "\0" in text or agent_review.SECRET.search(text):
        raise repo.Problem("规范文件为空、不是文本，或含疑似凭据。")
    return text
