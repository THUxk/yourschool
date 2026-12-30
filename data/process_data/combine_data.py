'''
从网络学堂获取最新数据后更新数据库
'''

import os
import json
import time
import re
import normalize

new_index = {}
courses_new = {}
teachers_new = {}
# no_comment_courses = True


with open("./data/full_index.json", 'r', encoding='utf-8') as f:
    origin_index = json.load(f)

new_course_id = max(
    (int(course["sqid"]) for course in origin_index["courses"].values()),
    default=0,
) + 1

with open("./data/simple_index.json", 'r', encoding='utf-8') as f:
    simple_index = json.load(f)
teacher_index = simple_index["teachers"]

# jsh（教师工号）-> tid / tid -> jsh / tid -> 姓名，用于区分同名不同人
teacher_jsh_map = {
    str(k): int(v) for k, v in simple_index.get("teacher_jsh", {}).items()
}
tid_to_jsh = {str(tid): jsh for jsh, tid in teacher_jsh_map.items()}
tid_to_name = {int(tid): name for name, tid in teacher_index.items()}

# 教师名 -> (规范显示名, tid) 的模糊匹配表，避免空格/大小写/HTML 实体差异导致重复建教师
teacher_lookup = {
    normalize.teacher_key(name): (name, tid)
    for name, tid in teacher_index.items()
}
# 已有 (规范化课程名, 规范化教师名) 集合，避免重复录入同名课程
existing_course_keys = {
    (normalize.kcm(info["kcm"]), normalize.teacher_key(info["jsm"]))
    for info in origin_index["courses"].values()
    if isinstance(info, dict)
}

# 新教师 tid 从现有最大 tid 之后分配，避免覆盖已有 teacher 文件
existing_tids = [int(v) for v in teacher_index.values()]
existing_tids += [int(v) for v in teacher_jsh_map.values()]
existing_tids += [
    int(fn[:-5])
    for fn in os.listdir("./data/teachers")
    if fn.endswith(".json") and fn[:-5].isdigit()
]
existing_tids += [
    int(info["tid"])
    for info in origin_index["courses"].values()
    if isinstance(info, dict) and str(info.get("tid", "")).isdigit()
]
new_teacher_id = max(existing_tids, default=-1) + 1

# # 对索引中的键名做括号规范化，便于后续匹配
# index = {}
# for section in ['teachers', 'courses']:
#     index[section] = {normalize_parens(k): v for k, v in raw_index[section].items()} if section in raw_index else {}

def combine_data(item: dict):
    global new_course_id, new_teacher_id

    course_name = normalize.kcm(item['kcm']) # 课程名称
    # kch = item['kch']
    raw_teacher_name = normalize.jsm(item['jsmc']) # 教师姓名
    teacher_key = normalize.teacher_key(raw_teacher_name)
    # 网络学堂原始数据的教师工号字段为 teacher_jsh，兼容旧字段 jsh
    jsh = str(item.get('teacher_jsh') or item.get('jsh') or '').strip() # 教师工号

    teacher_name, tid = raw_teacher_name, None
    if jsh and jsh in teacher_jsh_map:
        # 工号已登记：直接对应到教师
        tid = teacher_jsh_map[jsh]
        teacher_name = tid_to_name.get(tid, raw_teacher_name)
    elif teacher_key in teacher_lookup:
        cand_name, cand_tid = teacher_lookup[teacher_key]
        if jsh:
            existing_jsh = tid_to_jsh.get(str(cand_tid))
            if existing_jsh and existing_jsh != jsh:
                # 同名不同工号：视为另一位教师，后续分配新 tid
                teacher_name, tid = raw_teacher_name, None
            else:
                teacher_name, tid = cand_name, cand_tid
        else:
            teacher_name, tid = cand_name, cand_tid

    # xnxq = item['xnxq'] # 学年学期
    # semester_offered = []
    kkdw = item['kkdw'] # 开课单位

    # 查找特定课程是否已被处理
    full_name = f"{course_name}({teacher_name})"
    if full_name in courses_new:
        return

    # 查找该课程在选课社区中是否已存在（同时兼容教师名格式差异）
    course_key = (course_name, teacher_key)
    if full_name in origin_index["courses"] or course_key in existing_course_keys:
        return
    else:
        yourschool_id = new_course_id
        new_course_id += 1
        print(f"New course found: {full_name}, assigned new id: {yourschool_id}")

    # 查找教师在选课社区中的id
    teacher_info = None
    if tid is not None:
        with open(f"./data/teachers/{tid}.json", "r", encoding="utf-8") as f:
            teacher_info = json.load(f)
        if jsh:
            file_jsh = str(teacher_info.get("jsh", "") or '').strip()
            if file_jsh and file_jsh != jsh:
                # teacher 文件已绑定其他工号，视为同名不同人，改走新建分支
                tid = None
                teacher_info = None
            elif not file_jsh:
                # 首次把教师工号绑定到该教师
                teacher_info["jsh"] = jsh
                teacher_jsh_map[jsh] = tid
                tid_to_jsh[str(tid)] = jsh

    if tid is not None:
        # 如果教师已存在，添加新课程的信息
        teacher_info["related_courses"].append({
            "id": yourschool_id,
            "code": "",
            "name": course_name,
            "avg": 0.0,
            "count": 0
        })
        with open(f"./data/teachers/{tid}.json", "w", encoding="utf-8") as f:
            json.dump(teacher_info, f, ensure_ascii=False, indent=4)

    else:
        # 如果教师不存在，创建新的教师信息
        tid = new_teacher_id
        new_teacher_id += 1
        teachers_new[teacher_name] = tid
        teacher_lookup[teacher_key] = (teacher_name, tid)
        teacher_index[teacher_name] = tid
        tid_to_name[tid] = teacher_name
        if jsh:
            teacher_jsh_map[jsh] = tid
            tid_to_jsh[str(tid)] = jsh
        print(f"New teacher found: {teacher_name}, assigned new id: {tid}")
        with open(f"./data/teachers/{tid}.json", "w", encoding="utf-8") as f:
            teacher_info = {
                "tid": str(tid),
                "name": teacher_name,
                "related_courses": [{
                    "id": yourschool_id,
                    "code": "",
                    "name": course_name,
                    "avg": 0.0,
                    "count": 0
                }]
            }
            if jsh:
                teacher_info["jsh"] = jsh
            json.dump(teacher_info, f, ensure_ascii=False, indent=4)

    # # 获取评分
    # path = f'./data/courses/{yourschool_id}.json'
    # if os.path.exists(path):
    #     with open(path, 'r', encoding='utf-8') as f:
    #         comment_data = json.load(f)
    #     count = comment_data.get("count", 0)
    #     avg = sum(map(lambda x: x.get("rating", 0), comment_data.get("results", []))) / count if count > 0 else 0.0
    # else:
    #     count = 0
    #     avg = 0.0

        
    course_data = {
        "kcm": course_name,
        # "kch": [kch],
        "sqid": yourschool_id,
        "jsm": teacher_name,
        # "jsh": jsh,
        "tid": tid,
        "kkdw": kkdw,
        # "xnxq": [xnxq],
        # "count": count,
        # "avg": avg
    }
    courses_new[full_name] = course_data
    existing_course_keys.add(course_key)



def main():
    with open("./data/learn/courses_2026-2027-1.json", 'r', encoding='utf-8') as f:
        # 打开从网络学堂获取到数据
        learn_courses = json.load(f)["object"]["aaData"]
    for item in learn_courses:
        try:
            combine_data(item)
        except Exception as e:
            print(f"Error processing item: {item}, error: {e}")
    
    # if not no_comment_courses:
    #     courses_with_comments = {name: data for name, data in courses_new.items() if data["count"] > 0}                

    # data = {
    #     "courses": courses_with_comments if not no_comment_courses else courses_new,
        # "teachers": teachers_new
    # }
    with open("./data/simple_index.json", 'r', encoding='utf-8') as f:
        data = json.load(f)
    # 将新课程、新教师信息写入精简索引
    data["teachers"].update(teachers_new)
    data["courses"].update({name: info["sqid"] for name, info in courses_new.items()})
    if teacher_jsh_map:
        data["teacher_jsh"] = {
            jsh: tid for jsh, tid in sorted(teacher_jsh_map.items(), key=lambda kv: str(kv[1]))
        }
    with open("./data/simple_index.json", 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=4)

    with open(f"./data/log_{time.strftime('%Y-%m-%d_%H-%M-%S')}.json", 'w', encoding='utf-8') as f:
        # 记录本次运行中新发现的课程和教师信息
        json.dump({"courses": list(courses_new.keys()), "teachers": list(teachers_new.keys())}, f, ensure_ascii=False, indent=4)

    with open("./data/full_index.json", 'r', encoding='utf-8') as f:
        data = json.load(f)
    # 将新课程信息写入完整索引
    # with open("./data/with_comment_index.json", 'w', encoding='utf-8') as f:
    data["courses"].update(courses_new)
    with open("./data/full_index.json", 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=4)

if __name__ == "__main__":
    start_time = time.time()
    main()
    end_time = time.time()
    print(f"Data combined in {end_time - start_time:.2f} seconds")
