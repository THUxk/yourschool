"""Review data format and derived files used by the local administration app."""

import json
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path


MAX_LATEST_REVIEWS = 100
HEADINGS = re.compile(r"^[ \t]*(考核方式|授课质量与给分|点评人|上课学期)[ \t]*:", re.M)
TERM = re.compile(
    r"(?:(?:20)?\d{2}(?:\s*[-~—–至/]\s*(?:20)?\d{2})?\s*(?:学?年)?\s*)?"
    r"(?:[春夏秋冬]季?(?:[大小]?学期)?|[上下12][大小]?学期|学年)"
)
REVIEWER = re.compile(r"(?:匿名|佚名|[a-z0-9_@().-]{1,16})", re.I)
INVISIBLE = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u2060\ufeff"))


class DataError(RuntimeError):
    pass


@dataclass
class PendingWrite:
    data: object
    indent: int | None = 2
    ensure_ascii: bool = False
    newline: str = "\n"
    trailing_newline: bool = True


@dataclass
class Plan:
    writes: dict[Path, PendingWrite] = field(default_factory=dict)


def normalize_id(value, *, label):
    if type(value) is int:
        return value
    if isinstance(value, str) and re.fullmatch(r"(?:0|-?[1-9][0-9]*)", value.strip()):
        return int(value)
    raise DataError(f"{label} 不是规范的整数 ID: {value!r}")


def load_json(path):
    try:
        with path.open(encoding="utf-8") as file:
            return json.load(file)
    except FileNotFoundError as exc:
        raise DataError(f"缺少文件: {path}") from exc
    except json.JSONDecodeError as exc:
        raise DataError(f"{path} 第 {exc.lineno} 行不是有效的 JSON。") from exc


def load_object(path):
    result = load_json(path)
    if not isinstance(result, dict):
        raise DataError(f"{path}: 需要 JSON 对象")
    return result


def stage(plan, path, original, updated):
    if original == updated:
        return
    if not path.exists():
        plan.writes[path] = PendingWrite(updated)
        return
    raw = path.read_bytes()
    indentation = re.search(rb'\n( +)(?:"|\{)', raw)
    plan.writes[path] = PendingWrite(
        data=updated, indent=len(indentation[1]) if indentation else None,
        ensure_ascii=raw.isascii() and b"\\u" in raw, newline="\r\n" if b"\r\n" in raw else "\n",
        trailing_newline=raw.endswith(b"\n"),
    )


def json_bytes(pending):
    value = json.dumps(pending.data, ensure_ascii=pending.ensure_ascii, indent=pending.indent, allow_nan=False)
    if pending.trailing_newline:
        value += "\n"
    return value.replace("\n", pending.newline).encode("utf-8")


def review_datetime(value):
    value = value.strip().replace("/", "-")
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        # Older records can have single-digit month, day or hour fields.
        for pattern in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
            try:
                return datetime.strptime(value, pattern)
            except ValueError:
                pass
    return None


def effective_length(comment):
    text = unicodedata.normalize("NFKC", comment).translate(INVISIBLE)
    headings = list(HEADINGS.finditer(text))
    if len({heading[1] for heading in headings}) >= 2:
        text = re.sub(r"(?m)^([ \t]*(?:考核方式|授课质量与给分))(?=[^\s:])", r"\1:", text)
        headings = list(HEADINGS.finditer(text))
    if not headings:
        return sum(char.isalnum() for char in text)
    sections = [text[:headings[0].start()]]
    for index, heading in enumerate(headings):
        end = headings[index + 1].start() if index + 1 < len(headings) else len(text)
        section = text[heading.end():end].strip()
        first_line, _, remainder = section.partition("\n")
        if heading[1] == "点评人" and REVIEWER.fullmatch(first_line.strip()):
            section = remainder
        elif heading[1] == "上课学期" and TERM.fullmatch(first_line.strip()):
            section = remainder
        sections.append(section)
    return sum(char.isalnum() for section in sections for char in section)


def average_rating(reviews):
    ratings = [rating for review in reviews if type(rating := review.get("rating")) in (int, float) and 1 <= rating <= 5]
    mean = sum(ratings) / len(ratings) if ratings else 0.0
    return int(mean) if mean.is_integer() else mean


def with_statistics(entry, count, avg):
    # Keep equivalent int and float representations in existing Git blobs.
    values = {field: value for field, value in {"count": count, "avg": avg}.items() if entry.get(field) != value}
    return {**entry, **values}


def update_comment_index(data_dir, plan, stats, affected):
    path = data_dir / "with_comment_index.json"
    original = load_object(path)
    entries = original.get("courses")
    if not isinstance(entries, dict):
        raise DataError(f"{path}: 缺少 courses 对象")
    updated, indexed = {}, set()
    for name, entry in entries.items():
        sqid = normalize_id(entry.get("sqid"), label=f"{name} 的课程 ID")
        if sqid in indexed:
            raise DataError(f"{path}: 课程 ID {sqid} 重复")
        indexed.add(sqid)
        if sqid not in affected:
            updated[name] = entry
        elif sqid in stats:
            updated[name] = with_statistics(entry, *stats[sqid])

    missing = stats.keys() - indexed
    if missing:
        matches = {}
        for name, entry in load_object(data_dir / "full_index.json")["courses"].items():
            sqid = normalize_id(entry.get("sqid"), label=f"{name} 的课程 ID")
            if sqid in missing:
                if sqid in matches:
                    raise DataError(f"全量索引中存在多个课程 ID {sqid}，无法补回有点评索引")
                matches[sqid] = name, entry
        for sqid in sorted(missing):
            name, entry = matches.get(sqid, (f"__unknown__{sqid}", {
                "kcm": "(unknown)", "sqid": sqid, "jsm": "(unknown)", "tid": 0, "kkdw": "(unknown)",
            }))
            if name in updated:
                raise DataError(f"课程索引键冲突: {name!r}")
            updated[name] = with_statistics(entry, *stats[sqid])
    stage(plan, path, original, {**original, "courses": updated})
    return {int(entry["sqid"]): entry for entry in updated.values()}


def update_teacher_files(data_dir, plan, stats, affected):
    for path in sorted((data_dir / "teachers").glob("*.json")):
        original = load_object(path)
        if not isinstance(original.get("related_courses"), list):
            raise DataError(f"{path}: 缺少 related_courses 数组")
        updated = []
        for entry in original["related_courses"]:
            sqid = normalize_id(entry.get("id"), label=f"{path}: 关联课程 ID")
            updated.append(with_statistics(entry, *stats.get(sqid, (0, 0))) if sqid in affected else entry)
        stage(plan, path, original, {**original, "related_courses": updated})


def update_latest_feed(data_dir, plan, remaining, index):
    path = data_dir / "reviews_latest.json"
    original = load_json(path)
    if not isinstance(original, list):
        raise DataError(f"{path}: 需要点评数组")
    by_key = {(int(review["course"]["id"]), int(review["id"])): review for review in original}
    updated = []
    latest = sorted(remaining, key=lambda key: (-key[1], key[0]))[:MAX_LATEST_REVIEWS]
    for sqid, rid in latest:
        key = sqid, rid
        if key in by_key:
            updated.append(by_key[key])
            continue
        review, entry = remaining[key], index[sqid]
        updated.append({
            "id": review["id"], "course": {"id": entry["sqid"]}, "rating": review.get("rating"),
            "comment": review.get("comment") or "", "created_at": review.get("created_at") or "",
            "score": review.get("score"), "_course_name": entry["kcm"], "_course_teacher": entry["jsm"],
        })
    stage(plan, path, original, updated)
    return max((rid for _, rid in by_key), default=0)


def update_derived_data(plan, stats, remaining, highest_known_id, *, data_dir, affected):
    indexed = update_comment_index(data_dir, plan, stats, affected)
    update_teacher_files(data_dir, plan, stats, affected)
    feed_max = update_latest_feed(data_dir, plan, remaining, indexed)
    path = data_dir / "manifest.json"
    manifest = load_object(path)
    last_id = normalize_id(manifest.get("last_review_id", 0), label="manifest.last_review_id")
    stage(plan, path, manifest, {
        **manifest, "total_reviews": len(remaining), "last_review_id": max(last_id, feed_max, highest_known_id),
    })
