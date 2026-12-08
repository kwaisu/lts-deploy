#!/usr/bin/env python3
"""把 skills/ 转换成 Agent Skills 规范目录（dist/agent-skills/）。

- 只保留规范允许的 frontmatter 字段：name、description、license、compatibility、metadata、allowed-tools
- 去掉宿主私有字段（如 user-invocable）
- 校验 name/description/compatibility 的长度与格式
- 同步 README

用法：
  python3 scripts/build_agent_skills.py            # 生成并校验
  python3 scripts/build_agent_skills.py --check    # 只校验已生成的目录
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import zipfile

try:
    import yaml
except ImportError:  # pragma: no cover
    print("需要 PyYAML：python3 -m pip install pyyaml", file=sys.stderr)
    sys.exit(2)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "skills")
OUT = os.path.join(ROOT, "dist", "agent-skills")
ZIPS = os.path.join(ROOT, "dist", "skill-zips")

ALLOWED_KEYS = {"name", "description", "license", "compatibility", "metadata", "allowed-tools"}
NAME_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")

# 生成 Agent Skills 版本时把宿主私有说法替换掉（只影响 dist 产物，不影响 bundle 里的技能）
REPLACEMENTS = [
    ("（preset 入口）", "（工作流入口）"),
    ("这是一个 preset（预设）工作流，由 9 个技能组成。", "这是一个由 9 个技能组成的环境部署工作流。"),
    ("（DSH `ask_user_question` / Claude Code `AskUserQuestion`）",
     "（Claude Code `AskUserQuestion`；其他宿主用等价的提问工具）"),
]

COMPATIBILITY = (
    "需要 bash、ssh、git；目标为 Linux 服务器（root 权限、内核 ≥ 4.0、/data ≥ 200G）。"
    "适用于 Claude Code、DeepSeek Harness 等支持 Agent Skills 的宿主。"
)


def read_frontmatter(text: str) -> tuple[dict, str]:
    match = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    if not match:
        raise ValueError("缺少 YAML frontmatter")
    return yaml.safe_load(match.group(1)) or {}, text[match.end():]


def q(value: str) -> str:
    """用 JSON 字符串输出 YAML 双引号标量，避免版本号等被解析成数字/布尔。"""
    return json.dumps(str(value), ensure_ascii=False)


def make_frontmatter(meta: dict) -> str:
    lines = [
        "---",
        f"name: {q(meta['name'])}",
        f"description: {q(meta['description'])}",
        f"compatibility: {q(meta['compatibility'])}",
        "metadata:",
    ]
    for key, value in meta["metadata"].items():
        lines.append(f"  {key}: {q(value)}")
    lines.append("---")
    return "\n".join(lines) + "\n"


def validate(skill_dir: str, problems: list[str]) -> None:
    name = os.path.basename(skill_dir)
    path = os.path.join(skill_dir, "SKILL.md")
    if not os.path.isfile(path):
        problems.append(f"{name}: 缺 SKILL.md")
        return
    text = open(path, encoding="utf-8").read()
    try:
        meta, body = read_frontmatter(text)
    except ValueError as error:
        problems.append(f"{name}: {error}")
        return

    extra = set(meta) - ALLOWED_KEYS
    if extra:
        problems.append(f"{name}: 含非规范字段 {sorted(extra)}")
    if not meta.get("name"):
        problems.append(f"{name}: 缺 name")
    elif not NAME_RE.match(str(meta["name"])) or len(str(meta["name"])) > 64:
        problems.append(f"{name}: name 需为 kebab-case 且 ≤64 字符")
    elif meta["name"] != name:
        problems.append(f"{name}: name 与目录名不一致")
    desc = meta.get("description") or ""
    if not str(desc).strip():
        problems.append(f"{name}: 缺 description")
    elif len(str(desc)) > 1024:
        problems.append(f"{name}: description 超过 1024 字符")
    comp = meta.get("compatibility")
    if comp is not None and len(str(comp)) > 500:
        problems.append(f"{name}: compatibility 超过 500 字符")
    md = meta.get("metadata")
    if md is not None:
        if not isinstance(md, dict):
            problems.append(f"{name}: metadata 必须是映射")
        else:
            for k, v in md.items():
                if not isinstance(k, str) or not isinstance(v, str):
                    problems.append(f"{name}: metadata.{k} 必须是字符串键值")
    if not body.strip():
        problems.append(f"{name}: 正文为空")


def build() -> None:
    pkg = json.load(open(os.path.join(ROOT, "package.json"), encoding="utf-8"))
    version = pkg["version"]
    if os.path.isdir(OUT):
        shutil.rmtree(OUT)
    os.makedirs(OUT)

    skills = sorted(d for d in os.listdir(SRC) if os.path.isfile(os.path.join(SRC, d, "SKILL.md")))
    for name in skills:
        src_dir = os.path.join(SRC, name)
        dst_dir = os.path.join(OUT, name)
        shutil.copytree(src_dir, dst_dir)
        meta, body = read_frontmatter(open(os.path.join(src_dir, "SKILL.md"), encoding="utf-8").read())
        description = meta["description"]
        for old, new in REPLACEMENTS:
            body = body.replace(old, new)
            description = description.replace(old, new)
        spec_meta = {
            "name": meta["name"],
            "description": description,
            "compatibility": COMPATIBILITY,
            "metadata": {
                "version": str(version),
                "homepage": "https://github.com/kwaisu/lts-deploy",
                "tags": "deployment,ansible,gitee,lts",
            },
        }
        open(os.path.join(dst_dir, "SKILL.md"), "w", encoding="utf-8").write(
            make_frontmatter(spec_meta) + body
        )
        print(f"生成 {name}")

    write_readme(version)
    build_zips(skills)


def write_readme(version: str) -> None:
    skills = sorted(d for d in os.listdir(OUT) if os.path.isdir(os.path.join(OUT, d)))
    rows = "\n".join(f"| `{name}` | {read_frontmatter(open(os.path.join(OUT, name, 'SKILL.md'), encoding='utf-8').read())[0]['description'][:60]}… |" for name in skills)
    content = f"""# LTS 环境部署 · Agent Skills 规范版

按 [Agent Skills 规范](https://agentskills.io/specification) 生成的技能集合：每个目录一个技能，`SKILL.md` 只保留规范允许的 frontmatter 字段（`name`、`description`、`compatibility`、`metadata`），不依赖任何宿主私有字段。

版本：{version}

## 技能

| 技能 | 说明 |
|---|---|
{rows}

## 使用

把需要的技能目录复制（或软链）到宿主的技能根目录，重启/新开会话即可：

```bash
# Claude Code（个人级）
cp -R lts-deploy* ~/.claude/skills/

# Claude Code（项目级）
mkdir -p <repo>/.claude/skills && cp -R lts-deploy* <repo>/.claude/skills/

# DeepSeek Harness / 其它兼容 Agent Skills 的宿主
cp -R lts-deploy* "${{DSH_HOME:-$HOME/.dsh}}/skills/"
```

入口技能是 `lts-deploy`（编排工作流），其余是阶段技能：inputs / host / online / offline / base / apps / autotest / verify。

## 单技能 zip

`dist/skill-zips/<技能名>.zip` 是每个技能单独的包，zip 根就是技能目录（`<技能名>/SKILL.md`），可直接上传到支持 Agent Skills 的平台，或：

```bash
unzip lts-deploy-apps.zip -d ~/.claude/skills/
```

## 校验

在仓库根目录执行：

```bash
python3 scripts/build_agent_skills.py --check   # 校验本目录
python3 scripts/build_agent_skills.py           # 源技能变更后重新生成
```

校验项：仅允许规范字段、`name` kebab-case 且 ≤64、`description` ≤1024、`compatibility` ≤500、`metadata` 为字符串映射、正文非空。
"""
    open(os.path.join(OUT, "README.md"), "w", encoding="utf-8").write(content)


def build_zips(skills: list[str]) -> None:
    if os.path.isdir(ZIPS):
        shutil.rmtree(ZIPS)
    os.makedirs(ZIPS)
    for name in skills:
        src = os.path.join(OUT, name)
        target = os.path.join(ZIPS, f"{name}.zip")
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
            for root, _dirs, files in os.walk(src):
                for filename in sorted(files):
                    path = os.path.join(root, filename)
                    arcname = os.path.join(name, os.path.relpath(path, src))
                    archive.write(path, arcname)
        print(f"打包 {name}.zip")
    open(os.path.join(ZIPS, "README.md"), "w", encoding="utf-8").write(
        """# 单技能 zip 包

每个 zip 以技能目录为根（`<skill-name>/SKILL.md`），符合 Agent Skills 分发约定：

- 上传 Claude / 其它平台：直接把 `lts-deploy-*.zip` 作为技能包上传；
- 本地安装：`unzip lts-deploy-apps.zip -d ~/.claude/skills/`（或 DSH 的 `~/.dsh/skills/`），得到 `<skills>/lts-deploy-apps/SKILL.md`；
- 全部技能一起装：用上一级目录的 `lts-deploy.zip` 或 `agent-skills/`。

由 `python3 scripts/build_agent_skills.py` 生成，`--check` 会校验每个 zip 的顶层目录与 SKILL.md。
"""
    )


def check_zips(skills: list[str], problems: list[str]) -> None:
    for name in skills:
        path = os.path.join(ZIPS, f"{name}.zip")
        if not os.path.isfile(path):
            problems.append(f"缺 zip：{name}.zip")
            continue
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
        tops = {n.split("/")[0] for n in names if n and not n.endswith("/")}
        if tops != {name}:
            problems.append(f"{name}.zip：顶层目录应为 {name}，实际 {sorted(tops)}")
        if f"{name}/SKILL.md" not in names:
            problems.append(f"{name}.zip：缺 {name}/SKILL.md")


def check() -> int:
    problems: list[str] = []
    if not os.path.isdir(OUT):
        print(f"目录不存在：{OUT}", file=sys.stderr)
        return 2
    skills = sorted(d for d in os.listdir(OUT) if os.path.isdir(os.path.join(OUT, d)))
    if len(skills) != 9:
        problems.append(f"技能数量为 {len(skills)}，预期 9")
    for name in skills:
        validate(os.path.join(OUT, name), problems)
    check_zips(skills, problems)
    if problems:
        for problem in problems:
            print(f"[ERROR] {problem}", file=sys.stderr)
        return 1
    print(f"[OK] Agent Skills 校验通过：{len(skills)} 个技能")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true", help="只校验，不重新生成")
    args = parser.parse_args()
    if not args.check:
        build()
    return check()


if __name__ == "__main__":
    sys.exit(main())
