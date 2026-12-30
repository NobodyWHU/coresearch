#!/usr/bin/env python3
"""整理和查询广告召回研究。只操作指定的本地文件，不发起网络请求。"""
import argparse
import datetime as dt
import json
from pathlib import Path
import re
import sys
import unicodedata

STATES = ("进行中", "线索", "初步", "已复核", "需重验", "已替代")
EFFECTS = ("复用配置", "缩小范围", "取消重复", "补对照", "改评测", "重验", "调整合并", "仅参考")
FIELDS = ("id", "owner", "date", "state", "tags", "question", "base", "eval",
          "change", "observed", "judgment", "next", "evidence", "refs", "review")
SLUG = r"[a-z0-9][a-z0-9_-]{1,79}"
ALIASES = (
    ("高价值样本", "高价值广告", "高价广告", "高ecpm", "高价值"),
    ("上采样", "过采样", "oversample", "upsampling"),
    ("损失加权", "loss加权", "lossweight", "重加权"),
    ("低频广告", "长尾广告", "长尾", "低频"),
    ("语义id", "semanticid", "sid"),
    ("点击样本recall", "点击样本召回", "点击召回", "clickrecall"),
    ("召回ecpm", "recallecpm", "ecpm"),
    ("beam", "束搜索", "波束搜索"),
)


def require(ok, msg):
    if not ok:
        raise ValueError(msg)


def filled(x):
    return isinstance(x, str) and bool(x.strip())


def gaps(c):
    names = {"base": "基线", "eval": "评测口径", "change": "改动",
             "observed": "观察", "judgment": "判断", "next": "下一步", "evidence": "证据"}
    return [v for k, v in names.items() if not c.get(k) or (isinstance(c[k], str)
            and c[k].strip() in ("", "未知", "待补", "未记录"))]


def normalize(raw):
    require(isinstance(raw, dict), "输入需是一个 JSON 对象")
    require(not (set(raw) - set(FIELDS)), "含非共享字段，不写入。请删去额外字段")
    note = {k: "" for k in FIELDS}
    note.update(date=dt.date.today().isoformat(), state="线索", base="未知", eval="未知",
                tags=[], evidence=[], refs=[])
    note.update(raw)
    if note["state"] == "初步" and gaps(note):
        note["state"] = "线索"
    validate(note, note["id"])
    return note


def validate(c, stem):
    require(isinstance(c, dict) and set(c) == set(FIELDS),
            "字段不全或含额外字段，请用 save 规范化输入，避免夹带原始日志")
    for k in FIELDS:
        if k in ("tags", "evidence", "refs"):
            require(isinstance(c[k], list), k + " 需为列表")
        else:
            require(isinstance(c[k], str) and "\n" not in c[k] and "\r" not in c[k],
                    k + " 需为单行文字")
            if k in ("id", "owner", "question", "base", "eval"):
                require(filled(c[k]), k + " 不能为空")
    require(c["id"] == stem and re.fullmatch(SLUG, stem), "文件名须与编号一致，编号用小写英数及连字符或下划线")
    require(dt.date.fromisoformat(c["date"]).isoformat() == c["date"], "日期应为 YYYY-MM-DD")
    require(c["state"] in STATES, "未知状态")
    require(c["tags"] and all(map(filled, c["tags"])), "缺少标签")
    require(all(map(filled, c["evidence"])), "证据需为非空任务编号或链接")
    if c["state"] == "进行中":
        require(not (c["observed"] or c["judgment"]), "进行中只登记计划，不写结论")
    if c["state"] in ("初步", "已复核"):
        require(not gaps(c), "缺少" + "、".join(gaps(c)) + "，请改为线索")
    if c["state"] == "已复核":
        require(filled(c["review"]), "需注明复核人、方式及范围")
    seen = set()
    for ref in c["refs"]:
        require(isinstance(ref, dict) and set(ref) == {"id", "effect", "detail"}
                and all(map(filled, ref.values())), "引用需有 id、effect、detail")
        require(re.fullmatch(SLUG, ref["id"]) and ref["id"] != stem and ref["id"] not in seen,
                "引用编号错误、重复或自我引用")
        seen.add(ref["id"])
        require(ref["effect"] in EFFECTS, "未知复用方式")


def read_notes(path):
    require(path.exists(), "找不到指定目录或文件，无法判断是否已有研究")
    files = [path] if path.is_file() else sorted(path.glob("*.json"))
    cards = []
    for f in files:
        try:
            require(not f.is_symlink(), "请用普通文件，勿用符号链接")
            c = json.loads(f.read_text(encoding="utf-8"))
            validate(c, f.stem)
            cards.append(c)
        except (ValueError, OSError) as exc:
            raise ValueError(f"{f.name} 校验失败，{exc}") from exc
    return cards


def norm(s):
    return re.sub(r"[\s_@-]+", "", unicodedata.normalize("NFKC", s).casefold())


def variants(s):
    word = norm(s)
    require(word, "请提供有效关键词")
    return next((g for g in ALIASES if word in g), (word,))


def match(c, terms):
    # The score ranks keyword matches only. It is never evidence quality.
    title = norm(c["question"] + "|" + "|".join(c["tags"]))
    rest = norm("|".join(c[k] for k in ("change", "observed", "judgment", "next")))
    return sum(3 if any(v in title for v in group)
               else 1 if any(v in rest for v in group) else 0 for group in terms)


def compatible(c, a):
    return bool(a.base and a.eval and a.base == c["base"] != "未知"
                and a.eval == c["eval"] != "未知")


def label(c, a):
    if c["state"] == "进行中":
        return "先联系作者，确认是否仍在跑"
    if c["state"] in ("线索", "需重验"):
        return "只作排查线索"
    if not compatible(c, a):
        return "版本不同或未确认，勿直接比较"
    return "版本号一致，仍需核对预算与对照"


def check_refs(cards):
    ids = {c["id"] for c in cards}
    for c in cards:
        for ref in c["refs"]:
            require(ref["id"] in ids, f'{c["id"]} 的引用 {ref["id"]} 不在当前目录')


def save(a):
    import tempfile
    raw = json.load(sys.stdin) if str(a.input) == "-" else json.loads(a.input.read_text(encoding="utf-8"))
    note = normalize(raw)
    folder = a.path
    folder.mkdir(exist_ok=True, parents=True)
    target = folder / (note["id"] + ".json")
    old = read_notes(target)[0] if target.exists() else None
    require(not target.is_symlink(), "不能写入符号链接")
    require(a.update == bool(old), "更新已有卡用 --update，新卡请不要带此参数")
    if old:
        require(set(raw) == set(FIELDS), "更新前请先读取原卡，传入包含原有字段的完整记录")
        require(old["owner"] == note["owner"], "不同作者请新建并引用原卡")
        require(old["date"] <= note["date"], "不能回退到更早日期")
        require(old["state"] == "进行中" or note["state"] != "进行中", "新一轮研究请另建卡")
        for k in ("evidence", "refs"):
            require(all(v in note[k] for v in old[k]), k + " 不能无意丢失，纠错请审查差异")
    for ref in note["refs"]:
        p = folder / (ref["id"] + ".json")
        require(p.is_file(), "找不到引用 " + ref["id"])
        read_notes(p)
    data = json.dumps(note, ensure_ascii=False, indent=2) + "\n"
    if old and old == note:
        print("内容相同，无需更新")
        return
    with tempfile.NamedTemporaryFile("w", dir=folder, encoding="utf-8", delete=False) as f:
        tmp = Path(f.name)
        f.write(data)
    try:
        if old:
            tmp.replace(target)
        else:
            import os
            os.link(tmp, target)
    finally:
        if tmp.exists():
            tmp.unlink()
    print(f'已写入本地 {target} ｜ {note["state"]}')
    if gaps(note) and note["state"] != "进行中":
        print("待补 " + "、".join(gaps(note)))


def show(c, hint=""):
    print(f'### {c["id"]}  {c["question"]}\n')
    print(f'{c["state"]} ｜ {c["owner"]} ｜ {c["date"]} ｜ {c["base"]} / {c["eval"]}')
    if hint:
        print("\n**" + hint + "**")
    print()
    for k, title in [("change", "改动"), ("observed", "观察"), ("judgment", "判断"),
                     ("next", "建议"), ("review", "复核")]:
        if c[k]:
            print(f'- {title}　{c[k]}')
    if gaps(c) and c["state"] != "进行中":
        print("- 缺少　" + "、".join(gaps(c)))
    if c["evidence"]:
        print("- 证据　" + " / ".join(c["evidence"]))
    for r in c["refs"]:
        print(f'- 引用　{r["id"]}（{r["effect"]}）{r["detail"]}')
    print()


def find(cards, a):
    terms = set(variants(s) for s in a.words)
    require(a.limit > 0, "条数需大于零")
    ranked = [(match(c, terms), c) for c in cards if c["state"] != "已替代"]
    ranked = [(v, c) for v, c in ranked if v]
    ranked.sort(key=lambda pair: (pair[0], compatible(pair[1], a), pair[1]["date"]), reverse=True)
    if not ranked:
        print("当前目录未命中。请换用改动、对象或现象搜索，不能据此认定无人做过。")
        return
    print(f'命中 {len(ranked)} 条，展示 {min(a.limit, len(ranked))} 条。关键词匹配不能证明可比。\n')
    for _, c in ranked[:a.limit]:
        show(c, label(c, a))
    for _, c in ranked[a.limit:]:
        if c["state"] == "进行中":
            print(f'另有在研线索　{c["id"]} / {c["owner"]} / {c["question"]}')


def digest(cards, a):
    print(f'# 生成式广告召回研究更新（自 {a.since} 起）\n')
    recent = sorted((c for c in cards if c["date"] >= a.since), key=lambda c: c["date"], reverse=True)
    if not recent:
        print("当前目录没有符合日期条件的记录。")
        return
    for group, states in [("判断与反例", ("初步", "已复核")), ("待查与变更", ("线索", "需重验", "已替代")),
                          ("正在研究", ("进行中",))]:
        rows = [c for c in recent if c["state"] in states]
        if rows:
            print(f'## {group}\n')
        for c in rows:
            print(f'- **{c["id"]}**　{c["owner"]} / {c["state"]} / {c["question"]}')
            for k in ("judgment", "next"):
                if c[k]:
                    print("  - " + c[k])
            if gaps(c) and c["state"] == "线索":
                print("  - 缺少 " + "、".join(gaps(c)))
            for r in c["refs"]:
                print(f'  - 参考 {r["id"]}（{r["effect"]}）{r["detail"]}')
        if rows:
            print()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    cmds = parser.add_subparsers(dest="cmd", required=True)
    for name in ("save", "find", "check", "digest"):
        p = cmds.add_parser(name)
        p.add_argument("path", type=Path, help="共享记录目录")
        if name == "save":
            p.add_argument("input", type=Path, help="单条 JSON 文件，或 - 读标准输入")
            p.add_argument("--update", action="store_true", help="用同一作者的完整新版本替换旧卡")
        elif name == "find":
            p.add_argument("words", nargs="+", help="用空格分隔关键词")
            p.add_argument("--base")
            p.add_argument("--eval")
            p.add_argument("--limit", type=int, default=3)
        elif name == "digest":
            p.add_argument("--since", required=True, type=lambda s: dt.date.fromisoformat(s).isoformat())
    a = parser.parse_args()
    if a.cmd == "save":
        save(a)
        return
    cards = read_notes(a.path)
    if a.path.is_dir():
        check_refs(cards)
    if any(c["id"].startswith("demo-") for c in cards):
        print("> 含虚构演示数据，仅用于试跑流程。\n")
    if a.cmd == "check":
        print(f'通过结构检查，共 {len(cards)} 条。证据真实性、口径与权限需另行核对。')
    elif a.cmd == "find":
        find(cards, a)
    else:
        digest(cards, a)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError) as exc:
        sys.exit(f"未完成：{exc}")
