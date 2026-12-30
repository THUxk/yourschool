"""Apply MCP review moderation requests against a main-branch checkout.

Each moderation_*.json is applied as its own Git commit with a Moderation-Id
trailer, so every change is auditable and revertible, and retries are idempotent.
Requires only Python's standard library and git.
"""

import json
import re
import subprocess
import sys
from pathlib import Path

from review_data import DataError, json_bytes
from reviews import Snapshot, review_key as make_review_key

COURSE_PATH = re.compile(r"^data/courses/(\d+)\.json$")
PATCH_FIELDS = {"comment", "rating", "score"}


def git(root, *args):
    result = subprocess.run(
        ["git", *args], cwd=root, capture_output=True, text=True, check=True,
    )
    return result.stdout.strip()


def already_applied(root, moderation_id):
    if not moderation_id:
        return False
    out = git(root, "log", "--format=%B", "--grep=" + f"Moderation-Id: {moderation_id}")
    return bool(out.strip())


def current_blob_sha(root, relative):
    result = subprocess.run(
        ["git", "rev-parse", "--verify", f"HEAD:{relative}"],
        cwd=root, capture_output=True, text=True,
    )
    return result.stdout.strip() if result.returncode == 0 else None


def validate_patch(patch):
    if not isinstance(patch, dict) or not patch or set(patch) - PATCH_FIELDS:
        raise DataError("无效的点评编辑字段")
    if "comment" in patch:
        if not isinstance(patch["comment"], str) or not 1 <= len(patch["comment"]) <= 20000:
            raise DataError("点评内容长度无效")
    if "rating" in patch:
        rating = patch["rating"]
        if type(rating) not in (int, float) or not 1 <= rating <= 5:
            raise DataError("推荐指数必须是 1–5 的数字")
    if "score" in patch and patch["score"] is not None and not isinstance(patch["score"], str):
        raise DataError("score 字段无效")


def apply_one(root, path):
    try:
        request = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        return "invalid", f"JSON 解析失败: {error}"
    if not isinstance(request, dict):
        return "invalid", "请求必须是 JSON 对象"

    moderation_id = str(request.get("id") or path.name)[:120]
    if already_applied(root, moderation_id):
        return "applied", "已处理，跳过"

    action = request.get("action")
    course_id = str(request.get("courseId") or "")
    review_id = request.get("reviewId")
    expected_sha = request.get("expectedSha")
    reason = str(request.get("reason") or "")[:300]
    actor = str(request.get("actor") or "mcp")[:80]
    if action not in ("delete", "edit"):
        return "invalid", "不支持的操作"
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", course_id):
        return "invalid", "课程 sqid 格式无效"
    if type(review_id) is not int or review_id <= 0:
        return "invalid", "点评编号无效"
    if not isinstance(expected_sha, str) or not re.fullmatch(r"[a-f0-9]{40}", expected_sha):
        return "invalid", "缺少有效的 expectedSha"

    relative = f"data/courses/{course_id}.json"
    if current_blob_sha(root, relative) != expected_sha:
        return "stale", "课程数据已变更，跳过以避免误改"

    patch = None
    if action == "edit":
        try:
            validate_patch(request.get("patch"))
        except DataError as error:
            return "invalid", str(error)
        patch = request["patch"]

    snapshot = Snapshot(root, git(root, "rev-parse", "HEAD"))
    sqid = int(course_id)
    target = (sqid, review_id)
    if target not in snapshot.reviews:
        return "missing", "点评已不存在，跳过"

    try:
        if action == "delete":
            plan, backups = snapshot.deletion({make_review_key(sqid, snapshot.reviews[target])})
            label = "delete"
        else:
            current = snapshot.reviews[target]
            updated = {**current, **patch}
            plan = snapshot.plan({target}, [{"course": sqid, "review": updated}])
            backups = [snapshot.describe(sqid, current)]
            label = "edit"
    except (DataError, KeyError, ValueError) as error:
        return "invalid", f"无法生成变更计划: {error}"

    if not plan.writes:
        return "applied", "无内容变化"

    for file_path, pending in plan.writes.items():
        file_path.parent.mkdir(parents=True, exist_ok=True)
        file_path.write_bytes(json_bytes(pending))

    git(root, "add", "-A", "--", "data")
    if not git(root, "status", "--porcelain", "--", "data"):
        return "applied", "无内容变化"

    summary = reason.replace("\n", " ")[:200] or "无说明"
    message = (
        f"chore(data): mcp {label} review {course_id}#{review_id}\n\n"
        f"Actor: {actor}\nReason: {summary}\nModeration-Id: {moderation_id}"
    )
    git(root, "-c", "commit.gpgSign=false", "commit", "-m", message)
    return "applied", f"已提交 {len(plan.writes)} 个文件（{len(backups)} 条点评）"


def main():
    if len(sys.argv) != 3:
        print("usage: apply_moderation.py <main-workspace> <moderation-dir>", file=sys.stderr)
        return 2
    root = Path(sys.argv[1]).resolve()
    moderation_dir = Path(sys.argv[2]).resolve()
    requests = sorted(moderation_dir.glob("moderation_*.json"))
    processed = []
    for path in requests:
        status, detail = apply_one(root, path)
        print(f"{path.name}: {status} - {detail}")
        processed.append((status, path))
    handled = ",".join(path.name for status, path in processed if status in ("applied", "invalid", "missing", "stale"))
    print(f"PROCESSED={handled}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
