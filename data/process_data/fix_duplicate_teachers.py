"""
修复 teacher / course 对应关系中的重复与不一致问题。

背景:
  - combine_data.py 生成的 teacher 文件把姓名做了不同规范化(去空格/大小写/HTML 实体差异)，
    以及同一个新增教师在本次运行中被重复分配 tid，导致同名教师存在多个 teacher 文件。
  - full_index.json 中同一门课(规范化后同名教师 + 同名课程)存在两条不同 sqid 的记录。
  - simple_index.json / teacher 文件 / full_index.json 之间的 tid 与课程列表不一致。

该脚本做如下修复(默认仅打印计划，不写文件):
  1. 以规范化姓名(去除空白、HTML 实体解码、Unicode NFC、忽略大小写)合并重复教师，
     保留 full_index 中实际使用的最小 tid 作为 canonical tid。
  2. 同一教师 + 同一课程名的重复课程只保留一条，优先保留有评论/在 sqid_to_kch 中的记录，
     随后是较小 sqid；被丢弃 sqid 的 kch 映射重定向到保留 sqid。
  3. 重写 canonical teacher 文件的 related_courses 与 full_index 的 jsm/tid/key。
  4. 重建 simple_index.json 的 teachers / courses 映射。
  5. (可选 --delete-orphans) 删除合并后未被引用的重复 teacher 文件。

用法:
  python data/process_data/fix_duplicate_teachers.py              # 预览
  python data/process_data/fix_duplicate_teachers.py --apply      # 写入
  python data/process_data/fix_duplicate_teachers.py --apply --delete-orphans
"""

import collections
import html
import json
import os
import re
import sys
import unicodedata

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FULL_INDEX = os.path.join(ROOT, "full_index.json")
SIMPLE_INDEX = os.path.join(ROOT, "simple_index.json")
WITH_COMMENT = os.path.join(ROOT, "with_comment_index.json")
S2K_PATH = os.path.join(ROOT, "sqid_to_kch.json")
K2S_PATH = os.path.join(ROOT, "kch_to_sqid.json")
MANIFEST_PATH = os.path.join(ROOT, "manifest.json")
TEACHERS_DIR = os.path.join(ROOT, "teachers")
COURSES_DIR = os.path.join(ROOT, "courses")


def teacher_key(name: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFC", html.unescape(name or ""))).casefold()


def course_key(name: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFC", html.unescape(name or "")))


def load_json(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def write_json(path, data, indent=2):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=indent)


def main():
    apply = "--apply" in sys.argv
    delete_orphans = "--delete-orphans" in sys.argv

    fi = load_json(FULL_INDEX)["courses"]
    si = load_json(SIMPLE_INDEX)
    wci = load_json(WITH_COMMENT)["courses"]
    s2k = load_json(S2K_PATH)
    k2s = load_json(K2S_PATH)

    files = {}
    for fname in os.listdir(TEACHERS_DIR):
        if fname.endswith(".json"):
            files[fname[:-5]] = load_json(os.path.join(TEACHERS_DIR, fname))

    reviewed = {int(f[:-5]) for f in os.listdir(COURSES_DIR) if f.endswith(".json")}
    reviewed |= {d["sqid"] for d in wci.values()}

    # 有 jsh（教师工号）时以工号作为身份，否则退回规范化姓名；避免把同名不同人合并
    def tid_identity(tid, fallback_name=""):
        d = files.get(str(tid))
        name = d["name"] if d else fallback_name
        jsh = str(d.get("jsh", "") or "").strip() if d else ""
        return f"jsh:{jsh}" if jsh else f"name:{teacher_key(name)}"

    fi_tids = collections.defaultdict(set)
    for d in fi.values():
        fi_tids[tid_identity(d["tid"], d["jsm"])].add(int(d["tid"]))

    groups = collections.defaultdict(list)
    for tid, d in files.items():
        groups[tid_identity(tid)].append(tid)

    canon_by_group = {}
    canon_name_by_group = {}
    for g, tids in fi_tids.items():
        c = min(tids)
        assert str(c) in files, (g, c)
        canon_by_group[g] = c
        canon_name_by_group[g] = files[str(c)]["name"]

    # 找出重复课程
    cg = collections.defaultdict(list)
    for key, d in fi.items():
        cg[(tid_identity(d["tid"], d["jsm"]), course_key(d["kcm"]))].append((key, d))

    dropped_keys = set()
    dropped_to_kept = {}
    for items in cg.values():
        if len(items) <= 1:
            continue
        items_sorted = sorted(
            items,
            key=lambda it: (
                1 if it[1]["sqid"] in reviewed else 0,
                1 if str(it[1]["sqid"]) in s2k else 0,
                -it[1]["sqid"],
            ),
            reverse=True,
        )
        keep = items_sorted[0]
        for old_key, old_d in items_sorted[1:]:
            dropped_keys.add(old_key)
            dropped_to_kept[old_d["sqid"]] = keep[1]["sqid"]

    newfi = {}
    for old_key, info in fi.items():
        if old_key in dropped_keys:
            continue
        g = tid_identity(info["tid"], info["jsm"])
        c = canon_by_group[g]
        cname = canon_name_by_group[g]
        nk = f"{info['kcm']}({cname})"
        ni = dict(info)
        ni["tid"] = c
        ni["jsm"] = cname
        assert nk not in newfi, ("course key collision", nk)
        newfi[nk] = ni

    # 合并 teacher 文件中的 related_courses 记录
    existing_records_by_group = collections.defaultdict(dict)
    for g, tids in groups.items():
        recs = existing_records_by_group[g]
        for tid in tids:
            for c in files[tid]["related_courses"]:
                cid = c["id"]
                prev = recs.get(cid)
                if prev is None:
                    recs[cid] = dict(c)
                else:
                    if not prev.get("code") and c.get("code"):
                        prev["code"] = c["code"]
                    if (c.get("count") or 0) > (prev.get("count") or 0):
                        prev["avg"] = c.get("avg", 0.0)
                        prev["count"] = c.get("count", 0)

    final_courses_by_tid = collections.defaultdict(list)
    for key, info in newfi.items():
        final_courses_by_tid[info["tid"]].append(info)

    teacher_updates = {}
    for g, tids in groups.items():
        if len(tids) <= 1:
            continue
        c = canon_by_group[g]
        cname = canon_name_by_group[g]
        recs = existing_records_by_group[g]
        related = []
        for info in final_courses_by_tid[c]:
            sid = info["sqid"]
            rec = recs.get(sid)
            if rec is None:
                rec = {"id": sid, "code": "", "name": info["kcm"], "avg": 0.0, "count": 0}
            else:
                rec = dict(rec)
                rec["name"] = info["kcm"]
            related.append({
                "id": rec["id"],
                "code": rec.get("code", ""),
                "name": rec["name"],
                "avg": rec.get("avg", 0.0),
                "count": rec.get("count", 0),
            })
        teacher_updates[c] = {
            "tid": str(c),
            "name": cname,
            "related_courses": related,
        }
        for tid in tids:
            jsh = str(files[tid].get("jsh", "") or "").strip()
            if jsh:
                teacher_updates[c]["jsh"] = jsh
                break

    used_tids = {str(d["tid"]) for d in newfi.values()}
    orphan_tids = sorted([t for t in files if t not in used_tids], key=int)
    orphan_with_courses = [t for t in orphan_tids if files[t]["related_courses"]]

    name_to_tid = {}
    name_collisions = 0
    for info in newfi.values():
        name = info["jsm"]
        if name in name_to_tid and name_to_tid[name] != info["tid"]:
            name_collisions += 1
            continue
        name_to_tid[name] = info["tid"]

    print(f"full_index: {len(fi)} -> {len(newfi)} entries "
          f"(dropped {len(dropped_keys)} duplicate courses)")
    print(f"duplicate teacher name groups: {sum(1 for ts in groups.values() if len(ts) > 1)}")
    print(f"canonical teacher files to rewrite: {len(teacher_updates)}")
    print(f"orphan teacher files: {len(orphan_tids)} "
          f"({len(orphan_with_courses)} still contain courses)")
    print(f"simple_index: teachers {len(name_to_tid)}, courses {len(newfi)} "
          f"(same-name different-jsh teachers: {name_collisions})")
    print(f"with_comment_index entries affected: "
          f"{sum(1 for d in wci.values() if d['tid'] != canon_by_group.get(tid_identity(d['tid'], d['jsm']), d['tid']))}")

    if not apply:
        print("\nDry run only. Re-run with --apply to write changes.")
        return

    for c, teacher_info in teacher_updates.items():
        write_json(os.path.join(TEACHERS_DIR, f"{c}.json"), teacher_info, indent=2)

    if delete_orphans:
        for tid in orphan_tids:
            os.remove(os.path.join(TEACHERS_DIR, f"{tid}.json"))

    si["teachers"] = {
        name: tid for name, tid in sorted(name_to_tid.items(), key=lambda kv: kv[1])
    }
    si["courses"] = {key: info["sqid"] for key, info in newfi.items()}

    # 同步 teacher_jsh 映射到 canonical tid，移除指向已删除文件的条目
    teacher_jsh_map = {
        str(k): int(v) for k, v in si.get("teacher_jsh", {}).items()
    }
    for tid, d in files.items():
        jsh = str(d.get("jsh", "") or "").strip()
        if jsh:
            teacher_jsh_map[jsh] = int(tid)
    orphan_to_canon = {}
    for g, tids in groups.items():
        c = canon_by_group.get(g)
        if c is not None:
            for t in tids:
                orphan_to_canon[t] = c
    new_teacher_jsh = {}
    for jsh, tid in teacher_jsh_map.items():
        t = str(tid)
        if t not in used_tids:
            if t in orphan_to_canon:
                t = str(orphan_to_canon[t])
            else:
                continue
        new_teacher_jsh[jsh] = int(t)
    if new_teacher_jsh:
        si["teacher_jsh"] = {
            jsh: tid for jsh, tid in sorted(new_teacher_jsh.items(), key=lambda kv: (kv[1], kv[0]))
        }
    else:
        si.pop("teacher_jsh", None)

    write_json(SIMPLE_INDEX, si, indent=4)

    # 重定向被丢弃 sqid 的课程号映射
    for old_sid, new_sid in dropped_to_kept.items():
        if old_sid == new_sid:
            continue
        if str(old_sid) in s2k:
            moved = s2k.pop(str(old_sid))
            cur = s2k.setdefault(str(new_sid), [])
            for k in moved:
                if k not in cur:
                    cur.append(k)
    for k, lst in list(k2s.items()):
        newlst = []
        for sid in lst:
            if sid in dropped_to_kept and dropped_to_kept[sid] != sid:
                sid = dropped_to_kept[sid]
            if sid not in newlst:
                newlst.append(sid)
        if newlst != lst:
            k2s[k] = newlst
    write_json(S2K_PATH, s2k, indent=4)
    write_json(K2S_PATH, k2s, indent=4)

    # 同一 teacher 的 wci 条目同步 canonical tid/jsm/key
    new_wci = {}
    for k, d in wci.items():
        g = tid_identity(d["tid"], d["jsm"])
        c = canon_by_group.get(g)
        if c is not None:
            cname = canon_name_by_group[g]
            nk = f"{d['kcm']}({cname})"
            if d["tid"] != c or d["jsm"] != cname or k != nk:
                d = dict(d)
                d["tid"] = c
                d["jsm"] = cname
                k = nk
        new_wci[k] = d
    write_json(WITH_COMMENT, {"courses": new_wci}, indent=2)

    write_json(FULL_INDEX, {"courses": newfi}, indent=2)

    if os.path.exists(MANIFEST_PATH):
        with open(MANIFEST_PATH, "r", encoding="utf-8") as f:
            manifest = json.load(f)
        if isinstance(manifest, dict) and manifest.get("total_courses") != len(newfi):
            manifest["total_courses"] = len(newfi)
            write_json(MANIFEST_PATH, manifest, indent=2)
    print("Applied.")


if __name__ == "__main__":
    main()
