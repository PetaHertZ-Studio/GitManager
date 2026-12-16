"""Create empty GitHub repositories with the dashboard's existing gh login."""
import re

import delivery
import repository as repo


def account():
    try:
        user = delivery.gh_json("api", "user", timeout=15)
    except repo.Problem as exc:
        raise repo.Problem(f"无法读取本机 GitHub 登录。请检查 gh auth status。{exc}") from exc
    return {"login": user["login"], "id": user["id"]}


def owners():
    user = account()
    entries = [dict(user, kind="personal")]
    try:
        for page in range(1, 11):
            orgs = delivery.gh_json("api", f"user/orgs?per_page=100&page={page}", timeout=15)
            entries.extend({"login": org["login"], "id": org["id"], "kind": "organization"} for org in orgs)
            if len(orgs) < 100:
                break
    except repo.Problem:
        return {"account": user, "owners": entries, "notice": "GitHub 组织列表读取失败。仍可选择个人账号。"}
    return {"account": user, "owners": entries}


def clone_address(slug, protocol):
    if protocol == "https":
        return f"https://github.com/{slug}.git"
    if protocol == "ssh":
        return f"git@github.com:{slug}.git"
    raise repo.Problem("请选择 HTTPS 或 SSH。")


def create(plan):
    slug = plan["slug"]
    endpoint = "user/repos" if plan["owner"]["kind"] == "personal" else f"orgs/{plan['owner']['login']}/repos"
    body = {"name": plan["repository_name"], "private": plan["visibility"] == "private", "auto_init": False}
    try:
        created = delivery.gh_json("api", "--method", "POST", endpoint, data=body, timeout=30)
    except repo.Problem as exc:
        raise repo.Problem(f"GitHub 未确认创建 {slug}。{exc}\n仓库地址 https://github.com/{slug}") from exc
    owner = created.get("owner") or {}
    if (created.get("full_name", "").lower() != slug.lower() or owner.get("id") != plan["owner"]["id"]
            or created.get("visibility") != plan["visibility"]):
        raise repo.Problem(f"GitHub 返回的仓库与审核信息不一致，请核对 https://github.com/{slug}。")
    return {"slug": slug, "html_url": f"https://github.com/{slug}", "url": plan["url"]}


def preview(owner, repository_name, visibility, protocol):
    if (not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", repository_name) or repository_name in (".", "..")
            or repository_name.lower().endswith(".git")):
        raise repo.Problem("仓库名可使用英文字母、数字、点、下划线和连字符，最多 100 个字符。")
    if visibility not in ("private", "public"):
        raise repo.Problem("请选择私有或公开。")
    available = owners()
    selected = next((item for item in available["owners"] if item["login"].lower() == owner.lower()), None)
    if not selected:
        raise repo.Problem("GitHub 当前登录无法选择这个所有者，请刷新所有者列表。")
    slug = f"{selected['login']}/{repository_name}"
    url = clone_address(slug, protocol)
    if delivery.gh_json("api", f"repos/{slug}", optional=True, timeout=15) is not None:
        raise repo.Problem(f"GitHub 仓库 {slug} 已存在，可切换到「关联已有远程」。")
    return {"account": available["account"], "owner": selected, "repository_name": repository_name, "slug": slug,
            "visibility": visibility, "protocol": protocol, "url": url}
