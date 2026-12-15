"""Resolve GitHub co-authors and format the exact reviewed commit message."""
from functools import lru_cache
import json
import re
from urllib.error import HTTPError, URLError
from urllib.parse import quote, unquote, urlsplit
from urllib.request import Request, urlopen

from repository import Problem


PRESETS = {
    "codex": {"name": "Codex", "login": "codex", "account_id": 267193182},
    "claude": {"name": "Claude", "login": "claude", "account_id": 81847},
    "copilot": {"name": "GitHub Copilot", "login": "Copilot", "account_id": 198982749},
}
LOGIN = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9-]{0,38}(?:\[bot\])?")
TRAILER = re.compile(r"^[ \t]*Co-authored-by:[^\r\n]*<([^<>\s]+)>[ \t]*$", re.MULTILINE | re.IGNORECASE)


def presets():
    return [{"ref": key, "name": profile["name"]} for key, profile in PRESETS.items()]


def from_profile_url(value):
    try:
        parts = urlsplit(value.strip())
        login = unquote(parts.path.removeprefix("/").removesuffix("/"))
    except ValueError as exc:
        raise Problem("请输入 GitHub 个人主页链接。") from exc
    if parts.scheme != "https" or parts.netloc.lower() != "github.com" or not LOGIN.fullmatch(login):
        raise Problem("请输入 GitHub 个人主页链接，例如 https://github.com/username。")
    return login.lower()


@lru_cache(maxsize=128)
def github_profile(login):
    request = Request("https://api.github.com/users/" + quote(login, safe=""), headers={
        "Accept": "application/vnd.github+json", "User-Agent": "Magpie-Git-Dashboard",
    })
    try:
        with urlopen(request, timeout=8) as response:
            data = json.load(response)
    except HTTPError as exc:
        if exc.code == 404:
            raise Problem("GitHub 找不到这个账号。请检查链接。") from exc
        raise Problem(f"GitHub 暂时无法解析共同作者（HTTP {exc.code}）。") from exc
    except (URLError, TimeoutError, ValueError) as exc:
        raise Problem("暂时无法读取 GitHub 账号。请稍后重试。") from exc
    if not isinstance(data, dict):
        raise Problem("暂时无法读取 GitHub 账号。请稍后重试。")
    canonical = data.get("login")
    account_id = data.get("id")
    if (data.get("type") not in ("User", "Bot") or not isinstance(canonical, str) or not LOGIN.fullmatch(canonical)
            or type(account_id) is not int or account_id < 1):
        raise Problem("请填写 GitHub 用户或机器人账号的个人主页链接。")
    name = re.sub(r"[\x00-\x1f\x7f<>]+", " ", str(data.get("name") or "")).strip()[:100]
    return {"name": name or canonical, "login": canonical, "account_id": account_id}


def coauthor(value):
    if not isinstance(value, str) or len(value) > 240:
        raise Problem("共同作者选项无效。")
    if value in PRESETS:
        ref, profile = value, PRESETS[value]
    else:
        login = from_profile_url(value)
        aliases = {p["login"].lower(): key for key, p in PRESETS.items()}
        ref = aliases.get(login)
        profile = PRESETS[ref] if ref else github_profile(login)
        ref = ref or next((key for key, p in PRESETS.items() if p["account_id"] == profile["account_id"]), None)
        if ref:
            profile = PRESETS[ref]
        else:
            ref = "https://github.com/" + quote(profile["login"], safe="[]")
    return {"ref": ref, "name": profile["name"], "login": profile["login"],
            "email": f"{profile['account_id']}+{profile['login']}@users.noreply.github.com"}


def format_message(title, description, refs):
    if not isinstance(title, str) or not title.strip() or "\x00" in title:
        raise Problem("请输入有效的提交标题。")
    if description is None:
        if len(title) > 1800:
            raise Problem("提交信息太长。")
        message = title.strip()
    else:
        if len(title) > 160 or "\n" in title or "\r" in title:
            raise Problem("提交标题需要单行且最多 160 字符。")
        if not isinstance(description, str) or len(description) > 1600 or "\x00" in description:
            raise Problem("提交描述最多 1600 字符。")
        message = "\n\n".join(part for part in (title.strip(), description.strip()) if part)
    if refs is None:
        refs = []
    if not isinstance(refs, list) or len(refs) > 20:
        raise Problem("每次提交最多可选择 20 位共同作者。")
    existing = {email.casefold() for email in TRAILER.findall(message)}
    trailers = []
    for value in refs:
        person = coauthor(value)
        email = person["email"].casefold()
        if email not in existing:
            existing.add(email)
            trailers.append(f"Co-authored-by: {person['name']} <{person['email']}>")
    if trailers:
        # Preserve an existing trailer block for Git's trailer parser.
        joiner = "\n" if TRAILER.fullmatch(message.rsplit("\n", 1)[-1]) else "\n\n"
        message += joiner + "\n".join(trailers)
    return message
