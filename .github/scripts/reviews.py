"""Build review selections and data changes from an immutable Git snapshot."""

import hashlib
import json
from collections import defaultdict
from datetime import timedelta, timezone
from pathlib import Path

from review_data import (
    DataError, Plan, average_rating, effective_length, load_json, load_object, normalize_id, review_datetime, stage,
    update_derived_data,
)


class SelectionChanged(DataError):
    pass


SHANGHAI = timezone(timedelta(hours=8))


def review_key(sqid, review):
    content = json.dumps(review, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    fingerprint = hashlib.sha256(content.encode()).hexdigest()
    return f"{sqid}:{review['id']}:{fingerprint}"


def review_time(value):
    if not isinstance(value, str) or not value.strip():
        return None
    parsed = review_datetime(value)
    if parsed is None:
        return None
    return parsed.astimezone(SHANGHAI).replace(tzinfo=None) if parsed.tzinfo else parsed


class Snapshot:
    def __init__(self, root, revision):
        self.data_dir = root / "data"
        self.revision = revision
        self.courses = {}
        self.reviews = {}
        for path in sorted((self.data_dir / "courses").glob("*.json")):
            sqid = normalize_id(path.stem, label=path.name)
            data = load_object(path)
            if not isinstance(data.get("results"), list) or data.get("next") or data.get("previous"):
                raise DataError(f"{path.name} 的课程点评数据不完整")
            self.courses[sqid] = data
            for review in data["results"]:
                if not isinstance(review, dict):
                    raise DataError(f"{path.name} 有格式错误的点评")
                rid = normalize_id(review.get("id"), label=f"{path.name} 的点评 ID")
                if (sqid, rid) in self.reviews:
                    raise DataError(f"课程 {sqid} 中的点评 ID {rid} 重复")
                self.reviews[sqid, rid] = review
        if not self.courses:
            raise DataError("同步的数据快照中缺少课程文件")
        entries = load_object(self.data_dir / "with_comment_index.json")["courses"]
        self.names = {int(entry["sqid"]): entry for entry in entries.values()}
        self.keys = {review_key(sqid, review): (sqid, rid) for (sqid, rid), review in self.reviews.items()}

    def describe(self, sqid, review):
        entry = self.names.get(sqid, {})
        return {
            "key": review_key(sqid, review), "course": sqid, "review": review,
            "name": entry.get("kcm", f"课程 #{sqid}"), "teacher": entry.get("jsm", ""),
        }

    def data_for_browser(self, relative):
        if relative == "reviews_latest.json":
            feed = load_json(self.data_dir / relative)
            for row in feed:
                sqid = int(row["course"]["id"])
                review = self.reviews.get((sqid, int(row["id"])))
                row["_admin_key"] = review_key(sqid, review) if review else None
            return feed
        sqid = int(Path(relative).stem)
        original = self.courses.get(sqid)
        if original is None:
            return {"count": 0, "results": []}
        return {**original, "results": [
            {**review, "_admin_key": review_key(sqid, review)} for review in original["results"]
        ]}

    def filter_reviews(self, options):
        criterion = options.get("criterion")
        matches = []
        without_date = 0
        if criterion == "time":
            start = review_time(options.get("start"))
            end = review_time(options.get("end"))
            if start is None or end is None or start > end:
                raise DataError("请选择有效的起止时间，结束时间须晚于或等于开始时间")
            for (sqid, _), review in self.reviews.items():
                created = review_time(review.get("created_at"))
                without_date += created is None
                # An input at minute precision includes the entire ending minute.
                if created is not None and start <= created and created.replace(second=0, microsecond=0) <= end:
                    matches.append(self.describe(sqid, review))
        elif criterion == "duplicate":
            groups = defaultdict(list)
            for (sqid, rid), review in self.reviews.items():
                exact = json.dumps([review.get(field) for field in ("comment", "rating", "score")])
                groups[sqid, exact].append((sqid, rid))
            for group in groups.values():
                if len(group) < 2:
                    continue
                group.sort()
                keep_one = options.get("keepOne") is True
                for sqid, rid in group[int(keep_one):]:
                    row = self.describe(sqid, self.reviews[sqid, rid])
                    row["duplicate"] = len(group)
                    if keep_one:
                        row["kept"] = group[0][1]
                    matches.append(row)
        elif criterion == "short":
            limit = options.get("limit")
            if type(limit) is not int or not 1 <= limit <= 10:
                raise DataError("有效字数阈值必须是 1–10 的整数")
            for (sqid, _), review in self.reviews.items():
                length = effective_length(review.get("comment") or "")
                if length < limit:
                    matches.append({**self.describe(sqid, review), "effectiveLength": length})
        else:
            raise DataError("请选择筛选条件")
        matches.sort(key=lambda row: (-int(row["review"]["id"]), row["course"]))
        return {"items": matches, "withoutDate": without_date, "revision": self.revision}

    def deletion(self, keys):
        if any(key not in self.keys for key in keys):
            raise SelectionChanged("所选点评已被修改或移除。请刷新数据并检查后重新确认。")
        targets = {self.keys[key] for key in keys}
        backups = [self.describe(sqid, self.reviews[sqid, rid]) for sqid, rid in sorted(targets)]
        return self.plan(targets, []), backups

    def restoration(self, backup):
        sqid, review = backup["course"], backup["review"]
        rid = int(review["id"])
        # Comment IDs are allocated globally for new reviews. Historical collisions in other
        # courses are possible, so an old review can only be restored to its original course.
        if (sqid, rid) in self.reviews:
            raise SelectionChanged(f"课程 {sqid} 已有点评 #{rid}，请刷新最近删除记录。")
        return self.plan(set(), [backup])

    def plan(self, targets, restorations):
        plan = Plan()
        affected = {sqid for sqid, _ in targets} | {row["course"] for row in restorations}
        remaining = {key: review for key, review in self.reviews.items() if key not in targets}
        for row in restorations:
            remaining[row["course"], int(row["review"]["id"])] = row["review"]
        by_course = defaultdict(list)
        for (sqid, _), review in remaining.items():
            by_course[sqid].append(review)
        stats = {sqid: (len(items), average_rating(items)) for sqid, items in by_course.items()}
        for sqid in affected:
            path = self.data_dir / "courses" / f"{sqid}.json"
            original = self.courses.get(sqid, {"count": 0, "next": None, "previous": None, "results": []})
            items = by_course[sqid]
            updated = {**original, "count": len(items), "results": items}
            if "avg" in original and original["avg"] != stats.get(sqid, (0, 0))[1]:
                updated["avg"] = stats.get(sqid, (0, 0))[1]
            stage(plan, path, original, updated)
        highest = max((rid for _, rid in self.reviews.keys() | remaining.keys()), default=0)
        update_derived_data(plan, stats, remaining, highest, data_dir=self.data_dir, affected=affected)
        return plan
