#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
sentence-check 机检脚本：句子层的可验证机械检查。

设计原则（与 sentence-check 技能一致）：
  - 只查句子层机械症状，不替作者判对错、不替作者猜原意。
  - 输出分三档：ERROR（明确机械问题）/ WARN（线索，需看语境）/ INFO（供人工核对）。
  - 词表分两层：内置通用词表 + 项目自定义词表（--words），项目专属设定不写进脚本本体。

零第三方依赖，Python 3.6+。自愿者自用/分享均可。

用法：
  python check_sentence.py 第001章.md 第002章.md
  python check_sentence.py 正文/*.md --words my_banned.txt --bare 铜,兜
  python check_sentence.py 第001章.md --json

参数：
  --words FILE   额外禁词表，每行一个词；# 开头为注释；支持 wildcards：词* 表示以词开头。
  --bare CHARS   需要核对是否该写全的单字，逗号分隔，如 铜,兜,腰；只列上下文，不判错。
  --no-default   关闭内置通用词表，只用 --words。
  --json         JSON 格式输出。
"""

import argparse
import json
import os
import re
import sys

# ---------------------------------------------------------------------------
# 内置通用词表：只放跨题材都算机械问题的词，不放任何一部作品的设定。
# 每项：(词, 级别, 说明)。级别 ERROR/WARN。
# ---------------------------------------------------------------------------
DEFAULT_WORDS = [
    # 口语方位词：书面叙事里通常是语体串味；人物对白里可能被规则允许，故报 WARN 交人工判
    ("上头", "WARN", "口语方位词；书面叙事建议改书面说法，对白可留"),
    ("里头", "WARN", "口语方位词；书面叙事建议改书面说法，对白可留"),
    ("后头", "WARN", "口语方位词；书面叙事建议改书面说法，对白可留"),
    ("跟前", "WARN", "口语方位词；书面叙事建议改书面说法，对白可留"),
    ("这儿", "WARN", "口语指示词；书面叙事建议改这里，对白可留"),
    ("那儿", "WARN", "口语指示词；书面叙事建议改那里，对白可留"),
    ("哪儿", "WARN", "口语指示词；书面叙事建议改哪里，对白可留"),
    ("多会儿", "WARN", "口语时间词；书面叙事建议改多久，对白可留"),
    # 口语量词/缩略
    ("一拃", "WARN", "口语量词，需换算；给准数或书面说法"),
    ("半拉", "WARN", "口语量词；书面叙事建议改半个"),
    ("一胳膊", "WARN", "口语量词；给准数或书面说法"),
    ("玩意儿", "WARN", "口语词；书面叙事建议改东西"),
    # 修仙/古风计时词：进西幻/现代题材是时代色彩串味，故 WARN
    ("一炷香", "WARN", "古风计时；确认与作品世界观一致"),
    ("两息", "WARN", "古风计时；确认与作品世界观一致"),
    ("半炷香", "WARN", "古风计时；确认与作品世界观一致"),
    ("一盏茶", "WARN", "古风计时；确认与作品世界观一致"),
    # 网络俗语/俏皮话：一般不进正文
    ("破防", "ERROR", "网络俗语，不进正文"),
    ("yyds", "ERROR", "网络缩写，不进正文"),
    ("绝了", "WARN", "网络/口语感叹，正文慎用"),
    ("兜比脸", "WARN", "网络俏皮话，正文慎用"),
    # AI 腔填充词线索：出现不等于错，交人工判
    ("微不可察", "WARN", "AI 腔填充线索，看是否可删"),
    ("一丝不易察觉", "WARN", "AI 腔填充线索，看是否可删"),
    ("不由得", "WARN", "AI 腔填充线索，看是否可删"),
    ("仿佛", "WARN", "比喻线索，查能否让人看见画面；解释型比喻删"),
]

# 数字+单位缩写：如 5铜、60文（数字后直接跟单字单位，无「枚/个」等全称量词）
# 负向前瞻排除「铜币/铜钱」这类已带全称的写法，避免误伤。
RE_NUM_BARE_UNIT = re.compile(r"\d+\s*(铜|文|两|金)(?![币钱])")

# 需要复检的标点：破折号（技能默认禁用，除非项目 style whitelist 放行）
DASH = "——"


def read_text(path):
    with open(path, "r", encoding="utf-8-sig") as f:
        return f.read()


def strip_markdown_structure(text):
    """去掉 Markdown 标题行等结构行，只留正文参与检查。"""
    lines = []
    for line in text.split("\n"):
        s = line.strip()
        if s.startswith("#") or s.startswith("```"):
            continue
        lines.append(line)
    return "\n".join(lines)


def char_count(text):
    """净汉字数。"""
    return len(re.findall(r"[\u4e00-\u9fff]", text))


def split_sentences(text):
    """按句末标点与换行切句，用于跨章重复检测。"""
    parts = re.split(r"[。！？!?\n]+", text)
    return [p.strip() for p in parts if len(p.strip()) >= 8]


def load_custom_words(path):
    """读自定义禁词表：每行一词，# 注释，词* 前缀通配。"""
    out = []
    if not path:
        return out
    with open(path, "r", encoding="utf-8-sig") as f:
        for raw in f:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            out.append((line, "ERROR", "项目自定义禁词"))
    return out


def word_hits(body, word, level, note):
    """返回该词的命中列表。支持结尾 * 表示前缀通配。"""
    hits = []
    if word.endswith("*"):
        prefix = word[:-1]
        if not prefix:
            return hits
        pattern = re.compile(re.escape(prefix))
    else:
        pattern = re.compile(re.escape(word))
    for m in pattern.finditer(body):
        ln = body.count("\n", 0, m.start()) + 1
        ctx_start = max(0, m.start() - 8)
        ctx_end = min(len(body), m.end() + 8)
        ctx = body[ctx_start:ctx_end].replace("\n", " ")
        hits.append({
            "level": level,
            "type": "词表命中",
            "word": word,
            "line": ln,
            "context": ctx,
            "note": note,
        })
    return hits


def check_file(path, words, bare_chars, with_default):
    text = read_text(path)
    body = strip_markdown_structure(text)
    findings = []

    # 破折号
    if DASH in body:
        ln = body.count("\n", 0, body.find(DASH)) + 1
        findings.append({
            "level": "ERROR", "type": "破折号", "count": body.count(DASH),
            "line": ln, "context": "", "note": "技能默认禁用破折号；若项目规范放行可忽略",
        })

    # 词表
    active = (DEFAULT_WORDS if with_default else []) + words
    for word, level, note in active:
        findings.extend(word_hits(body, word, level, note))

    # 数字+单字单位
    for m in RE_NUM_BARE_UNIT.finditer(body):
        ln = body.count("\n", 0, m.start()) + 1
        ctx = body[max(0, m.start() - 6):min(len(body), m.end() + 6)].replace("\n", " ")
        findings.append({
            "level": "WARN", "type": "数字单位缩写", "word": m.group(),
            "line": ln, "context": ctx, "note": "建议写全称单位（如 五枚铜币），别砍成单字",
        })

    # 裸单字：只列上下文，不判错。
    # 若该字后面紧跟常见结尾字、已构成合理双音节词（铜币/铜钱/腰部等），跳过以减少噪音。
    COMMON_TAIL = set("币钱板色铁部间上里下侧面骨肉 ")
    for ch in bare_chars:
        for m in re.finditer(re.escape(ch), body):
            tail = body[m.end():m.end() + 1]
            if tail and tail in COMMON_TAIL:
                continue
            ln = body.count("\n", 0, m.start()) + 1
            ctx = body[max(0, m.start() - 6):min(len(body), m.end() + 6)].replace("\n", " ")
            findings.append({
                "level": "INFO", "type": "单字核对", "word": ch,
                "line": ln, "context": ctx, "note": "看是否该写双音节书面词；对白可留",
            })

    stats = {
        "file": os.path.basename(path),
        "net_chars": char_count(body),
        "dash_count": body.count(DASH),
        "sentence_ends": len(re.findall(r"[。？！]", body)),
    }
    return stats, findings, split_sentences(body)


def find_cross_duplicates(sent_maps):
    """跨文件重复句：sent_maps = [(文件名, [句...]), ...]"""
    seen = {}
    dups = []
    for fname, sents in sent_maps:
        for s in set(sents):
            if s in seen and seen[s] != fname:
                dups.append({
                    "level": "WARN", "type": "跨章重复句",
                    "files": [seen[s], fname], "sentence": s,
                    "note": "同一句在两个文件都出现，确认是否刻意复沓",
                })
            else:
                seen[s] = fname
    return dups


def print_human(results, cross_dups):
    order = {"ERROR": 0, "WARN": 1, "INFO": 2}
    for r in results:
        stats = r["stats"]
        print("=" * 64)
        print("文件：%s   净汉字：%d   破折号：%d" %
              (stats["file"], stats["net_chars"], stats["dash_count"]))
        findings = sorted(r["findings"], key=lambda x: order.get(x["level"], 9))
        if not findings:
            print("  无机械命中。")
        for f in findings:
            loc = "L%s" % f.get("line", "-")
            head = "[%s] %s %s" % (f["level"], f["type"], loc)
            if f.get("word"):
                head += " 「%s」" % f["word"]
            if f.get("count"):
                head += " x%d" % f["count"]
            print("  " + head)
            if f.get("context"):
                print("      上下文：…%s…" % f["context"])
            if f.get("note"):
                print("      提示：%s" % f["note"])
    if cross_dups:
        print("=" * 64)
        print("跨章重复句：%d 处" % len(cross_dups))
        for d in cross_dups:
            print("  WARN %s ↔ %s：「%s」" %
                  (d["files"][0], d["files"][1], d["sentence"]))
    # 汇总
    total_e = sum(1 for r in results for f in r["findings"] if f["level"] == "ERROR")
    total_w = sum(1 for r in results for f in r["findings"] if f["level"] == "WARN")
    total_w += len(cross_dups)
    total_i = sum(1 for r in results for f in r["findings"] if f["level"] == "INFO")
    print("=" * 64)
    total_sent = sum(r["stats"].get("sentence_ends", 0) for r in results)
    print("句数：共 %d 句（按句末标点 。？！ 计）" % total_sent)
    print("汇总：ERROR %d / WARN %d / INFO %d" % (total_e, total_w, total_i))
    print("说明：ERROR=明确机械问题应改；WARN=线索需看语境；INFO=供人工核对不判错。")
    return total_e


def main(argv=None):
    ap = argparse.ArgumentParser(description="sentence-check 句子层机检脚本")
    ap.add_argument("files", nargs="+", help="待检查的 .md 文件（可多个）")
    ap.add_argument("--words", dest="words", help="项目自定义禁词表文件")
    ap.add_argument("--bare", dest="bare", default="", help="需核对的单字，逗号分隔")
    ap.add_argument("--no-default", dest="no_default", action="store_true",
                    help="关闭内置通用词表")
    ap.add_argument("--json", dest="as_json", action="store_true", help="JSON 输出")
    args = ap.parse_args(argv)

    words = load_custom_words(args.words)
    bare_chars = [c for c in args.bare.split(",") if c.strip()]

    results = []
    sent_maps = []
    for path in args.files:
        if not os.path.isfile(path):
            print("找不到文件：%s" % path, file=sys.stderr)
            return 2
        stats, findings, sents = check_file(path, words, bare_chars, not args.no_default)
        results.append({"stats": stats, "findings": findings})
        sent_maps.append((stats["file"], sents))

    cross_dups = find_cross_duplicates(sent_maps)

    if args.as_json:
        payload = {"results": results, "cross_duplicates": cross_dups}
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    return 1 if print_human(results, cross_dups) > 0 else 0


if __name__ == "__main__":
    sys.exit(main())
