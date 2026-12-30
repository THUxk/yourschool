'''
从网络学堂一键获取最新课程数据 -> ./data/learn/courses_2026-2027-1.json

用法：
  1. 把登录 learn.tsinghua.edu.cn 后的完整 Cookie 写入 ./data/learn/cookie.txt
     （该目录已在 .gitignore 中），或设置环境变量 LEARN_COOKIE；
     其中需含 XSRF-TOKEN，脚本会自动提取 _csrf。
  2. python data/process_data/fetch_learn.py
'''


import requests
import time
import json
import os
import re
import sys

import urllib3
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# 从环境变量 LEARN_COOKIE 或 ./data/learn/cookie.txt 读取会话 Cookie；
# 不再把会话凭据硬编码在仓库中。
def load_cookie():
    cookie = os.environ.get("LEARN_COOKIE", "").strip()
    if cookie:
        return cookie, "env:LEARN_COOKIE"
    path = os.path.join(os.path.dirname(__file__), "..", "learn", "cookie.txt")
    if os.path.isfile(path):
        cookie = open(path, "r", encoding="utf-8").read().strip()
        if cookie:
            return cookie, path
    return "", None

COOKIE, COOKIE_SOURCE = load_cookie()

headers = {
  "Host": "learn.tsinghua.edu.cn",
  "Connection": "keep-alive",
  "sec-ch-ua-platform": "\"Windows\"",
  "sec-ch-ua": "\"Chromium\";v=\"148\", \"Microsoft Edge\";v=\"148\", \"Not/A)Brand\";v=\"99\"",
  "sec-ch-ua-mobile": "?0",
  "X-Requested-With": "XMLHttpRequest",
  "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/148.0.0.0 Safari/537.36 Edg/148.0.0.0",
  "Accept": "application/json, text/javascript, */*; q=0.01",
  "DNT": "1",
  "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
  "Origin": "https://learn.tsinghua.edu.cn",
  "Sec-Fetch-Site": "same-origin",
  "Sec-Fetch-Mode": "cors",
  "Sec-Fetch-Dest": "empty",
  "Referer": "https://learn.tsinghua.edu.cn/f/wlxt/common/courseSearch",
  "Accept-Encoding": "gzip, deflate, br, zstd",
  "Accept-Language": "zh-CN,zh;q=0.9,en-US;q=0.8,en;q=0.7,en-GB;q=0.6",
  "Cookie": COOKIE
}

# CSRF 从 Cookie 中的 XSRF-TOKEN 自动提取，无需手工同步 _csrf。
_csrf_match = re.search(r"(?:^|;\s*)XSRF-TOKEN=([^;]+)", COOKIE)
csrf = _csrf_match.group(1) if _csrf_match else ""
url = f"https://learn.tsinghua.edu.cn/b/kc/v_wlkc_search/pageList?_csrf={csrf}&_csrf={csrf}"

# 请求体，将{'name': 'iDisplayLength', 'value': 215988}中的value改为显示的课程总数，可一次获取全部信息
# aoData = [{'name': 'sEcho', 'value': 1}, {'name': 'iColumns', 'value': 7}, {'name': 'sColumns', 'value': ',,,,,,'}, {'name': 'iDisplayStart', 'value': 0}, {'name': 'iDisplayLength', 'value': 209548}, {'name': 'mDataProp_0', 'value': 'kcm'}, {'name': 'bSortable_0', 'value': True}, {'name': 'mDataProp_1', 'value': 'jsmc'}, {'name': 'bSortable_1', 'value': True}, {'name': 'mDataProp_2', 'value': 'xnxq'}, {'name': 'bSortable_2', 'value': True}, {'name': 'mDataProp_3', 'value': 'kfyhlx'}, {'name': 'bSortable_3', 'value': True}, {'name': 'mDataProp_4', 'value': 'kkdw'}, {'name': 'bSortable_4', 'value': True}, {'name': 'mDataProp_5', 'value': 'xss'}, {'name': 'bSortable_5', 'value': True}, {'name': 'mDataProp_6', 'value': 'lls'}, {'name': 'bSortable_6', 'value': True}, {'name': 'iSortingCols', 'value': 0}]
aoData = [{'name': 'sEcho', 'value': 1}, {'name': 'iColumns', 'value': 7}, {'name': 'sColumns', 'value': ',,,,,,'}, {'name': 'iDisplayStart', 'value': 0}, {'name': 'iDisplayLength', 'value': 215988}, {'name': 'mDataProp_0', 'value': 'kcm'}, {'name': 'bSortable_0', 'value': True}, {'name': 'mDataProp_1', 'value': 'jsmc'}, {'name': 'bSortable_1', 'value': True}, {'name': 'mDataProp_2', 'value': 'xnxq'}, {'name': 'bSortable_2', 'value': True}, {'name': 'mDataProp_3', 'value': 'kfyhlx'}, {'name': 'bSortable_3', 'value': True}, {'name': 'mDataProp_4', 'value': 'kkdw'}, {'name': 'bSortable_4', 'value': True}, {'name': 'mDataProp_5', 'value': 'xss'}, {'name': 'bSortable_5', 'value': True}, {'name': 'mDataProp_6', 'value': 'lls'}, {'name': 'bSortable_6', 'value': True}, {'name': 'iSortingCols', 'value': 0}]

def fetch_course_data(page):
    # 获取指定页码的课程数据，page从1开始。原本计划遍历页码获取，但发现通过修改请求体中每页显示的数量可以一页获取全部课程数据，因此正确修改请求体后只需调用一次传入1即可。
    cache_data = aoData.copy()
    cache_data[3]['value'] = (page - 1) * 100 
    data = {"aoData": json.dumps(cache_data, separators=(",", ":"))}
    try:
        response = requests.post(url, headers=headers, data=data, verify=False)
        response.raise_for_status()
        return response.json()
    except (requests.RequestException, ValueError) as e:
        print(f"Error fetching course data for page {page}: {e}", file=sys.stderr)
        return None

if __name__ == "__main__":
    if not COOKIE:
        print(
            "未找到网络学堂 Cookie：请设置环境变量 LEARN_COOKIE，"
            "或把完整 Cookie（含 XSRF-TOKEN）写入 ./data/learn/cookie.txt。",
            file=sys.stderr,
        )
        raise SystemExit(2)
    payload = fetch_course_data(1)
    rows = payload.get("object", {}).get("aaData", []) if isinstance(payload, dict) else None
    if not isinstance(rows, list) or not rows:
        print(
            "拉取失败：响应不是课程数据（会话 Cookie/CSRF 可能已过期）。\n"
            "请更新环境变量 LEARN_COOKIE 或 ./data/learn/cookie.txt 后重试；原有文件未被覆盖。",
            file=sys.stderr,
        )
        raise SystemExit(1)

    out_dir = "./data/learn"
    os.makedirs(out_dir, exist_ok=True)
    out_path = os.path.join(out_dir, "courses_2026-2027-1.json")
    tmp_path = out_path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=4)
    os.replace(tmp_path, out_path)
    with_jsh = sum(1 for item in rows if isinstance(item, dict) and (item.get("jsh") or item.get("teacher_jsh")))
    print(f"Cookie 来源: {COOKIE_SOURCE}")
    print(f"已保存 {out_path}：{len(rows)} 条记录，含 teacher_jsh 的 {with_jsh} 条")
    print("样本字段:", ", ".join(sorted(rows[0].keys())) if isinstance(rows[0], dict) else "(非对象)")