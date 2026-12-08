# 单技能 zip 包

每个 zip 以技能目录为根（`<skill-name>/SKILL.md`），符合 Agent Skills 分发约定：

- 上传 Claude / 其它平台：直接把 `lts-deploy-*.zip` 作为技能包上传；
- 本地安装：`unzip lts-deploy-apps.zip -d ~/.claude/skills/`（或 DSH 的 `~/.dsh/skills/`），得到 `<skills>/lts-deploy-apps/SKILL.md`；
- 全部技能一起装：用上一级目录的 `lts-deploy.zip` 或 `agent-skills/`。

由 `python3 scripts/build_agent_skills.py` 生成，`--check` 会校验每个 zip 的顶层目录与 SKILL.md。
