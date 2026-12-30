"""从网络学堂原始课程数据回填教师工号映射（simple_index.teacher_jsh）。

用法：
    python backfill_teacher_jsh.py [raw_json] [--apply]

默认读取 ./data/learn/courses_2026-2027-1.json（{"object": {"aaData": [...]}}）。
网络学堂原始记录的工号字段是 jsh（兼容 teacher_jsh），按规范化教师名聚合：
  - 一个姓名只对应一个工号：可安全回填到 simple_index["teacher_jsh"] 与 teachers/{tid}.json["jsh"]
  - 一个姓名对应多个工号（同名不同人）：只报告冲突，不自动拆分，避免误合并或误拆分
不带 --apply 时只做校验与报告，不修改任何文件。
"""

import json
import os
import sys
from collections import defaultdict

import normalize

DEFAULT_RAW = "./data/learn/courses_2026-2027-1.json"
SIMPLE_INDEX = "./data/simple_index.json"
TEACHERS_DIR = "./data/teachers"


def load_json(path):
    with open(path, "r", encoding="utf-8") as file:
        return json.load(file)


def write_json(path, data, indent=4):
    raw = open(path, "rb").read() if os.path.exists(path) else b""
    trailing = b"\n" if raw.endswith(b"\n") else b""
    with open(path, "w", encoding="utf-8", newline="\n") as file:
        json.dump(data, file, ensure_ascii=False, indent=indent)
        if trailing:
            file.write("\n")


def main(argv):
    args = [a for a in argv[1:] if a != "--apply"]
    apply = "--apply" in argv[1:]
    raw_path = args[0] if args else DEFAULT_RAW
    if not os.path.exists(raw_path):
        print(f"未找到原始课程文件：{raw_path}")
        print("请先配置 Cookie 并运行 python data/process_data/fetch_learn.py 一键拉取。")
        return 2

    raw = load_json(raw_path)
    rows = raw.get("object", {}).get("aaData", []) if isinstance(raw, dict) else []
    if not isinstance(rows, list):
        print("原始文件格式无效：缺少 object.aaData 数组")
        return 2

    name_to_jshs = defaultdict(set)
    for item in rows:
        if not isinstance(item, dict):
            continue
        name = normalize.teacher_key(normalize.jsm(item.get("jsmc", "")))
        jsh = str(item.get("teacher_jsh") or item.get("jsh") or "").strip()
        if name and jsh:
            name_to_jshs[name].add(jsh)

    simple = load_json(SIMPLE_INDEX)
    teacher_index = simple.get("teachers", {})
    tid_to_name = {int(tid): name for name, tid in teacher_index.items()}
    lookup = {normalize.teacher_key(name): (name, int(tid)) for name, tid in teacher_index.items()}
    teacher_jsh_map = {str(k): int(v) for k, v in simple.get("teacher_jsh", {}).items()}
    tid_to_jsh = {str(tid): jsh for jsh, tid in teacher_jsh_map.items()}

    unique, conflicts, missing_teacher = [], [], []
    for key, jshs in sorted(name_to_jshs.items()):
        if len(jshs) > 1:
            conflicts.append((key, sorted(jshs)))
            continue
        jsh = next(iter(jshs))
        matched = lookup.get(key)
        if not matched:
            missing_teacher.append((key, jsh))
            continue
        name, tid = matched
        existing_file_jsh = ""
        teacher_file = os.path.join(TEACHERS_DIR, f"{tid}.json")
        if os.path.exists(teacher_file):
            existing_file_jsh = str(load_json(teacher_file).get("jsh", "") or "").strip()
        existing = tid_to_jsh.get(str(tid)) or existing_file_jsh
        if existing and existing != jsh:
            conflicts.append((f"{key}(tid={tid}, 已绑 {existing})", [jsh]))
            continue
        unique.append((name, tid, jsh))

    print(f"原始记录: {len(rows)} 条；含工号的教师名: {len(name_to_jshs)} 个")
    print(f"可回填（唯一工号）: {len(unique)}；冲突: {len(conflicts)}；索引中无对应教师: {len(missing_teacher)}")
    if conflicts:
        print("\n同名不同工号（需人工确认，不自动拆分）:")
        for name, jshs in conflicts[:30]:
            print(f"  {name}: {', '.join(jshs)}")
        if len(conflicts) > 30:
            print(f"  ... 另有 {len(conflicts) - 30} 组")
    if missing_teacher:
        print("\n原始文件有工号但 simple_index 中无该教师:")
        for name, jsh in missing_teacher[:20]:
            print(f"  {name}: {jsh}")

    report_path = os.path.join(os.path.dirname(__file__), "teacher_jsh_conflicts.json")
    write_json(report_path, {
        "source": raw_path,
        "unique_count": len(unique),
        "conflicts": [{"teacher": name, "jshs": jshs} for name, jshs in conflicts],
        "missing_teacher": [{"teacher": name, "jsh": jsh} for name, jsh in missing_teacher],
    }, indent=2)
    print(f"冲突清单已写入 {report_path}")

    if not apply:
        print("\n[dry-run] 未修改索引；加 --apply 执行回填。")
        return 0

    changed = 0
    for name, tid, jsh in unique:
        teacher_file = os.path.join(TEACHERS_DIR, f"{tid}.json")
        if os.path.exists(teacher_file):
            info = load_json(teacher_file)
            if not info.get("jsh"):
                info["jsh"] = jsh
                write_json(teacher_file, info)
                changed += 1
        teacher_jsh_map[jsh] = tid
        tid_to_jsh[str(tid)] = jsh

    if teacher_jsh_map:
        simple["teacher_jsh"] = {
            jsh: tid for jsh, tid in sorted(teacher_jsh_map.items(), key=lambda kv: (kv[1], kv[0]))
        }
    write_json(SIMPLE_INDEX, simple)
    print(f"\n[applied] 回填 {len(teacher_jsh_map)} 条工号映射，更新 {changed} 个教师文件。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
