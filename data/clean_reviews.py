#!/usr/bin/env python3
"""预览或清理课程点评，并同步课程、索引、教师和首页数据。"""

from __future__ import annotations

import argparse
import re
import sys
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from html import escape
from pathlib import Path
from typing import Any

from delete_reviews_before import (
    DATA_DIR,
    DataError,
    PendingWrite,
    atomic_write_json,
    backup_files,
    course_id_from_path,
    load_json,
    normalize_id,
    restore_files,
)

MIN_COMMENT_LENGTH = 3
MAX_LATEST_REVIEWS = 100  # 与 data 分支的 merge-data.yml 一致
TEMPLATE_HEADING = re.compile(r"^[ \t]*(考核方式|授课质量与给分|点评人|上课学期)[ \t]*:", re.M)
TERM = re.compile(
    r"(?:(?:20)?\d{2}(?:\s*[-~—–至/]\s*(?:20)?\d{2})?\s*(?:学?年)?\s*)?"
    r"(?:[春夏秋冬]季?(?:[大小]?学期)?|[上下12][大小]?学期|学年)"
)
GRADE = re.compile(r"(?:[A-F][+-]?|P|NP|PF|合格|通过|不通过|(?:100|\d{1,2})(?:\.\d+)?%?)", re.I)
GRADE_IN_COMMENT = re.compile(
    r"^[ \t]*授课质量与给分[ \t]*:\s*(?:[A-F][+-]?|P|NP|PF)[ \t]*$", re.I | re.M
)
SHORT_ASSESSMENTS = {"开卷", "闭卷", "机考", "口试", "笔试", "免考", "答辩", "签到", "点名"}
REVIEWER = re.compile(r"(?:匿名|佚名|[a-z0-9_@().-]{1,16})", re.I)
INVISIBLE = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u2060\ufeff"))
EMPTY = "空白、空模板或纯符号"
SHORT = "有效内容少于 3 字"
DUPLICATE = "同一课程正文重复"
MANUAL = "手动指定"
Review = dict[str, Any]
ReviewKey = tuple[int, int]


@dataclass
class Plan:
    writes: dict[Path, PendingWrite] = field(default_factory=dict)
    stats: Counter[str] = field(default_factory=Counter)
    removals: dict[int, list[tuple[Review, str]]] = field(default_factory=dict)
    course_changes: dict[int, tuple[int, float, int, float]] = field(default_factory=dict)
    names: dict[int, str] = field(default_factory=dict)
    cross_course: dict[str, list[ReviewKey]] = field(default_factory=dict)


def normalize_text(text: str) -> str:
    return unicodedata.normalize("NFKC", text).translate(INVISIBLE)


def template_body(text: str) -> str:
    headings = list(TEMPLATE_HEADING.finditer(text))
    if len({match[1] for match in headings}) >= 2:
        # 旧表单偶尔把冒号一并删掉，例如在标题后直接填一个字。
        text = re.sub(r"(?m)^([ \t]*(?:考核方式|授课质量与给分))(?=[^\s:])", r"\1:", text)
        headings = list(TEMPLATE_HEADING.finditer(text))
    if not headings:
        return text

    parts = [text[:headings[0].start()]]
    for index, heading in enumerate(headings):
        end = headings[index + 1].start() if index + 1 < len(headings) else len(text)
        section = text[heading.end():end].strip()
        first_line, _, remainder = section.partition("\n")
        first_line = first_line.strip()
        if heading[1] == "点评人" and REVIEWER.fullmatch(first_line):
            section = remainder
        elif heading[1] == "上课学期" and TERM.fullmatch(first_line):
            section = remainder
        parts.append(section)
    return "\n".join(parts)


def has_grade(review: Review) -> bool:
    value = review.get("score")
    score = normalize_text(str(value)).strip() if value is not None else ""
    return GRADE.fullmatch(score) is not None


def removal_reason(text: str, body: str, review: Review) -> str | None:
    if has_grade(review) or GRADE_IN_COMMENT.search(text) or body.strip() in SHORT_ASSESSMENTS:
        return None
    length = sum(char.isalnum() for char in body)
    if length == 0:
        return EMPTY
    return SHORT if length < MIN_COMMENT_LENGTH else None


def calculate_average(reviews: list[Review]) -> tuple[float, int]:
    ratings = [
        rating for review in reviews
        if type(rating := review.get("rating")) in (int, float) and 1 <= rating <= 5
    ]
    average = sum(ratings) / len(ratings) if ratings else 0.0
    return (int(average) if average.is_integer() else average, len(reviews) - len(ratings))


def with_statistics(entry: dict, count: int, avg: float) -> dict:
    # 保留相等值的原始类型，例如旧教师文件中的 0.0 和索引中的 5。
    changes = {}
    for field, value in (("count", count), ("avg", avg)):
        if entry.get(field) != value:
            changes[field] = value
    return {**entry, **changes}


def load_object(path: Path) -> dict:
    result = load_json(path)
    if not isinstance(result, dict):
        raise DataError(f"{path}: 需要 JSON 对象")
    return result


def stage(plan: Plan, path: Path, original: Any, updated: Any) -> None:
    if original == updated:
        return
    # 保留原文件的缩进、换行和单行教师 JSON 风格，减少无关 diff。
    raw = path.read_bytes()
    indentation = re.search(rb'\n( +)(?:"|\{)', raw)
    plan.writes[path] = PendingWrite(
        data=updated,
        indent=len(indentation[1]) if indentation else None,
        ensure_ascii=raw.isascii() and b"\\u" in raw,
        newline="\r\n" if b"\r\n" in raw else "\n",
        trailing_newline=raw.endswith(b"\n"),
    )


def select_reviews(
    path: Path, reviews: list[Review], keep: set[ReviewKey], remove: set[ReviewKey]
) -> tuple[list[Review], list[tuple[Review, str]], dict[int, str]]:
    sqid = course_id_from_path(path)
    reasons: dict[int, str] = {}
    cross_texts: dict[int, str] = {}
    by_id: dict[int, Review] = {}
    groups: dict[str, list[int]] = defaultdict(list)
    for review in reviews:
        if not isinstance(review, dict):
            raise DataError(f"{path}: results 中含有非对象元素")
        review_id = normalize_id(review.get("id"), label=f"{path} 中的点评 ID")
        if review_id in by_id:
            raise DataError(f"{path}: 点评 ID {review_id} 重复，无法区分记录")
        by_id[review_id] = review
        comment = review.get("comment")
        if comment is not None and not isinstance(comment, str):
            raise DataError(f"{path}: 点评 {review_id} 的 comment 不是字符串")
        text = normalize_text(comment or "")
        body = template_body(text)
        fingerprint = " ".join(text.split())
        key = sqid, review_id
        reason = removal_reason(text, body, review)
        if key in remove:
            reasons[review_id] = MANUAL
        elif key in keep or reason is None:
            # 仅有成绩信息的点评没有足够正文用于比对。
            if sum(char.isalnum() for char in body) >= MIN_COMMENT_LENGTH:
                groups[fingerprint].append(review_id)
                cross_texts[review_id] = fingerprint
        else:
            reasons[review_id] = reason

    for group in groups.values():
        protected = {review_id for review_id in group if (sqid, review_id) in keep}
        if not protected:
            winner = max(group, key=lambda review_id: has_grade(by_id[review_id]))
            protected.add(winner)
        for review_id in group:
            if review_id not in protected:
                reasons[review_id] = DUPLICATE

    remaining = [review for review_id, review in by_id.items() if review_id not in reasons]
    removed = [(review, reasons[review_id]) for review_id, review in by_id.items() if review_id in reasons]
    return remaining, removed, cross_texts


def update_comment_index(plan: Plan, stats: dict[int, tuple[int, float]]) -> dict[int, dict]:
    path = DATA_DIR / "with_comment_index.json"
    original = load_object(path)
    entries = original.get("courses")
    if not isinstance(entries, dict):
        raise DataError(f"{path}: 缺少 courses 对象")
    updated = {}
    indexed = {}
    for key, entry in entries.items():
        sqid = normalize_id(entry.get("sqid"), label=f"{path}: {key} 的 sqid")
        if sqid in indexed:
            raise DataError(f"{path}: sqid {sqid} 重复")
        indexed[sqid] = entry
        count, avg = stats.get(sqid, (0, 0))
        plan.names[sqid] = key
        if count:
            updated[key] = with_statistics(entry, count, avg)
        else:
            plan.stats["index_removed"] += 1

    missing = sorted(sqid for sqid, (count, _) in stats.items() if count and sqid not in indexed)
    if missing:
        full = load_object(DATA_DIR / "full_index.json")["courses"]
        choices = defaultdict(list)
        missing_ids = set(missing)
        for key, entry in full.items():
            sqid = normalize_id(entry.get("sqid"), label=f"full_index.json: {key} 的 sqid")
            if sqid in missing_ids:
                choices[sqid].append((key, entry))
        for sqid in missing:
            matches = choices[sqid]
            if len(matches) > 1:
                raise DataError(f"full_index.json: sqid {sqid} 对应多个课程，无法自动补索引")
            key, entry = matches[0] if matches else (
                f"__unknown__{sqid}",
                {"kcm": "(unknown)", "sqid": sqid, "jsm": "(unknown)", "tid": 0, "kkdw": "(unknown)"},
            )
            if key in updated:
                raise DataError(f"{path}: 补索引时课程键冲突 {key!r}")
            count, avg = stats[sqid]
            updated[key] = with_statistics(entry, count, avg)
            plan.names[sqid] = key

    plan.stats.update(
        index_before=len(entries), index_after=len(updated), index_added=len(missing),
        index_changed=sum(key in entries and entries[key] != entry for key, entry in updated.items()),
    )
    stage(plan, path, original, {**original, "courses": updated})
    return {int(entry["sqid"]): entry for entry in updated.values()}


def update_teacher_files(plan: Plan, stats: dict[int, tuple[int, float]]) -> None:
    directory = DATA_DIR / "teachers"
    if not directory.is_dir():
        raise DataError(f"教师目录不存在: {directory}")
    for path in sorted(directory.glob("*.json")):
        original = load_object(path)
        courses = original.get("related_courses")
        if not isinstance(courses, list):
            raise DataError(f"{path}: 缺少 related_courses 数组")
        updated = []
        changes = 0
        for entry in courses:
            sqid = normalize_id(entry.get("id"), label=f"{path}: 关联课程 ID")
            count, avg = stats.get(sqid, (0, 0))
            new_entry = with_statistics(entry, count, avg)
            updated.append(new_entry)
            changes += new_entry != entry
        if changes:
            plan.stats.update(teacher_files=1, teacher_courses=changes)
            stage(plan, path, original, {**original, "related_courses": updated})


def update_latest_feed(
    plan: Plan, remaining: dict[ReviewKey, Review], index: dict[int, dict]
) -> int:
    path = DATA_DIR / "reviews_latest.json"
    original = load_json(path)
    if not isinstance(original, list):
        raise DataError(f"{path}: 需要点评数组")
    by_key = {}
    for review in original:
        sqid = normalize_id(review["course"]["id"], label=f"{path}: 课程 ID")
        review_id = normalize_id(review.get("id"), label=f"{path}: 点评 ID")
        by_key[sqid, review_id] = review

    updated = []
    latest_keys = sorted(remaining, key=lambda key: (-key[1], key[0]))[:MAX_LATEST_REVIEWS]
    for sqid, review_id in latest_keys:
        key = sqid, review_id
        if key in by_key:
            updated.append(by_key[key])
            continue
        review = remaining[key]
        entry = index[sqid]
        updated.append({
            "id": review["id"],
            "course": {"id": entry["sqid"]},
            "rating": review.get("rating"),
            "comment": review.get("comment") or "",
            "created_at": review.get("created_at") or "",
            "score": review.get("score"),
            "_course_name": entry["kcm"],
            "_course_teacher": entry["jsm"],
        })

    retained = sum(key in by_key for key in latest_keys)
    plan.stats.update(
        feed_before=len(original), feed_after=len(updated),
        feed_removed=len(original) - retained, feed_added=len(updated) - retained,
    )
    stage(plan, path, original, updated)
    return max((review_id for _, review_id in by_key), default=0)


def build_plan(keep: set[ReviewKey], remove: set[ReviewKey]) -> Plan:
    plan = Plan()
    course_stats = {}
    remaining = {}
    existing: set[ReviewKey] = set()
    by_text = defaultdict(list)
    directory = DATA_DIR / "courses"
    if not directory.is_dir():
        raise DataError(f"课程目录不存在: {directory}")
    paths = sorted(directory.glob("*.json"), key=course_id_from_path)
    if not paths:
        raise DataError(f"课程目录没有 JSON 文件: {directory}")
    for path in paths:
        sqid = course_id_from_path(path)
        if sqid in course_stats:
            raise DataError(f"课程文件名对应重复 sqid: {sqid}")
        original = load_object(path)
        reviews = original.get("results")
        if not isinstance(reviews, list):
            raise DataError(f"{path}: 缺少 results 数组")
        if original.get("next") is not None or original.get("previous") is not None:
            raise DataError(f"{path}: 课程数据仍有分页，需取得完整数据后再清理")

        kept, removed, texts = select_reviews(path, reviews, keep, remove)
        count = len(kept)
        avg, invalid = calculate_average(kept)
        course_stats[sqid] = count, avg
        for review in kept:
            review_id = int(review["id"])
            key = sqid, review_id
            remaining[key] = review
            existing.add(key)
            if review_id in texts:
                by_text[texts[review_id]].append(key)
        existing.update((sqid, int(review["id"])) for review, _ in removed)

        plan.stats.update(course_files=1, before=len(reviews), after=count, invalid_ratings=invalid)
        if removed:
            plan.removals[sqid] = removed
            plan.course_changes[sqid] = len(reviews), calculate_average(reviews)[0], count, avg
            plan.stats["emptied"] += not kept
            plan.stats.update(reason for _, reason in removed)
        updated = {**original, "count": count, "results": kept}
        if "avg" in original and original["avg"] != avg:
            updated["avg"] = avg
        stage(plan, path, original, updated)

    unknown = (keep | remove) - existing
    if unknown:
        keys = ", ".join(f"{sqid}:{review_id}" for sqid, review_id in sorted(unknown))
        raise DataError(f"找不到指定点评: {keys}")
    plan.stats["course_writes"] = len(plan.writes)
    plan.cross_course = {
        text: keys for text, keys in by_text.items() if len({sqid for sqid, _ in keys}) > 1
    }
    indexed = update_comment_index(plan, course_stats)
    update_teacher_files(plan, course_stats)
    feed_max = update_latest_feed(plan, remaining, indexed)

    path = DATA_DIR / "manifest.json"
    manifest = load_object(path)
    high_water = max(
        feed_max, max((review_id for _, review_id in existing), default=0),
        normalize_id(manifest.get("last_review_id", 0), label="manifest.last_review_id"),
    )
    plan.stats.update(manifest_before=manifest.get("total_reviews", 0), high_water=high_water)
    stage(plan, path, manifest, {
        **manifest, "total_reviews": plan.stats["after"], "last_review_id": high_water,
    })
    return plan


def summary_lines(plan: Plan) -> list[str]:
    s = plan.stats
    return [
        f"扫描 {s['course_files']} 个课程文件。点评 {s['before']} → {s['after']}，拟删除 {s['before'] - s['after']} 条。",
        f"空白、空模板或纯符号 {s[EMPTY]} 条，有效内容少于 {MIN_COMMENT_LENGTH} 字 {s[SHORT]} 条，"
        f"同一课程正文重复 {s[DUPLICATE]} 条，手动指定 {s[MANUAL]} 条。",
        f"有点评课程索引 {s['index_before']} → {s['index_after']} 门，"
        f"移除 {s['index_removed']} 门，补齐 {s['index_added']} 门，更新统计 {s['index_changed']} 门。",
        f"课程文件拟修改 {s['course_writes']} 个，其中 {s['emptied']} 门清理后归零。"
        f"教师文件拟修改 {s['teacher_files']} 个，涉及 {s['teacher_courses']} 条关联课程记录。",
        f"最新动态 {s['feed_before']} → {s['feed_after']} 条，"
        f"移出 {s['feed_removed']} 条，补入 {s['feed_added']} 条。",
        f"总评数 {s['manifest_before']} → {s['after']}，已分配的最大点评 ID 为 {s['high_water']}。"
        f"保留点评中有 {s['invalid_ratings']} 条缺少有效星级。",
        f"跨课程相同正文 {len(plan.cross_course)} 组，保留供复核。合计拟写入 {len(plan.writes)} 个 JSON 文件。",
    ]


def write_report(path: Path, plan: Plan) -> None:
    if path.suffix.lower() != ".md":
        raise DataError("预览报告需要使用 .md 扩展名")
    lines = [
        "# 课程点评清理预览", "", "预览数据以当前本地课程文件为准。", "",
        *[f"- {line}" for line in summary_lines(plan)], "",
        "## 清理规则", "",
        "- 空白、空模板、纯符号以及有效内容少于 3 字的点评列入清理。"
        "识别表单标题、常见署名和学期格式，保留可识别的成绩和开卷、闭卷等具体考核信息。",
        "- 同课正文在统一空白和全半角后相同的，优先保留有可识别成绩的一条，其次保留文件中的第一条。"
        "跨课程相同正文逐组列出，供人工判断。",
        "- 平均分按剩余点评中 1–5 星的数值计算，保存算术平均值。零条点评的课程保留课程文件和全量目录，"
        "退出有点评索引，教师关联课程评分与人数置零。",
        "- `--keep-review 课程ID:点评ID` 豁免指定点评，`--remove-review 课程ID:点评ID` 纳入额外删除。"
        "两个参数均可重复传入。",
        "", "## 拟删除点评", "",
        "以下列出点评原文。人数和平均分取自课程记录，平均分在报告中显示一位小数。", "",
    ]
    for sqid, removals in plan.removals.items():
        before, old_avg, after, avg = plan.course_changes[sqid]
        name = escape(plan.names.get(sqid, "课程"))
        lines.append(f"### {name}（{sqid}）")
        before_display = f"{old_avg:.1f}" if old_avg else "—"
        after_display = f"{avg:.1f}" if avg else "—"
        lines += ["", f"{before} 条 → {after} 条，平均分 {before_display} → {after_display}。", ""]
        for review, reason in removals:
            rating = review.get("rating")
            lines += [
                f"- **{sqid}:{review['id']}** · {reason} · {rating} 星 · "
                f"{escape(str(review.get('created_at') or '无日期'))}",
                "",
            ]
            comment = review.get("comment") or "（空）"
            lines += [f"> {escape(line)}" for line in comment.splitlines()]
            if review.get("score"):
                lines += [">", f"> 成绩字段 {escape(str(review['score']))}"]
            lines.append("")

    lines += ["## 跨课程重复正文", ""]
    for text, keys in plan.cross_course.items():
        labels = "、".join(
            f"`{sqid}:{review_id}` {escape(plan.names.get(sqid, ''))}" for sqid, review_id in keys
        )
        lines += [f"- {labels}", "", f"> {escape(text)}", ""]
    with path.open("x", encoding="utf-8", newline="\n") as file:
        file.write("\n".join(lines) + "\n")


def apply_plan(plan: Plan) -> Path:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    backup_dir = DATA_DIR / "backups" / f"clean_reviews_{stamp}"
    paths = sorted(plan.writes)
    backup_files(paths, backup_dir)
    written = []
    try:
        for path in paths:
            atomic_write_json(path, plan.writes[path])
            written.append(path)
    except (Exception, KeyboardInterrupt):
        print(f"写入中断，正在恢复已修改文件。备份目录 {backup_dir}", file=sys.stderr)
        restore_files(written, backup_dir)
        raise
    return backup_dir


def parse_key(value: str) -> ReviewKey:
    if not re.fullmatch(r"[0-9]+:[0-9]+", value):
        raise argparse.ArgumentTypeError("请使用 课程ID:点评ID，例如 123:456")
    sqid, review_id = value.split(":")
    return int(sqid), int(review_id)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="备份后实际写入")
    mode.add_argument("--dry-run", action="store_true", help="仅预览（默认）")
    parser.add_argument("--report", type=Path, help="输出详细 Markdown 预览到新文件")
    parser.add_argument("--keep-review", type=parse_key, action="append", default=[], help="保留指定点评，可重复使用")
    parser.add_argument("--remove-review", type=parse_key, action="append", default=[], help="额外删除指定点评，可重复使用")
    args = parser.parse_args()
    keep, remove = set(args.keep_review), set(args.remove_review)
    if keep & remove:
        parser.error("同一点评不能同时指定保留与删除")
    try:
        plan = build_plan(keep, remove)
        print("清理计划" if args.apply else "仅预览")
        print("\n".join(summary_lines(plan)))
        if args.report:
            write_report(args.report, plan)
            print(f"详细报告 {args.report.resolve()}")
        if args.apply and plan.writes:
            backup_dir = apply_plan(plan)
            print(f"清理完成，已备份至 {backup_dir}")
        return 0
    except (RuntimeError, OSError, ValueError, KeyError, AttributeError, TypeError) as exc:
        print(f"清理失败：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
