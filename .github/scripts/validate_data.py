"""校验 yourschool 派生数据一致性（仅用 Python 标准库）。

检查项：
  1. full_index / simple_index / with_comment_index 的课程 sqid 唯一
  2. 不存在同名多 tid（规范化课程名 + 规范化教师名）
  3. teachers/*.json 与 simple_index.teachers 一一对应（无孤儿、无缺失）
  4. with_comment_index 与 full_index 的课程元信息一致
  5. teachers/*.json 的关联课程与 full_index / 点评文件统计一致
  6. sqid_to_kch / kch_to_sqid 互逆一致
  7. 若存在 teacher_jsh，其 tid 有效且与教师文件 jsh 一致

用法：python validate_data.py [data_dir]
"""

import json
import re
import sys
import unicodedata
from collections import defaultdict
from pathlib import Path

DATA_DIR = Path(sys.argv[1] if len(sys.argv) > 1 else "./data")
COURSE_KEY = re.compile(r"^(\d+)\.json$")
TEACHER_KEY = re.compile(r"^(\d+)\.json$")


def load(path, default=None):
    if not path.exists():
        return default
    with path.open(encoding="utf-8") as file:
        return json.load(file)


def norm(s):
    return re.sub(r"\s+", "", unicodedata.normalize("NFC", str(s or ""))).casefold()


def stats(sqid):
    data = load(DATA_DIR / "courses" / f"{sqid}.json", {"results": []})
    reviews = data.get("results", [])
    ratings = [r["rating"] for r in reviews if type(r.get("rating")) in (int, float) and 1 <= r["rating"] <= 5]
    avg = sum(ratings) / len(ratings) if ratings else 0
    avg = int(avg) if float(avg).is_integer() else avg
    return len(reviews), avg


def main():
    errors = []
    full = load(DATA_DIR / "full_index.json", {})
    simple = load(DATA_DIR / "simple_index.json", {})
    with_comment = load(DATA_DIR / "with_comment_index.json", {})
    full_courses = full.get("courses", {})
    simple_courses = simple.get("courses", {})
    simple_teachers = simple.get("teachers", {})
    with_courses = with_comment.get("courses", {})

    # 1. sqid 唯一 & 课程键唯一
    by_sqid = {}
    name_groups = defaultdict(set)
    for name, info in full_courses.items():
        if not isinstance(info, dict):
            errors.append(f"full_index 课程 {name} 不是对象")
            continue
        sqid = int(info["sqid"])
        if sqid in by_sqid:
            errors.append(f"full_index sqid {sqid} 重复：{by_sqid[sqid]} / {name}")
        by_sqid[sqid] = (name, info)
        name_groups[(norm(info.get("kcm")), norm(info.get("jsm")))].add(int(info.get("tid", 0)))
    for key, tids in name_groups.items():
        if len(tids) > 1:
            errors.append(f"同名多 tid：{key} -> {sorted(tids)}")

    seen = set()
    for name, sqid in simple_courses.items():
        sqid = int(sqid)
        if sqid in seen:
            errors.append(f"simple_index sqid {sqid} 重复")
        seen.add(sqid)
        if sqid not in by_sqid:
            errors.append(f"simple_index 课程 {name} (sqid={sqid}) 不在 full_index")
    seen = set()
    for name, entry in with_courses.items():
        if not isinstance(entry, dict) or "sqid" not in entry:
            errors.append(f"with_comment_index 课程 {name} 格式无效")
            continue
        sqid = int(entry["sqid"])
        if sqid in seen:
            errors.append(f"with_comment_index sqid {sqid} 重复")
        seen.add(sqid)
        if sqid in by_sqid:
            a = by_sqid[sqid][1]
            for field in ("kcm", "jsm", "tid", "kkdw"):
                if a.get(field) != entry.get(field):
                    errors.append(f"with_comment_index {name} {field} 与 full_index 不一致")
        else:
            errors.append(f"with_comment_index 课程 {name} (sqid={sqid}) 不在 full_index")
        count, avg = stats(sqid)
        if entry.get("count") != count or entry.get("avg") != avg:
            errors.append(f"with_comment_index {name} count/avg 与点评文件不一致")

    # 2. 教师文件一一对应
    files = {}
    for path in (DATA_DIR / "teachers").glob("*.json"):
        match = TEACHER_KEY.fullmatch(path.name)
        if not match:
            continue
        tid = int(match.group(1))
        data = load(path, {})
        if not isinstance(data, dict) or not isinstance(data.get("related_courses"), list):
            errors.append(f"教师文件 {path.name} 格式无效")
            continue
        files[tid] = data
    indexed_tids = {int(tid) for tid in simple_teachers.values()}
    for tid in sorted(indexed_tids - files.keys()):
        errors.append(f"simple_index 引用的教师文件缺失：{tid}.json")
    for tid in sorted(files.keys() - indexed_tids):
        errors.append(f"孤儿教师文件：{tid}.json")
    for tid, info in files.items():
        for entry in info.get("related_courses", []):
            sqid = int(entry["id"])
            if sqid not in by_sqid:
                errors.append(f"教师 {tid} 关联课程 {sqid} 不在 full_index")
                continue
            if by_sqid[sqid][1].get("tid") != tid:
                errors.append(f"教师 {tid} 关联课程 {sqid} 的 tid 与 full_index 不一致")
            count, avg = stats(sqid)
            if entry.get("count") != count or entry.get("avg") != avg:
                errors.append(f"教师 {tid} 关联课程 {sqid} 的 count/avg 与点评文件不一致")

    # 3. 课程号映射互逆
    s2k = load(DATA_DIR / "sqid_to_kch.json", {})
    k2s = load(DATA_DIR / "kch_to_sqid.json", {})
    for sqid, kchs in s2k.items():
        for kch in kchs:
            mapped = [str(x) for x in (k2s.get(str(kch)) or [])]
            if str(sqid) not in mapped:
                errors.append(f"sqid_to_kch {sqid}->{kch} 与 kch_to_sqid 不一致")
    for kch, sqids in k2s.items():
        for sqid in sqids:
            if str(kch) not in s2k.get(str(sqid), []):
                errors.append(f"kch_to_sqid {kch}->{sqid} 与 sqid_to_kch 不一致")

    # 4. manifest 汇总
    manifest = load(DATA_DIR / "manifest.json", {})
    if isinstance(manifest, dict) and manifest.get("total_courses") != len(full_courses):
        errors.append(f"manifest.total_courses={manifest.get('total_courses')} 与 full_index 课程数 {len(full_courses)} 不一致")

    # 5. teacher_jsh（若存在）
    for jsh, tid in simple.get("teacher_jsh", {}).items():
        tid = int(tid)
        if tid not in files:
            errors.append(f"teacher_jsh {jsh} 指向不存在的教师 {tid}")
        elif str(files[tid].get("jsh", "") or "").strip() not in ("", str(jsh)):
            errors.append(f"teacher_jsh {jsh} 与教师文件 {tid}.json 的 jsh 冲突")

    print(f"课程: {len(full_courses)}；教师: {len(files)}；teacher_jsh: {len(simple.get('teacher_jsh', {}))}")
    if errors:
        print(f"发现 {len(errors)} 处不一致：")
        for error in errors[:50]:
            print("  -", error)
        if len(errors) > 50:
            print(f"  ... 另有 {len(errors) - 50} 处")
        return 1
    print("✅ 数据一致性校验通过（0 重复 / 0 孤儿 / 索引一致）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
