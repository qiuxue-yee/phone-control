import hashlib
import json
import re
import shutil
import subprocess
from decimal import Decimal
from pathlib import Path

import review

from .prepare import INSTRUCTIONS, VERDICTS, dump


def unique(pairs):
    result = {}
    for k, v in pairs:
        if k in result:
            raise ValueError("重复字段或题号 " + k)
        result[k] = v
    return result


def load(file):
    return json.loads(file.read_text(encoding="utf-8-sig"), object_pairs_hook=unique)


def verify_package(out, meta):
    for name, item in meta["materials"].items():
        if Path(name).name != name:
            raise ValueError("未知材料")
        with (out / name).open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() != item["sha256"]:
                raise ValueError("材料已变更，请重新准备 " + name)
    if not meta["tasks"]:
        raise ValueError("没有要批的题")


def checked(k, task, row, pages):
    """One graded item, or ValueError: a score must be possible, and rest on something seen on the paper."""
    score = row["score"]
    if not isinstance(row["evidence"], str) or not row["evidence"].strip():
        raise ValueError("缺少卷面证据或待确认原因 " + k)
    seen = row.get("pages", task["pages"])
    if not isinstance(seen, list) or any(type(n) is not int or not 1 <= n <= pages for n in seen):
        raise ValueError("答卷页码不对 " + k)
    if score is None:
        return seen
    if task["points"] is None:
        if score not in VERDICTS:
            raise ValueError(f"这份卷子没印分数，{k} 只能写 {'、'.join(VERDICTS)}")
    elif type(score) not in (int, float) or not 0 <= score <= task["points"]:
        raise ValueError("分数越界 " + k)
    if not seen and score not in (0, "错"):
        raise ValueError("没写在答卷第几页 " + k)
    if not all(isinstance(row[f], str) and row[f].strip() for f in ("reason", "fix")):
        raise ValueError("缺少第一处错或改法 " + k)
    return seen


def report(out, scores):
    meta = load(out / "manifest.json")
    data = load(scores)
    rows, todo = data["items"], meta["tasks"]
    if set(todo) != set(rows):
        raise ValueError(f"漏题或多题 {set(todo) ^ set(rows)}")
    if not isinstance(data["review"], list):
        raise TypeError("复习重点应为列表")
    verify_package(out, meta)
    files = meta["materials"]
    sub = next(files[n] for n in files if n.startswith("submission"))
    if data.get("submission_sha256") != sub["sha256"]:
        raise ValueError("成绩与答卷版本不符")
    body, pending, table = [], [], {}
    for k, t in todo.items():
        row, points = rows[k], t["points"]
        seen, score = checked(k, t, row, meta["pages"]), row["score"]
        line = table.setdefault(t["problem"], {"got": Decimal(0), "of": 0, "bonus": Decimal(0), "bonus_of": 0, "marks": []})
        if score is None:
            pending.append(k)
        elif points is not None:
            line["bonus" if t["bonus"] else "got"] += Decimal(str(score))
        if points is not None:
            line["bonus_of" if t["bonus"] else "of"] += points
        line["marks"].append("待确认" if score is None else str(score))
        links = [f"[答卷 {n}](page-{n}.png)" if (out / f"page-{n}.png").exists() else f"[答卷 {n}](submission.pdf#page={n})"
                 for n in seen]
        links += [f"[题目 {n}]({t['paper']}#page={n})" for n in dict.fromkeys(n for n, *_ in t["context"] + t["regions"])]
        links += [f"[附页 {n}]({t['paper']}#page={n})" for n in t["refs"]]
        if "solution" in t:
            links.append(f"[答案 {t['solution']['page']}]({t['solution']['file']}#page={t['solution']['page']})")
        mark = "待确认" if score is None else f"{score}" if points is None else f"{score} / {points}"
        body += [f"### {k}{' · 加分题' if t['bonus'] else ''} · {mark}", "", " · ".join(links), "", f"卷面　{row['evidence']}", ""]
        body += [x for f, title in (("reason", "第一处错"), ("fix", "改法")) if row.get(f) for x in (f"{title}　{row[f]}", "")]
    official = "solution.pdf" in files
    basis = "按官方答案批" if official else "没有官方答案，自己解的，分数是估分"
    basis += "，扣分按所附细则" if "rubric.pdf" in files else ""
    lines = [f"# {meta['title']} · 批改", "", f"答卷 {sub['name']} · 改于 {sub['modified'].replace('T', ' ')[:16]} · {basis}", ""]
    if meta["total"]:
        got, of = sum(r["got"] for r in table.values()), sum(r["of"] for r in table.values())
        waiting = sum(todo[k]["points"] or 0 for k in pending if not todo[k]["bonus"])
        more = sum(r["bonus"] for r in table.values())
        lines += [f"**总分　{got} / {of}**" + ("" if official else "（估分）") + (f"　另有加分 {more}" if more else "")
                  + (f"　还有 {waiting} 分待确认" if waiting else ""), "", "| 题 | 得分 | 满分 |", "|---|---|---|"]
        lines += [f"| {k} | {r['got'] + r['bonus']} | {r['of'] or ''}{' + ' + str(r['bonus_of']) if r['bonus_of'] else ''} |"
                  for k, r in table.items()]
    else:
        count = {v: sum(rows[k]["score"] == v for k in todo) for v in VERDICTS}
        lines += ["**" + "　".join(f"{v} {n}" for v, n in count.items()) + "**（卷子没印分数，不编总分）", "",
                  "| 题 | 结果 |", "|---|---|"]
        lines += [f"| {k} | {'、'.join(r['marks'])} |" for k, r in table.items()]
    lines += ["", "待确认　" + ("、".join(pending) or "无"), "", "## 复习重点", ""]
    lines += [f"- {s}" for s in data["review"]] or ["无"]
    lines += ["", "## 逐题", ""]
    if (out / "resume.txt").is_file():
        lines += ["追问：在本材料目录按 [续聊命令](resume.txt) 回到原会话。", ""]
    text = "\n".join(lines + body)
    path = out / "report.md"
    path.write_text(text, encoding="utf8")
    print(path)
    kept = review.lost(out, meta, rows, out.parent / "review")
    print(f"丢分的题 {kept} 项，已记下，复习时用 study review 看")
    if meta.get("course") and Path(meta["course"]).is_dir():
        print(deliver(text, out, Path(meta["course"]) / "output", meta["title"]))
    return path


def deliver(text, out, folder, title):
    """A copy for the user in the course's output folder; its links lead back to the pictures. Never overwrites."""
    folder.mkdir(exist_ok=True)
    name = f"{title}-批改"
    old = len([f for f in folder.glob("*.md") if re.fullmatch(re.escape(name) + r"(-v\d+)?", f.stem)])
    target = folder / f"{name}{f'-v{old + 1}' if old else ''}.md"
    text = re.sub(r"\]\((?!\w+:)([^)#]+)", lambda m: "](" + (out / m[1]).resolve().as_uri(), text)
    target.write_text(text, encoding="utf8")
    return target


def session(out, runner=subprocess.run):
    """Called only with explicit opt-in. Preserve the session ID even on incomplete output."""
    meta = load(out / "manifest.json")
    verify_package(out, meta)
    if meta["why"]:
        raise ValueError("题目清单有可疑的地方，先看图确认再交给 Codex")
    if not meta["written"] and not any(t["ink"] >= 1 for t in meta["tasks"].values()):
        raise ValueError("未检出笔迹，先确认导出")
    cmd = shutil.which("codex.cmd") or shutil.which("codex")
    if not cmd:
        raise ValueError("未找到 Codex，请用 handoff.md 手动交接")
    target = out / "scores.json"
    with (out / "session.jsonl").open("xb") as log:
        res = runner(
            [
                cmd,
                "exec",
                "--skip-git-repo-check",
                "--sandbox",
                "read-only",
                "--json",
                "--output-last-message",
                "scores.json",
                "-",
            ],
            cwd=out,
            input=(INSTRUCTIONS + "\n最后一条回复只能是完整 JSON，不加代码围栏。").encode(),
            stdout=log,
        )
    for line in (out / "session.jsonl").read_text(encoding="utf8").splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if event.get("type") == "thread.started" and re.fullmatch(
            r"[a-zA-Z0-9][a-zA-Z0-9-]*", event.get("thread_id", "")
        ):
            follow = "codex resume " + event["thread_id"]
            print("在材料目录追问", follow)
            (out / "resume.txt").write_text(follow, encoding="utf8")
            break
    if res.returncode or not target.is_file():
        raise ValueError("会话未完成，请核查 session.jsonl 或使用 handoff.md，无自动重试")
    return report(out, target)


