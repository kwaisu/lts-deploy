#!/usr/bin/env python3
"""Bundle 自检：校验 preset 声明、技能 frontmatter、目录引用与 README 一致性。

用法：python3 scripts/check_bundle.py [bundle 根目录]
退出码：0 全部通过；1 有错误。
"""

from __future__ import annotations

import glob
import json
import os
import re
import sys

EXPECTED_SKILLS = [
    "lts-deploy",
    "lts-deploy-inputs",
    "lts-deploy-host",
    "lts-deploy-online",
    "lts-deploy-offline",
    "lts-deploy-base",
    "lts-deploy-apps",
    "lts-deploy-autotest",
    "lts-deploy-verify",
]

NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


def fail(errors: list[str], msg: str) -> None:
    errors.append(msg)


def main(root: str) -> int:
    errors: list[str] = []
    warnings: list[str] = []

    pkg_path = os.path.join(root, "package.json")
    with open(pkg_path, encoding="utf-8") as fh:
        pkg = json.load(fh)
    if pkg.get("dsh", {}).get("bundle", {}).get("patch") != "./cordis.patch.yml":
        fail(errors, "package.json: dsh.bundle.patch 必须是 ./cordis.patch.yml")
    if "skills" not in pkg.get("files", []):
        fail(errors, "package.json: files 未包含 skills")

    patch_path = os.path.join(root, "cordis.patch.yml")
    patch = open(patch_path, encoding="utf-8").read()
    if "id: preset-lts-deploy" not in patch:
        fail(errors, "cordis.patch.yml: 缺少 preset-lts-deploy 行")
    if "id: lts-deploy\n        name: LTS 环境部署" not in patch:
        fail(errors, "cordis.patch.yml: preset 名称不是「LTS 环境部署」")
    if "'@local/dsh-lts-deploy/package.json'" not in patch:
        fail(errors, "cordis.patch.yml: customSkillDirs 未指向本包")
    for plugin in ("dsh-tool-skill", "dsh-skill-filesystem", "dsh-tool-bash", "dsh-tool-jobs"):
        if plugin not in patch:
            fail(errors, f"cordis.patch.yml: 未挂载 {plugin}")

    skill_dirs = sorted(
        os.path.basename(os.path.dirname(p))
        for p in glob.glob(os.path.join(root, "skills", "*", "SKILL.md"))
    )
    if skill_dirs != sorted(EXPECTED_SKILLS):
        fail(errors, f"skills 目录与预期不一致: {skill_dirs} != {EXPECTED_SKILLS}")

    for name in EXPECTED_SKILLS:
        path = os.path.join(root, "skills", name, "SKILL.md")
        if not os.path.exists(path):
            fail(errors, f"缺少 {path}")
            continue
        text = open(path, encoding="utf-8").read()
        match = re.match(r"^---\n(.*?)\n---\n", text, re.S)
        if not match:
            fail(errors, f"{path}: 缺少 YAML frontmatter")
            continue
        fm = match.group(1)
        declared = re.search(r"^name:\s*(\S+)", fm, re.M)
        desc = re.search(r"^description:\s*(.+)$", fm, re.M)
        if not declared or declared.group(1) != name:
            fail(errors, f"{path}: frontmatter name 与目录名不一致")
        if not desc or len(desc.group(1)) < 30:
            fail(errors, f"{path}: description 缺失或过短")
        if NAME_RE.match(name) is None:
            fail(errors, f"{path}: 技能名不是 kebab-case")
        body = text[match.end():]
        if len(body.strip()) < 200:
            fail(errors, f"{path}: 正文过短（<200 字符）")
        for ref in re.findall(r"`(lts-deploy[a-z-]*)`", body):
            if ref not in EXPECTED_SKILLS and ref != "lts-deploy":
                warnings.append(f"{path}: 引用了未知技能 {ref}")
        if "deploy.log" not in body:
            fail(errors, f"{path}: 缺少 deploy.log 日志约定")
        if "SSH[@]" in body and name != "lts-deploy":
            for token in ("lts_ssh", "RLOG_DIR"):
                if token not in body:
                    fail(errors, f"{path}: 有 SSH 调用但缺少远端日志约定（{token}）")
        if name == "lts-deploy":
            if "## 运行目录、日志与状态" not in body:
                fail(errors, "lts-deploy/SKILL.md: 缺少日志与状态章节")
            if "run_log" not in body:
                fail(errors, "lts-deploy/SKILL.md: 缺少 run_log 日志函数约定")

    for doc in ("docs/analysis/one-ansible.md", "docs/analysis/gitee-ansible.md"):
        if not os.path.exists(os.path.join(root, doc)):
            warnings.append(f"缺少分析文档 {doc}（README 有引用）")

    locale_dir = os.path.join(root, "locale")
    for lang in ("zh", "en"):
        path = os.path.join(locale_dir, f"{lang}.json")
        if not os.path.exists(path):
            fail(errors, f"缺少 {path}")
            continue
        meta = json.load(open(path, encoding="utf-8")).get("meta", {})
        for key in ("title", "description"):
            if not meta.get(key):
                fail(errors, f"{path}: meta.{key} 为空")

    for warning in warnings:
        print(f"[WARN] {warning}")
    if errors:
        for err in errors:
            print(f"[ERROR] {err}")
        return 1
    print(f"[OK] bundle 自检通过：{len(EXPECTED_SKILLS)} 个技能，preset 名称为「LTS 环境部署」")
    return 0


if __name__ == "__main__":
    bundle_root = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    sys.exit(main(bundle_root))
