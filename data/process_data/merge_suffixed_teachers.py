"""合并带工号后缀的同名教师，恢复纯姓名展示（教师工号属于隐私，不写入姓名）。

背景：
  此前按工号拆分同名教师时，非主工号使用了 `姓名(工号)` 作为显示名。
  工号属于教师隐私，且索引键 `课程名(教师名)` / `simple_index.teachers`
  要求同一姓名唯一对应一个 tid，因此将同名身份合并回纯姓名主 tid，
  仅保留主工号的内部映射，不再在展示名中附带任何工号。

策略：
  1. 扫描 `teachers/*.json`，找出姓名匹配 `姓名(数字工号)` 的身份；
  2. 对每个去后缀后的姓名，选纯姓名同名教师为主 tid（若无则选 tid 最小者）；
  3. 合并副 tid 的 related_courses 到主 tid（按 sqid 去重，统计以点评文件为准）；
  4. 同步 full_index / simple_index / with_comment_index / reviews_latest，
     删除副 tid 教师文件及指向副 tid 的 teacher_jsh 条目；
  5. 幂等：再次运行不产生任何改动。

用法：
  python data/process_data/merge_suffixed_teachers.py            # 预览
  python data/process_data/merge_suffixed_teachers.py --apply    # 写入
"""

import collections
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = ROOT
SUFFIX = re.compile(r"^(.*)\((\d{6,})\)$")


def load(path, default=None):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def write(path, data, indent=2):
    raw = open(path, "rb").read() if os.path.exists(path) else b""
    trailing = raw.endswith(b"\n")
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(data, f, ensure_ascii=False, indent=indent)
        if trailing:
            f.write("\n")


def review_stats(sqid):
    path = os.path.join(DATA, "courses", f"{sqid}.json")
    if not os.path.exists(path):
        return 0, 0.0
    data = load(path, {"results": []})
    reviews = data.get("results", [])
    ratings = [r["rating"] for r in reviews
               if type(r.get("rating")) in (int, float) and 1 <= r["rating"] <= 5]
    avg = sum(ratings) / len(ratings) if ratings else 0
    avg = int(avg) if float(avg).is_integer() else avg
    return len(reviews), avg


def main():
    apply = "--apply" in sys.argv
    teachers_dir = os.path.join(DATA, "teachers")
    files = {}
    for fname in sorted(os.listdir(teachers_dir)):
        if fname.endswith(".json") and fname[:-5].isdigit():
            files[int(fname[:-5])] = load(os.path.join(teachers_dir, fname))

    suffixed = {tid: SUFFIX.match(d.get("name", "")) for tid, d in files.items()
                if SUFFIX.match(d.get("name", ""))}
    if not suffixed:
        print("没有带工号后缀的教师姓名，无需处理。")
        return 0

    plain_by_name = collections.defaultdict(list)
    for tid, d in files.items():
        if tid not in suffixed:
            plain_by_name[d["name"]].append(tid)

    # base_name -> 主 tid：优先纯姓名同名教师，否则取 tid 最小者
    base_tid = {}
    for tid, m in suffixed.items():
        base = m.group(1)
        if plain_by_name.get(base):
            base_tid[base] = min(plain_by_name[base])
        elif base not in base_tid:
            base_tid[base] = tid
    for tid, m in suffixed.items():
        assert base_tid[m.group(1)] != tid, ("无法确定主 tid", tid, m.group(1))
    assert len(set(base_tid.values())) == len(base_tid), "主 tid 冲突"

    merge_map = {tid: base_tid[m.group(1)] for tid, m in suffixed.items()}
    removed = set(merge_map)

    full = load(os.path.join(DATA, "full_index.json"))
    simple = load(os.path.join(DATA, "simple_index.json"))
    wci = load(os.path.join(DATA, "with_comment_index.json"))
    reviews_latest = load(os.path.join(DATA, "reviews_latest.json"))

    # 1. full_index：去后缀、重映射 tid、重建课程键
    new_full = {}
    by_sqid = {}
    for old_key, info in full["courses"].items():
        ni = dict(info)
        name = SUFFIX.sub(r"\1", str(ni["jsm"]))
        ni["jsm"] = name
        ni["tid"] = merge_map.get(int(ni["tid"]), int(ni["tid"]))
        new_key = f"{ni['kcm']}({name})"
        assert new_key not in new_full, ("课程键冲突", new_key, old_key)
        new_full[new_key] = ni
        by_sqid[int(ni["sqid"])] = ni

    # 2. 合并教师文件 related_courses
    merged_related = collections.defaultdict(dict)
    for tid, d in files.items():
        if tid in removed:
            continue
        for r in d.get("related_courses", []):
            merged_related[tid][int(r["id"])] = dict(r)
    for tid, d in files.items():
        if tid not in removed:
            continue
        dest = merge_map[tid]
        for r in d.get("related_courses", []):
            sid = int(r["id"])
            prev = merged_related[dest].get(sid)
            if prev is None:
                merged_related[dest][sid] = dict(r)
            else:
                if not prev.get("code") and r.get("code"):
                    prev["code"] = r.get("code")
                if (r.get("count") or 0) > (prev.get("count") or 0):
                    prev["avg"] = r.get("avg", 0.0)
                    prev["count"] = r.get("count", 0)
    # 以点评文件与 full_index 校准每条关联课程
    new_teacher_files = {}
    for tid, d in files.items():
        if tid in removed:
            continue
        nd = dict(d)
        nd["name"] = SUFFIX.sub(r"\1", str(nd["name"]))
        related = []
        for sid, rec in sorted(merged_related[tid].items()):
            info = by_sqid.get(sid)
            if info is None or int(info["tid"]) != tid:
                continue
            count, avg = review_stats(sid)
            related.append({
                "id": sid,
                "code": rec.get("code", ""),
                "name": info["kcm"],
                "avg": avg,
                "count": count,
            })
        # 保留原教师文件中已有条目的顺序与名称写法，仅追加合并进来的课程
        old_by_id = {int(r["id"]): r for r in d.get("related_courses", [])}
        final_by_id = {r["id"]: r for r in related}
        ordered = [old_by_id[sid] for sid in old_by_id if sid in final_by_id]
        ordered += [final_by_id[sid] for sid in sorted(set(final_by_id) - set(old_by_id))]
        nd["related_courses"] = ordered
        new_teacher_files[tid] = nd

    # 3. simple_index：teachers 纯姓名、courses 键同步、teacher_jsh 去掉副 tid 映射
    new_teachers = {}
    for tid, d in new_teacher_files.items():
        assert d["name"] not in new_teachers, ("纯姓名教师重名", d["name"], tid, new_teachers[d["name"]])
        new_teachers[d["name"]] = tid
    new_simple = dict(simple)
    new_simple["teachers"] = {name: tid for name, tid in sorted(new_teachers.items(), key=lambda kv: kv[1])}
    new_simple["courses"] = {key: int(info["sqid"]) for key, info in new_full.items()}
    if "teacher_jsh" in simple:
        new_simple["teacher_jsh"] = {
            jsh: int(tid) for jsh, tid in simple["teacher_jsh"].items()
            if int(tid) not in removed
        }

    # 4. with_comment_index
    new_wci = {}
    for old_key, info in wci["courses"].items():
        sid = int(info["sqid"])
        ni = dict(info)
        if sid in by_sqid:
            ni["jsm"] = by_sqid[sid]["jsm"]
            ni["tid"] = by_sqid[sid]["tid"]
            nk = f"{ni['kcm']}({ni['jsm']})"
        else:
            nk = old_key
        assert nk not in new_wci, ("wci 键冲突", nk, old_key)
        new_wci[nk] = ni

    # 5. reviews_latest
    new_latest = []
    for item in reviews_latest:
        it = dict(item)
        sid = int(it.get("course", {}).get("id", -1))
        if sid in by_sqid:
            it["_course_teacher"] = by_sqid[sid]["jsm"]
        new_latest.append(it)

    print(f"带工号后缀身份: {len(suffixed)}；合并到主 tid: {len(set(merge_map.values()))}；"
          f"删除教师文件: {len(removed)}")
    print(f"教师文件: {len(files)} -> {len(new_teacher_files)}；"
          f"teacher_jsh: {len(simple.get('teacher_jsh', {}))} -> {len(new_simple.get('teacher_jsh', {}))}")
    print(f"full_index 课程: {len(full['courses'])} -> {len(new_full)}；"
          f"with_comment_index: {len(wci['courses'])} -> {len(new_wci)}")

    if not apply:
        print("\n[dry-run] 未修改任何文件；加 --apply 执行合并。")
        return 0

    for tid in removed:
        os.remove(os.path.join(teachers_dir, f"{tid}.json"))
    changed_files = 0
    for tid, data in new_teacher_files.items():
        path = os.path.join(teachers_dir, f"{tid}.json")
        old_raw = open(path, "rb").read()
        old = json.loads(old_raw.decode("utf-8"))
        if old == data:
            continue
        indent = 4 if b'\n    "tid"' in old_raw else 2
        trailing = old_raw.endswith(b"\n")
        text = json.dumps(data, ensure_ascii=False, indent=indent) + ("\n" if trailing else "")
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        changed_files += 1
    print(f"实际修改教师文件: {changed_files}")
    write(os.path.join(DATA, "full_index.json"), {"courses": new_full}, indent=2)
    write(os.path.join(DATA, "simple_index.json"), new_simple, indent=4)
    write(os.path.join(DATA, "with_comment_index.json"), {"courses": new_wci}, indent=2)
    write(os.path.join(DATA, "reviews_latest.json"), new_latest, indent=2)
    print("\n[applied] 已完成合并，教师姓名均不包含工号。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
