#!/usr/bin/env python3
"""Record what a person or an agent saw for one checklist item.

    record_check.py PRODUCT ITEM done|missing|none "what was seen" --by NAME

PRODUCT is the name on the page or the service. For an item judged automatically,
the record explains today's answer and stops counting once that answer changes.
"""
import argparse
import json
import sys
from datetime import date

from common import HERE, STATE_DIR, read_state, write_state


def names_of(key, item, settings):
    run = item["run"]
    setting = settings.get("%s/%s" % (run.get("project", "pages"), run["service"]), {})
    return {key, run["service"], setting.get("name")}


def main(arguments=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("product")
    parser.add_argument("item")
    parser.add_argument("state", choices=["done", "missing", "none"])
    parser.add_argument("words")
    parser.add_argument("--by", required=True)
    given = parser.parse_args(arguments)
    items = {i["id"]: i for part in json.loads((HERE / "checklists.json").read_text("utf-8")) for i in part["items"]}
    if given.item not in items:
        return "項目がありません: " + given.item
    operations = read_state(STATE_DIR / "operations.json")
    keys = [k for k, p in operations.get("products", {}).items()
            if given.product in names_of(k, p, operations.get("settings", {}))]
    if len(keys) != 1:
        return "プロダクトを1つに絞れません: " + given.product
    answer = read_state(STATE_DIR / "checklists.json").get("products", {}).get(keys[0], {}).get(given.item, {})
    reviews = read_state(STATE_DIR / "reviews.json")
    reviews.setdefault(keys[0], {})[given.item] = {
        "state": given.state, "words": given.words, "by": given.by, "date": date.today().isoformat(),
        "about": answer.get("words") if items[given.item]["how"] == "auto" else None}
    write_state(STATE_DIR / "reviews.json", reviews)
    print(keys[0], items[given.item]["title"], "を記録しました")
    if items[given.item].get("rule"):
        print("済みの条件:", items[given.item]["rule"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
